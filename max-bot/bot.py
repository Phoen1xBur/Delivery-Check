from __future__ import annotations

import asyncio
import logging
import sys

from maxapi import Bot, Dispatcher
from maxapi.types import BotCommand, BotStarted, CallbackButton, Command, MessageCallback, MessageCreated
from maxapi.utils.inline_keyboard import InlineKeyboardBuilder

from api_client import DeliveryApiClient, DeliveryApiError, Organization
from auth import AuthDecision, ChatAdminAuthorizer, is_dialog_chat_type
from config import BotConfig
from logic import (
    extract_sender_name,
    parse_max_timestamp,
    parse_order_code,
    parse_timezone,
    tz_label,
    process_order_message,
    starts_with_digits_without_comma,
)
from store import BotStore

logger = logging.getLogger("max_bot")

PRESET_TIMEZONES: tuple[tuple[str, str], ...] = (
    ("Europe/Moscow", "Москва / Камышин (UTC+3)"),
    ("Asia/Yekaterinburg", "Магнитогорск / Тетрис (UTC+5)"),
)

HELP_TEXT = (
    "Команды бота Delivery-Check:\n"
    "/id — показать chat_id, user_id, роль в чате, поля отправителя и привязку\n"
    "/setup — выбрать точку и часовой пояс кнопками (владелец/админ чата)\n"
    "/bind <точка> <часовой_пояс> — привязать чат текстом, напр. /bind тетрис Asia/Yekaterinburg\n"
    "/status — статус и статистика привязки чата\n"
    "/pause — поставить обработку на паузу\n"
    "/resume — возобновить обработку\n"
    "/round <0|5> — округление времени в минутах, 0 = точное\n"
    "/unbind — отвязать чат\n"
    "/cancel — отменить незавершённую настройку /setup\n"
    "/help — эта справка"
)


DIALOG_INTRO_TEXT = (
    "Привет! Я служебный бот Delivery-Check для рабочих чатов доставки.\n"
    "1. Добавь меня в групповой чат точки (права: чтение сообщений, запись, просмотр участников/админов).\n"
    "2. В группе напиши /setup (или /bind), чтобы привязать точку.\n"
    "3. Здесь, в личке, доступны /id (покажет твой user_id) и /help."
)

DIALOG_GROUP_ONLY_TEXT = (
    "Эта команда работает только в групповом чате. Добавь бота в группу точки "
    "и запусти команду там (нужны права владельца или админа группы)."
)


PENDING_SETUP_TTL_SEC = 600

TZ_FORMAT_HELP = (
    "Отправь отдельным сообщением смещение от UTC:\n"
    "• UTC+3 — Москва / Камышин\n"
    "• UTC+5 — Магнитогорск / Тетрис\n"
    "• UTC-3 — пример с минусом (если пояс западнее UTC)\n"
    "Можно с минутами, например UTC+5:30, или названием вроде Europe/Moscow."
)


def unknown_tz_text(org_name: str) -> str:
    return (
        f"Часовой пояс для точки «{org_name}» ещё не задан в настройках.\n"
        f"{TZ_FORMAT_HELP}\n"
        "Принимаю ответ только от того, кто нажал кнопку, в течение 10 минут. Отмена: /cancel"
    )


def confirm_text(saved) -> str:
    return (
        "Чат привязан:\n"
        f"Точка: {saved.organization_name}\n"
        f"Часовой пояс: {tz_label(saved.timezone)}\n"
        f"Статус: {'активен' if saved.enabled else 'неактивен'}"
    )


SETUP_PICK_TEXT = "Выберите точку для этого чата:"
SETUP_FOREIGN_TEXT = "Эти кнопки вызвал другой пользователь — напишите /setup сами."
SETUP_STALE_TEXT = "Меню устарело — отправьте /setup заново."


def parse_setup_payload(payload: str) -> tuple[int, str, str] | None:
    """'s:<uid>:<action>[:<arg>]' -> (uid, action, arg). None if not a valid new-format payload."""
    parts = payload.split(":", 3)
    if len(parts) < 3 or parts[0] != "s":
        return None
    try:
        uid = int(parts[1])
    except ValueError:
        return None
    action = parts[2]
    arg = parts[3] if len(parts) == 4 else ""
    if action not in ("org", "change", "toggle") or (action == "org" and not arg):
        return None
    return uid, action, arg


def _event_chat_type(event: object) -> object:
    message = getattr(event, "message", None)
    recipient = getattr(message, "recipient", None) if message is not None else None
    return getattr(recipient, "chat_type", None) if recipient is not None else None


def _command_args(text: str | None) -> list[str]:
    if not text:
        return []
    parts = text.strip().split()
    return parts[1:] if len(parts) > 1 else []


def _find_organization(orgs: list[Organization], query: str) -> list[Organization]:
    q = query.strip().lower()
    if not q:
        return []
    exact = [o for o in orgs if o.org_id.lower() == q or o.org_code.lower() == q or o.org_name.lower() == q]
    if exact:
        return exact
    return [o for o in orgs if q in o.org_name.lower() or q in o.org_id.lower() or q in o.org_code.lower()]


def build_app(config: BotConfig) -> tuple[Bot, Dispatcher, DeliveryApiClient, BotStore, set[asyncio.Task[None]]]:
    bot = Bot(token=config.max_bot_token)
    dp = Dispatcher()
    api = DeliveryApiClient(
        base_url=config.delivery_api_url,
        login=config.api_login,
        password=config.api_password,
        timeout_sec=config.api_timeout_sec,
    )
    store = BotStore(config.db_path)
    authorizer = ChatAdminAuthorizer(bot=bot, global_admin_ids=config.admin_user_ids)
    background_tasks: set[asyncio.Task[None]] = set()

    def bind_chat(
        *,
        chat_id: int,
        user_id: int | None,
        sender_name: str,
        org_id: str,
        org_name: str,
        tz_name: str,
        auth_source: str,
        action: str,
    ):
        saved = store.upsert_chat_settings(
            chat_id=chat_id,
            organization_id=org_id,
            organization_name=org_name,
            tz_name=tz_name,
            updated_by=f"{user_id}:{sender_name}",
        )
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=auth_source,
            action=action,
            details=f"org={saved.organization_name} ({saved.organization_id}), tz={saved.timezone}",
        )
        logger.info("Chat %s bound to %s tz=%s by user_id=%s (%s)", chat_id, org_name, tz_name, user_id, auth_source)
        return saved

    async def org_name_for(org_id: str) -> str:
        try:
            for o in await api.list_organizations():
                if o.org_id == org_id:
                    return o.org_name
        except DeliveryApiError as exc:
            logger.warning("Could not load organization name for %s: %s", org_id, exc)
        return org_id

    async def require_admin_message(event: MessageCreated, action: str) -> AuthDecision | None:
        chat_id, user_id = event.get_ids()
        if is_dialog_chat_type(_event_chat_type(event)):
            logger.info("Group command %s called in dialog chat_id=%s by user_id=%s", action, chat_id, user_id)
            await event.message.reply(DIALOG_GROUP_ONLY_TEXT)
            return None
        sender_name = extract_sender_name(event.message.sender)
        decision = await authorizer.authorize(chat_id, user_id)
        if decision.auth_source == "dialog":
            await event.message.reply(DIALOG_GROUP_ONLY_TEXT)
            return None
        if decision.allowed:
            return decision

        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=decision.auth_source,
            action=f"denied:{action}",
            details=decision.error or "not chat owner/admin",
        )
        logger.warning(
            "Denied admin command %s by user_id=%s in chat_id=%s (source=%s, err=%s)",
            action,
            user_id,
            chat_id,
            decision.auth_source,
            decision.error,
        )
        if decision.auth_source == "api_error":
            await event.message.reply(
                "Не удалось проверить права администратора чата через MAX API. "
                "Проверьте права бота в группе (чтение списка участников/админов) "
                "или добавьте ваш user_id (из /id) в MAX_ADMIN_USER_IDS."
            )
        else:
            await event.message.reply(
                "Команда доступна только владельцу или администратору этого чата (либо глобальному админу). "
                "Проверить свою роль можно командой /id."
            )
        return None

    @dp.message_created(Command("help"))
    async def cmd_help(event: MessageCreated) -> None:
        if is_dialog_chat_type(_event_chat_type(event)):
            await event.message.reply(DIALOG_INTRO_TEXT)
            return
        await event.message.reply(HELP_TEXT)

    @dp.message_created(Command("start"))
    async def cmd_start(event: MessageCreated) -> None:
        if is_dialog_chat_type(_event_chat_type(event)):
            await event.message.reply(DIALOG_INTRO_TEXT)
            return
        await event.message.reply(HELP_TEXT)

    @dp.bot_started()
    async def on_bot_started(event: BotStarted) -> None:
        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            logger.warning("bot_started without chat_id")
            return
        try:
            await event.bot.send_message(chat_id=chat_id, text=DIALOG_INTRO_TEXT)
        except Exception as exc:
            logger.warning("Failed to send intro on bot_started chat_id=%s: %s", chat_id, exc)

    @dp.message_created(Command("id"))
    async def cmd_id(event: MessageCreated) -> None:
        chat_id, user_id = event.get_ids()
        if is_dialog_chat_type(_event_chat_type(event)):
            binding_line = "недоступна (личный чат)"
        else:
            binding = store.get_chat_settings(chat_id) if chat_id is not None else None
            binding_line = binding.organization_name if binding else "не привязан"
        await event.message.reply(f"user_id: {user_id}\nchat_id: {chat_id}\nПривязка: {binding_line}")

    async def org_keyboard(uid: int):
        try:
            orgs = await api.list_organizations()
        except DeliveryApiError as exc:
            logger.error("Failed to list organizations for /setup: %s", exc)
            return None, "Не удалось загрузить список точек из Delivery-Check API."
        if not orgs:
            return None, "Список точек в Delivery-Check пуст."
        kb = InlineKeyboardBuilder()
        for org in orgs:
            kb.row(CallbackButton(text=org.org_name, payload=f"s:{uid}:org:{org.org_id}"))
        return kb.as_markup(), None

    def bound_keyboard(uid: int, enabled: bool):
        kb = InlineKeyboardBuilder()
        kb.row(CallbackButton(text="Изменить точку", payload=f"s:{uid}:change"))
        kb.row(CallbackButton(text="Деактивировать" if enabled else "Активировать", payload=f"s:{uid}:toggle"))
        return kb.as_markup()

    @dp.message_created(Command("setup"))
    async def cmd_setup(event: MessageCreated) -> None:
        if await require_admin_message(event, "setup") is None:
            return
        chat_id, user_id = event.get_ids()
        if chat_id is None or user_id is None:
            await event.message.reply("Не удалось определить chat_id или user_id.")
            return
        current = store.get_chat_settings(chat_id)
        if current is not None:
            await event.message.reply(confirm_text(current), attachments=[bound_keyboard(user_id, current.enabled)])
            return
        markup, err = await org_keyboard(user_id)
        if markup is None:
            await event.message.reply(err)
            return
        await event.message.reply(SETUP_PICK_TEXT, attachments=[markup])

    @dp.message_callback()
    async def handle_callback(event: MessageCallback) -> None:
        chat_id, user_id = event.get_ids()
        payload = (event.callback.payload or "").strip()
        sender_name = extract_sender_name(event.callback.user)

        if payload.startswith("setup:"):
            await event.answer(notification=SETUP_STALE_TEXT)
            return
        parsed = parse_setup_payload(payload)
        if parsed is None:
            if payload.startswith("s:"):
                await event.answer(notification=SETUP_STALE_TEXT)
            return
        initiator_id, action, arg = parsed

        if user_id != initiator_id:
            logger.info("Setup button by user_id=%s rejected: initiator is %s (chat_id=%s)", user_id, initiator_id, chat_id)
            await event.answer(notification=SETUP_FOREIGN_TEXT)
            return

        decision = await authorizer.authorize(chat_id, user_id, _event_chat_type(event))
        if decision.auth_source == "dialog":
            await event.answer(notification="Настройка доступна только в групповом чате.")
            return
        if not decision.allowed:
            store.log_admin_action(
                chat_id=chat_id,
                user_id=user_id,
                user_name=sender_name,
                auth_source=decision.auth_source,
                action="denied:callback",
                details=f"payload={payload}; err={decision.error or 'not_admin'}",
            )
            if decision.auth_source == "api_error":
                await event.answer(notification="Ошибка проверки прав через MAX API.")
            else:
                await event.answer(notification="Только владелец или админ чата может менять настройки.")
            return

        if chat_id is None:
            await event.answer(notification="Не удалось определить chat_id.")
            return

        if action == "change":
            markup, err = await org_keyboard(initiator_id)
            if markup is None:
                await event.answer(notification=err)
                return
            await event.answer(new_text=SETUP_PICK_TEXT, attachments=[markup])
            return

        if action == "toggle":
            current = store.get_chat_settings(chat_id)
            if current is None:
                await event.answer(notification=SETUP_STALE_TEXT)
                return
            new_enabled = not current.enabled
            store.set_chat_enabled(chat_id, new_enabled, f"{user_id}:{sender_name}")
            store.log_admin_action(
                chat_id=chat_id,
                user_id=user_id,
                user_name=sender_name,
                auth_source=decision.auth_source,
                action="resume" if new_enabled else "pause",
                details="via /setup button",
            )
            updated = store.get_chat_settings(chat_id)
            await event.answer(
                notification="Активировано" if new_enabled else "Деактивировано",
                new_text=confirm_text(updated),
                attachments=[bound_keyboard(initiator_id, new_enabled)],
            )
            return

        # action == "org"
        org_id = arg
        org_name = await org_name_for(org_id)
        known_tz = config.org_timezones.get(org_id)
        if known_tz:
            saved = bind_chat(
                chat_id=chat_id,
                user_id=user_id,
                sender_name=sender_name,
                org_id=org_id,
                org_name=org_name,
                tz_name=known_tz,
                auth_source=decision.auth_source,
                action="setup_bind",
            )
            store.delete_pending_setup(chat_id)
            await event.answer(notification="Настройка сохранена", new_text=confirm_text(saved), attachments=[])
            return
        store.set_pending_setup(
            chat_id=chat_id,
            user_id=user_id,
            org_id=org_id,
            org_name=org_name,
            auth_source=decision.auth_source,
            ttl_sec=PENDING_SETUP_TTL_SEC,
        )
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=decision.auth_source,
            action="setup_pending_tz",
            details=f"org={org_name} ({org_id})",
        )
        await event.answer(new_text=unknown_tz_text(org_name), attachments=[])

    @dp.message_created(Command("cancel"))
    async def cmd_cancel(event: MessageCreated) -> None:
        chat_id, user_id = event.get_ids()
        if chat_id is None:
            return
        pending = store.get_pending_setup(chat_id)
        if pending is None or pending.user_id != str(user_id):
            await event.message.reply("Нет незавершённой настройки, которую вы начинали.")
            return
        store.delete_pending_setup(chat_id)
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=extract_sender_name(event.message.sender),
            auth_source=pending.auth_source,
            action="setup_cancel",
            details=f"org={pending.org_name} ({pending.org_id})",
        )
        await event.message.reply("Настройка отменена.")

    @dp.message_created(Command("bind"))
    async def cmd_bind(event: MessageCreated) -> None:
        decision = await require_admin_message(event, "bind")
        if decision is None:
            return
        chat_id, user_id = event.get_ids()
        if chat_id is None:
            await event.message.reply("Не удалось определить chat_id.")
            return

        args = _command_args(event.message.body.text)
        if not args:
            await event.message.reply(
                "Формат: /bind <точка> [часовой_пояс]\n"
                "Примеры: /bind тетрис, /bind камышин UTC+3, /bind тетрис Asia/Yekaterinburg"
            )
            return

        explicit_tz = parse_timezone(args[-1]) if len(args) >= 2 else None
        org_query = " ".join(args[:-1]) if explicit_tz else " ".join(args)

        try:
            orgs = await api.list_organizations()
        except DeliveryApiError as exc:
            logger.error("Failed to list organizations for /bind: %s", exc)
            await event.message.reply("Ошибка загрузки списка точек из Delivery-Check API.")
            return

        matches = _find_organization(orgs, org_query)
        if not matches:
            available = ", ".join(f"{o.org_name} ({o.org_id})" for o in orgs)
            await event.message.reply(f"Точка «{org_query}» не найдена. Доступные: {available}")
            return
        if len(matches) > 1:
            names = ", ".join(f"{o.org_name} ({o.org_id})" for o in matches)
            await event.message.reply(f"Найдено несколько точек: {names}. Уточните название или укажите org_id.")
            return

        org = matches[0]
        tz_name = explicit_tz or config.org_timezones.get(org.org_id)
        if tz_name is None:
            await event.message.reply(
                f"Для точки «{org.org_name}» часовой пояс не задан в настройках. "
                f"Укажите его вторым аргументом, например: /bind {args[0]} UTC+3\n{TZ_FORMAT_HELP}"
            )
            return
        saved = bind_chat(
            chat_id=chat_id,
            user_id=user_id,
            sender_name=extract_sender_name(event.message.sender),
            org_id=org.org_id,
            org_name=org.org_name,
            tz_name=tz_name,
            auth_source=decision.auth_source,
            action="bind",
        )
        await event.message.reply(confirm_text(saved))

    @dp.message_created(Command("status"))
    async def cmd_status(event: MessageCreated) -> None:
        if await require_admin_message(event, "status") is None:
            return
        chat_id, _ = event.get_ids()
        if chat_id is None:
            return
        settings = store.get_chat_settings(chat_id)
        if not settings:
            await event.message.reply("Чат не привязан. Используйте /setup или /bind.")
            return
        stats = store.get_chat_stats(chat_id)
        last_line = (
            f"№{stats.last_order_code} ({stats.last_status}, {stats.last_note_written or '-'}, {stats.last_created_at})"
            if stats.last_created_at
            else "нет"
        )
        await event.message.reply(
            f"Точка: {settings.organization_name}\n"
            f"Часовой пояс: {tz_label(settings.timezone)}\n"
            f"Статус: {'активен' if settings.enabled else 'на паузе'}\n"
            f"Округление: {settings.round_minutes} мин\n"
            f"Обработано сообщений: {stats.total_processed}\n"
            f"Последний: {last_line}"
        )

    @dp.message_created(Command("pause"))
    async def cmd_pause(event: MessageCreated) -> None:
        decision = await require_admin_message(event, "pause")
        if decision is None:
            return
        chat_id, user_id = event.get_ids()
        if chat_id is None:
            return
        sender_name = extract_sender_name(event.message.sender)
        if not store.set_chat_enabled(chat_id, False, f"{user_id}:{sender_name}"):
            await event.message.reply("Чат не привязан.")
            return
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=decision.auth_source,
            action="pause",
        )
        await event.message.reply("Обработка заказов в этом чате поставлена на паузу.")

    @dp.message_created(Command("resume"))
    async def cmd_resume(event: MessageCreated) -> None:
        decision = await require_admin_message(event, "resume")
        if decision is None:
            return
        chat_id, user_id = event.get_ids()
        if chat_id is None:
            return
        sender_name = extract_sender_name(event.message.sender)
        if not store.set_chat_enabled(chat_id, True, f"{user_id}:{sender_name}"):
            await event.message.reply("Чат не привязан.")
            return
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=decision.auth_source,
            action="resume",
        )
        await event.message.reply("Обработка заказов в этом чате возобновлена.")

    @dp.message_created(Command("round"))
    async def cmd_round(event: MessageCreated) -> None:
        decision = await require_admin_message(event, "round")
        if decision is None:
            return
        chat_id, user_id = event.get_ids()
        if chat_id is None:
            return
        args = _command_args(event.message.body.text)
        if len(args) != 1 or not args[0].isdigit():
            await event.message.reply("Формат: /round <0|5> (допустимо: 0, 5, 10, 15; 0 = точное время).")
            return
        minutes = int(args[0])
        if minutes not in (0, 5, 10, 15):
            await event.message.reply("Допустимые значения округления: 0, 5, 10 или 15 минут.")
            return
        sender_name = extract_sender_name(event.message.sender)
        if not store.set_chat_round_minutes(chat_id, minutes, f"{user_id}:{sender_name}"):
            await event.message.reply("Чат не привязан.")
            return
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=decision.auth_source,
            action="round",
            details=f"round_minutes={minutes}",
        )
        await event.message.reply(
            "Округление отключено (точное время)." if minutes == 0 else f"Округление установлено: {minutes} мин."
        )

    @dp.message_created(Command("unbind"))
    async def cmd_unbind(event: MessageCreated) -> None:
        decision = await require_admin_message(event, "unbind")
        if decision is None:
            return
        chat_id, user_id = event.get_ids()
        if chat_id is None:
            return
        sender_name = extract_sender_name(event.message.sender)
        if not store.delete_chat_settings(chat_id):
            await event.message.reply("Чат и так не привязан.")
            return
        store.log_admin_action(
            chat_id=chat_id,
            user_id=user_id,
            user_name=sender_name,
            auth_source=decision.auth_source,
            action="unbind",
        )
        await event.message.reply("Привязка чата удалена. Сообщения больше не обрабатываются.")

    async def complete_pending_setup(event: MessageCreated, pending, text: str, chat_id: int, user_id: int | None) -> None:
        tz_name = parse_timezone(text)
        if tz_name is None:
            await event.message.reply(f"Не понял часовой пояс «{text.strip()[:40]}».\n{TZ_FORMAT_HELP}\nОтмена: /cancel")
            return
        decision = await authorizer.authorize(chat_id, user_id, _event_chat_type(event))
        if not decision.allowed:
            store.delete_pending_setup(chat_id)
            logger.warning("Pending setup rejected: user_id=%s lost rights in chat_id=%s (%s)", user_id, chat_id, decision.auth_source)
            await event.message.reply("Нет прав владельца/админа чата — настройка отменена.")
            return
        saved = bind_chat(
            chat_id=chat_id,
            user_id=user_id,
            sender_name=extract_sender_name(event.message.sender),
            org_id=pending.org_id,
            org_name=pending.org_name,
            tz_name=tz_name,
            auth_source=decision.auth_source,
            action="setup_bind",
        )
        store.delete_pending_setup(chat_id)
        await event.message.reply(confirm_text(saved))

    @dp.message_created()
    async def handle_regular_message(event: MessageCreated) -> None:
        sender = event.message.sender
        if sender is not None and getattr(sender, "is_bot", False):
            return

        text = event.message.body.text
        if not text or text.lstrip().startswith("/"):
            return

        chat_id, user_id = event.get_ids()
        if chat_id is None:
            return

        if is_dialog_chat_type(_event_chat_type(event)):
            logger.info("Dialog message from user_id=%s; replying with intro", user_id)
            await event.message.reply(DIALOG_INTRO_TEXT)
            return

        settings = store.get_chat_settings(chat_id)

        pending = store.get_pending_setup(chat_id)
        if pending is not None and pending.user_id == str(user_id):
            if parse_order_code(text) is None:
                await complete_pending_setup(event, pending, text, chat_id, user_id)
                return
            if settings is None:
                await event.message.reply(f"Сначала завершите настройку точки «{pending.org_name}».\n{TZ_FORMAT_HELP}")
                return

        if settings is None:
            logger.info("Ignoring message in unbound chat_id=%s", chat_id)
            return
        if not settings.enabled:
            logger.debug("Ignoring message in paused chat_id=%s", chat_id)
            return

        raw_digits = parse_order_code(text)
        if raw_digits is None:
            if starts_with_digits_without_comma(text):
                logger.info(
                    "Ignored digit-prefixed message without comma in chat_id=%s (preview=%r)",
                    chat_id,
                    text[:40],
                )
            return

        message_id = event.message.body.mid
        sender_name = extract_sender_name(sender)
        logger.info(
            "Order message received chat_id=%s mid=%s digits=%s ts=%s user_id=%s first_name=%r last_name=%r username=%r",
            chat_id,
            message_id,
            raw_digits,
            event.message.timestamp,
            user_id,
            getattr(sender, "first_name", None),
            getattr(sender, "last_name", None),
            getattr(sender, "username", None),
        )

        async def _run_job() -> None:
            try:
                outcome = await process_order_message(
                    api=api,
                    store=store,
                    settings=settings,
                    message_id=message_id,
                    raw_digits=raw_digits,
                    timestamp=event.message.timestamp,
                    sender_name=sender_name,
                    retry_delays_sec=config.retry_delays_sec,
                )
                if outcome.reply_text:
                    await event.message.reply(outcome.reply_text)
            except asyncio.CancelledError:
                logger.info("Cancelled pending order job mid=%s digits=%s", message_id, raw_digits)
                raise
            except Exception:
                logger.exception("Unhandled error in order job mid=%s digits=%s", message_id, raw_digits)

        task = asyncio.create_task(_run_job(), name=f"order-{raw_digits}-{message_id}")
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)

    return bot, dp, api, store, background_tasks


async def main() -> None:
    config = BotConfig.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    if not config.max_bot_token:
        logger.error("MAX_BOT_TOKEN is not set; exiting.")
        sys.exit(1)
    if not config.api_password:
        logger.error("MAX_BOT_API_PASSWORD is not set; exiting.")
        sys.exit(1)

    bot, dp, api, _store, background_tasks = build_app(config)

    try:
        await bot.set_commands(
            BotCommand(name="id", description="Показать chat_id, user_id, роль и привязку"),
            BotCommand(name="setup", description="Настроить точку и часовой пояс"),
            BotCommand(name="bind", description="Привязать чат командой"),
            BotCommand(name="status", description="Статус привязки чата"),
            BotCommand(name="pause", description="Пауза обработки"),
            BotCommand(name="resume", description="Возобновить обработку"),
            BotCommand(name="round", description="Округление времени (0 или 5)"),
            BotCommand(name="unbind", description="Отвязать чат"),
            BotCommand(name="start", description="Начало работы"),
            BotCommand(name="cancel", description="Отменить незавершённую настройку"),
            BotCommand(name="help", description="Справка по командам"),
        )
    except Exception as exc:
        logger.warning("Could not register MAX bot commands: %s", exc)

    logger.info(
        "Starting Delivery-Check MAX bot (api=%s, global_admins=%d, retries=%s)",
        config.delivery_api_url,
        len(config.admin_user_ids),
        config.retry_delays_sec,
    )
    try:
        await dp.start_polling(bot, skip_updates=False)
    finally:
        for task in list(background_tasks):
            task.cancel()
        if background_tasks:
            await asyncio.gather(*background_tasks, return_exceptions=True)
        await api.close()
        await bot.close_session()


if __name__ == "__main__":
    asyncio.run(main())
