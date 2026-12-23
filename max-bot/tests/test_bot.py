from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import date, datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from api_client import DeliveryApiClient, Order
from auth import ChatAdminAuthorizer
from bot import build_app
from config import BotConfig
from logic import (
    extract_sender_name,
    format_note,
    match_orders,
    merge_description,
    parse_max_timestamp,
    parse_order_code,
    process_order_message,
    search_dates_for_local_dt,
    starts_with_digits_without_comma,
)
from store import BotStore, ChatSettings


def _make_order(
    order_id: int,
    code: int,
    description: str = "",
    deleted: bool = False,
    org_id: str = "org-tetris",
) -> Order:
    return Order(
        id=order_id,
        code=code,
        order_time="17:15",
        addr_phone="ул. Любимая 76А",
        description=description,
        organization_id=org_id,
        deleted=deleted,
        delivery=True,
        create_date="2026-12-23",
        unique_code=f"u-{order_id}",
    )


def test_parse_order_code() -> None:
    assert parse_order_code("770, Любимая 76А") == "770"
    assert parse_order_code("  67770, сам") == "67770"
    assert parse_order_code("\n5, Ленина 10") == "5"
    assert parse_order_code("Привет всем") is None
    assert parse_order_code("") is None
    assert parse_order_code(None) is None
    assert starts_with_digits_without_comma("777") is True
    assert starts_with_digits_without_comma("770, Любимая 76А") is False


def test_timezone_and_rounding() -> None:
    ts_sec = int(datetime(2026, 12, 23, 12, 44, 0, tzinfo=timezone.utc).timestamp())
    ts_ms = ts_sec * 1000

    dt_msk = parse_max_timestamp(ts_ms, "Europe/Moscow", round_minutes=0)
    dt_yekt = parse_max_timestamp(ts_ms, "Asia/Yekaterinburg", round_minutes=0)
    dt_yekt_sec = parse_max_timestamp(ts_sec, "Asia/Yekaterinburg", round_minutes=0)
    dt_yekt_r5 = parse_max_timestamp(ts_ms, "Asia/Yekaterinburg", round_minutes=5)

    assert dt_msk.strftime("%H:%M") == "15:44"
    assert dt_yekt.strftime("%H:%M") == "17:44"
    assert dt_yekt_sec.strftime("%H:%M") == "17:44"
    assert dt_yekt_r5.strftime("%H:%M") == "17:45"


def test_midnight_boundary_dates() -> None:
    dt_early = parse_max_timestamp(
        int(datetime(2026, 12, 23, 19, 30, 0, tzinfo=timezone.utc).timestamp()) * 1000,
        "Asia/Yekaterinburg",
    )
    assert dt_early.date() == date(2026, 12, 24)
    assert search_dates_for_local_dt(dt_early) == [date(2026, 12, 24), date(2026, 12, 23)]

    dt_day = parse_max_timestamp(
        int(datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc).timestamp()) * 1000,
        "Asia/Yekaterinburg",
    )
    assert search_dates_for_local_dt(dt_day) == [date(2026, 12, 23)]


def test_match_orders_kamishin_and_tetris() -> None:
    kamishin_orders = [_make_order(1, 5), _make_order(2, 42), _make_order(3, 97)]
    assert match_orders(kamishin_orders, "5").status == "matched"
    assert match_orders(kamishin_orders, "5").order.id == 1
    assert match_orders(kamishin_orders, "42").order.id == 2
    assert match_orders(kamishin_orders, "99").status == "not_found"

    tetris_orders = [_make_order(10, 67766), _make_order(11, 67770), _make_order(12, 67770, deleted=True)]
    res_suffix = match_orders(tetris_orders, "770")
    assert res_suffix.status == "matched"
    assert res_suffix.order.id == 11

    res_exact = match_orders(tetris_orders, "67766")
    assert res_exact.status == "matched"
    assert res_exact.order.id == 10

    ambig_orders = [_make_order(20, 66770), _make_order(21, 67770)]
    res_ambig = match_orders(ambig_orders, "770")
    assert res_ambig.status == "ambiguous"
    assert len(res_ambig.candidates) == 2

    priority_orders = [_make_order(30, 770), _make_order(31, 67770)]
    res_prio = match_orders(priority_orders, "770")
    assert res_prio.status == "matched"
    assert res_prio.order.id == 30


def test_merge_description_non_destructive() -> None:
    assert merge_description("", "17:44 Ксения") == ("17:44 Ксения", True)
    assert merge_description("Позвонить заранее", "17:44 Ксения") == ("Позвонить заранее; 17:44 Ксения", True)
    assert merge_description("Позвонить заранее; 17:44 Ксения", "17:44 Ксения") == (
        "Позвонить заранее; 17:44 Ксения",
        False,
    )
    assert merge_description("17:44 Ксения", "17:44 Ксения") == ("17:44 Ксения", False)


def test_sender_name_and_format() -> None:
    u1 = SimpleNamespace(first_name="Ксения", last_name="Иванова", username="ksenia")
    u2 = SimpleNamespace(first_name="", last_name=None, username="op_1")
    u3 = SimpleNamespace(first_name=None, last_name=None, username=None)
    assert extract_sender_name(u1) == "Ксения Иванова"
    assert extract_sender_name(u2) == "op_1"
    assert extract_sender_name(u3) == ""

    dt = datetime(2026, 12, 23, 17, 44)
    assert format_note(dt, "Ксения") == "17:44 Ксения"
    assert format_note(dt, "") == "17:44"


def test_store_crud_and_audit(tmp_path) -> None:
    db_file = tmp_path / "bot.db"
    store = BotStore(str(db_file))
    assert store.get_chat_settings(-1001) is None

    saved = store.upsert_chat_settings(
        chat_id=-1001,
        organization_id="org-1",
        organization_name="Тетрис",
        tz_name="Asia/Yekaterinburg",
        updated_by="42:Admin",
    )
    assert saved.organization_name == "Тетрис"
    assert saved.enabled is True
    assert saved.round_minutes == 0

    assert store.set_chat_enabled(-1001, False, "42:Admin") is True
    assert store.get_chat_settings(-1001).enabled is False

    assert store.set_chat_round_minutes(-1001, 5, "42:Admin") is True
    assert store.get_chat_settings(-1001).round_minutes == 5

    store.log_admin_action(
        chat_id=-1001,
        user_id=42,
        user_name="Мама",
        auth_source="chat_owner",
        action="bind",
        details="ok",
    )
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT user_id, user_name, auth_source, action FROM admin_audit").fetchone()
    conn.close()
    assert row == ("42", "Мама", "chat_owner", "bind")

    assert store.delete_chat_settings(-1001) is True
    assert store.get_chat_settings(-1001) is None


def test_authorizer_owner_admin_member_global_and_errors() -> None:
    class FakeBot:
        def __init__(self) -> None:
            self.member_calls = 0
            self.admin_list_calls = 0
            self.members: dict[tuple[int, int], object] = {}
            self.admin_lists: dict[int, list[object]] = {}
            self.fail_member = False
            self.fail_admin_list = False

        async def get_chat_member(self, chat_id: int, user_id: int):
            self.member_calls += 1
            if self.fail_member:
                raise RuntimeError("403 forbidden")
            return self.members.get((chat_id, user_id))

        async def get_list_admin_chat(self, chat_id: int):
            self.admin_list_calls += 1
            if self.fail_admin_list:
                raise RuntimeError("403 forbidden admins")
            return SimpleNamespace(members=self.admin_lists.get(chat_id, []))

    now = [1000.0]
    bot = FakeBot()
    bot.members[(-10, 100)] = SimpleNamespace(user_id=100, is_owner=True, is_admin=True, permissions=["write"])
    bot.members[(-10, 200)] = SimpleNamespace(user_id=200, is_owner=False, is_admin=True, permissions=["add_admins"])
    bot.members[(-10, 300)] = SimpleNamespace(user_id=300, is_owner=False, is_admin=False, permissions=[])

    auth = ChatAdminAuthorizer(bot=bot, global_admin_ids=frozenset({999}), cache_ttl_sec=60.0, monotonic_fn=lambda: now[0])

    async def _run() -> None:
        # 1. Global admin override does not call MAX API
        d_global = await auth.authorize(-10, 999)
        assert d_global.allowed is True
        assert d_global.auth_source == "global_admin"
        assert bot.member_calls == 0

        # 2. Chat owner allowed + cached within 60s
        d_owner = await auth.authorize(-10, 100)
        assert d_owner.allowed is True
        assert d_owner.auth_source == "chat_owner"
        assert d_owner.is_owner is True
        assert bot.member_calls == 1

        d_owner_cached = await auth.authorize(-10, 100)
        assert d_owner_cached.auth_source == "chat_owner"
        assert bot.member_calls == 1  # hit cache

        now[0] += 61.0
        await auth.authorize(-10, 100)
        assert bot.member_calls == 2  # cache expired

        # 3. Chat admin allowed
        d_admin = await auth.authorize(-10, 200)
        assert d_admin.allowed is True
        assert d_admin.auth_source == "chat_admin"

        # 4. Regular member denied
        d_member = await auth.authorize(-10, 300)
        assert d_member.allowed is False
        assert d_member.auth_source == "not_admin"

        # 5. Fallback to get_list_admin_chat when get_chat_member fails
        bot.fail_member = True
        bot.admin_lists[-20] = [SimpleNamespace(user_id=400, is_owner=False, is_admin=True, permissions=[])]
        d_fallback = await auth.authorize(-20, 400)
        assert d_fallback.allowed is True
        assert d_fallback.auth_source == "chat_admin"

        # 6. Both MAX API calls fail -> fail closed, NOT cached
        bot.fail_admin_list = True
        d_err = await auth.authorize(-30, 500)
        assert d_err.allowed is False
        assert d_err.auth_source == "api_error"
        assert d_err.error is not None

        # Fix API -> immediate recovery (error was not cached)
        bot.fail_member = False
        bot.fail_admin_list = False
        bot.members[(-30, 500)] = SimpleNamespace(user_id=500, is_owner=True, is_admin=True, permissions=[])
        d_recovered = await auth.authorize(-30, 500)
        assert d_recovered.allowed is True
        assert d_recovered.auth_source == "chat_owner"

    asyncio.run(_run())


def test_api_client_reauth_on_401() -> None:
    state = {"logins": 0, "calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            state["logins"] += 1
            return httpx.Response(200, json={"token": f"tok-{state['logins']}", "expires_at": "2026-12-24T00:00:00Z"})
        if request.url.path == "/api/v1/organizations":
            state["calls"] += 1
            if state["calls"] == 1:
                return httpx.Response(401, json={"detail": "expired"})
            assert request.headers.get("Authorization") == "Bearer tok-2"
            return httpx.Response(
                200,
                json=[{"id": 1, "org_id": "org-1", "org_name": "Тетрис", "org_code": "T"}],
            )
        return httpx.Response(404)

    async def _run() -> None:
        client = DeliveryApiClient(
            base_url="http://test.local",
            login="max_bot",
            password="secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            orgs = await client.list_organizations()
            assert len(orgs) == 1
            assert orgs[0].org_name == "Тетрис"
            assert state["logins"] == 2
        finally:
            await client.close()

    asyncio.run(_run())


def test_process_order_retries_and_dedup(tmp_path) -> None:
    store = BotStore(str(tmp_path / "bot.db"))
    settings = ChatSettings(
        chat_id="-100",
        organization_id="org-tetris",
        organization_name="Тетрис",
        timezone="Asia/Yekaterinburg",
    )
    list_calls = 0
    patched: list[tuple[int, str]] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal list_calls
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"token": "tok-1"})
        if request.url.path == "/api/v1/orders":
            list_calls += 1
            if list_calls < 3:
                return httpx.Response(200, json={"items": [], "total": 0})
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": 501,
                            "code": 67770,
                            "order_time": "17:40",
                            "addr_phone": "Любимая 76А",
                            "description": "Позвонить",
                            "organization_id": "org-tetris",
                            "deleted": False,
                            "delivery": True,
                            "create_date": "2026-12-23",
                            "unique_code": "u-501",
                        }
                    ],
                    "total": 1,
                },
            )
        if request.url.path == "/api/v1/orders/501" and request.method == "PATCH":
            body = json.loads(request.content.decode("utf-8"))
            patched.append((501, body["description"]))
            return httpx.Response(
                200,
                json={
                    "id": 501,
                    "code": 67770,
                    "order_time": "17:40",
                    "addr_phone": "Любимая 76А",
                    "description": body["description"],
                    "organization_id": "org-tetris",
                    "deleted": False,
                    "delivery": True,
                    "create_date": "2026-12-23",
                    "unique_code": "u-501",
                },
            )
        return httpx.Response(404)

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    async def _run() -> None:
        client = DeliveryApiClient(
            base_url="http://test.local",
            login="max_bot",
            password="secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            ts_ms = int(datetime(2026, 12, 23, 12, 44, 0, tzinfo=timezone.utc).timestamp()) * 1000
            out = await process_order_message(
                api=client,
                store=store,
                settings=settings,
                message_id="mid-1",
                raw_digits="770",
                timestamp=ts_ms,
                sender_name="Ксения",
                retry_delays_sec=(60, 30),
                sleep_fn=fake_sleep,
            )
            assert out.status == "updated"
            assert out.reply_text is None
            assert sleeps == [60, 30]
            assert patched == [(501, "Позвонить; 17:44 Ксения")]

            out2 = await process_order_message(
                api=client,
                store=store,
                settings=settings,
                message_id="mid-1",
                raw_digits="770",
                timestamp=ts_ms,
                sender_name="Ксения",
                retry_delays_sec=(60, 30),
                sleep_fn=fake_sleep,
            )
            assert out2.status == "skipped_duplicate"
        finally:
            await client.close()

    asyncio.run(_run())


def test_process_order_not_found_replies(tmp_path) -> None:
    store = BotStore(str(tmp_path / "bot.db"))
    settings = ChatSettings(
        chat_id="-100",
        organization_id="org-tetris",
        organization_name="Тетрис",
        timezone="Asia/Yekaterinburg",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"token": "tok-1"})
        if request.url.path == "/api/v1/orders":
            return httpx.Response(200, json={"items": [], "total": 0})
        return httpx.Response(404)

    async def fake_sleep(_sec: float) -> None:
        return None

    async def _run() -> None:
        client = DeliveryApiClient(
            base_url="http://test.local",
            login="max_bot",
            password="secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            ts_ms = int(datetime(2026, 12, 23, 12, 44, 0, tzinfo=timezone.utc).timestamp()) * 1000
            out = await process_order_message(
                api=client,
                store=store,
                settings=settings,
                message_id="mid-404",
                raw_digits="666",
                timestamp=ts_ms,
                sender_name="Ксения",
                retry_delays_sec=(60, 30),
                sleep_fn=fake_sleep,
            )
            assert out.status == "not_found"
            assert out.reply_text == (
                "Заказ 666 за сегодня не найден. "
                "Убедитесь в корректности номера и продублируйте сообщение с полным номером заказа."
            )
        finally:
            await client.close()

    asyncio.run(_run())


def test_build_app_smoke(tmp_path) -> None:
    cfg = BotConfig(
        max_bot_token="dummy-token-for-unit-test",
        delivery_api_url="http://127.0.0.1:8085",
        api_login="max_bot",
        api_password="dummy-password",
        admin_user_ids=frozenset({12345}),
        db_path=str(tmp_path / "smoke.db"),
        retry_delays_sec=(60, 30),
        api_timeout_sec=10.0,
        log_level="INFO",
    )
    bot, dp, api, store, tasks = build_app(cfg)
    assert bot is not None
    assert dp is not None
    assert store is not None
    assert len(tasks) == 0
    asyncio.run(api.close())



# ---------------- Dialog (private chat) scenarios ----------------


class _DialogError(Exception):
    pass


def test_authorizer_dialog_skips_max_api() -> None:
    class Bot:
        calls = 0

        async def get_chat_member(self, chat_id, user_id):
            Bot.calls += 1

        async def get_list_admin_chat(self, chat_id):
            Bot.calls += 1

    auth = ChatAdminAuthorizer(bot=Bot(), global_admin_ids=frozenset())

    async def _run() -> None:
        d1 = await auth.authorize(1, 2, "dialog")
        d2 = await auth.inspect_chat_member(1, 2, use_cache=False, chat_type=SimpleNamespace(value="dialog"))
        assert d1.auth_source == "dialog" and not d1.allowed and d1.error is None
        assert d2.auth_source == "dialog"
        assert Bot.calls == 0

    asyncio.run(_run())


def test_authorizer_dialog_error_fallback_and_group_error_fail_closed() -> None:
    class Bot:
        def __init__(self, msg: str) -> None:
            self.msg = msg

        async def get_chat_member(self, chat_id, user_id):
            raise _DialogError(self.msg)

        async def get_list_admin_chat(self, chat_id):
            raise _DialogError(self.msg)

    async def _run() -> None:
        dlg = ChatAdminAuthorizer(bot=Bot("{'code': 'proto.payload', 'message': 'Method is not available for dialogs'}"), global_admin_ids=frozenset())
        d = await dlg.authorize(1, 2)
        assert d.auth_source == "dialog" and d.error is None
        grp = ChatAdminAuthorizer(bot=Bot("500 internal"), global_admin_ids=frozenset())
        g = await grp.authorize(-1, 2, "chat")
        assert g.auth_source == "api_error" and not g.allowed

    asyncio.run(_run())


def _handlers(tmp_path, monkeypatch_api_calls: list):
    cfg = BotConfig(
        max_bot_token="dummy",
        delivery_api_url="http://127.0.0.1:1",
        api_login="max_bot",
        api_password="x",
        admin_user_ids=frozenset(),
        db_path=str(tmp_path / "d.db"),
        retry_delays_sec=(0,),
        api_timeout_sec=1.0,
        log_level="INFO",
    )
    bot, dp, api, store, tasks = build_app(cfg)

    async def forbidden(*a, **k):
        monkeypatch_api_calls.append(a)
        raise AssertionError("delivery-api must not be called in dialog")

    api.list_orders = forbidden
    api.list_organizations = forbidden
    api.patch_order_description = forbidden

    async def no_max(*a, **k):
        raise AssertionError("MAX admin API must not be called in dialog")

    bot.get_chat_member = no_max
    bot.get_list_admin_chat = no_max
    return {h.func_event.__name__: h.func_event for h in dp.event_handlers}, api, tasks


def _dialog_event(text: str, replies: list):
    async def reply(t=None, **k):
        replies.append(t)

    msg = SimpleNamespace(
        sender=SimpleNamespace(user_id=226035613, first_name="Артём", last_name="", username=None, is_bot=False),
        recipient=SimpleNamespace(chat_id=721933737, chat_type="dialog"),
        timestamp=1798033748089,
        body=SimpleNamespace(text=text, mid="mid-dlg"),
        reply=reply,
    )
    return SimpleNamespace(message=msg, get_ids=lambda: (721933737, 226035613))


@pytest.mark.parametrize(
    "handler,text,expect",
    [
        ("cmd_id", "/id", "недоступна (личный чат)"),
        ("cmd_setup", "/setup", "только в групповом чате"),
        ("cmd_status", "/status", "только в групповом чате"),
        ("cmd_bind", "/bind тетрис Asia/Yekaterinburg", "только в групповом чате"),
        ("cmd_start", "/start", "служебный бот"),
        ("cmd_help", "/help", "служебный бот"),
        ("handle_regular_message", "привет", "служебный бот"),
        ("handle_regular_message", "770, тест", "служебный бот"),
    ],
)
def test_dialog_handlers(tmp_path, handler, text, expect) -> None:
    calls: list = []
    hs, api, tasks = _handlers(tmp_path, calls)
    replies: list = []

    async def _run() -> None:
        await hs[handler](_dialog_event(text, replies))
        await api.close()

    asyncio.run(_run())
    assert len(replies) == 1
    assert expect in replies[0]
    assert "ошибка MAX API" not in replies[0]
    assert calls == []
    assert len(tasks) == 0


def test_bot_started_sends_intro(tmp_path) -> None:
    hs, api, _ = _handlers(tmp_path, [])
    sent: list = []

    async def send_message(chat_id=None, text=None, **k):
        sent.append((chat_id, text))

    ev = SimpleNamespace(chat_id=721933737, bot=SimpleNamespace(send_message=send_message))

    async def _run() -> None:
        await hs["on_bot_started"](ev)
        await api.close()

    asyncio.run(_run())
    assert sent and sent[0][0] == 721933737 and "служебный бот" in sent[0][1]



# ---------------- One-step /setup, pending timezone, parse_timezone ----------------

from datetime import timedelta as _td

from api_client import Organization
from logic import parse_timezone, resolve_tzinfo

KAM = "91df784c-cb67-47a9-ac48-c4706bed8a89"
TET = "b01d6fc1-87ed-4c41-970c-a6eb97532e59"
NEW = "new-org-0000"
GROUP = -82760131661981
ADMIN = 111
OTHER = 222


@pytest.mark.parametrize(
    "raw,norm,hours",
    [
        ("UTC+3", "UTC+03:00", 3),
        ("utc +5", "UTC+05:00", 5),
        ("UTC-3", "UTC-03:00", -3),
        ("UTC+05:00", "UTC+05:00", 5),
        ("UTC+5:30", "UTC+05:30", 5.5),
        ("UTC+0", "UTC+00:00", 0),
        ("Europe/Moscow", "Europe/Moscow", 3),
        ("Asia/Yekaterinburg", "Asia/Yekaterinburg", 5),
    ],
)
def test_parse_timezone_valid(raw, norm, hours) -> None:
    assert parse_timezone(raw) == norm
    ts = int(datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc).timestamp()) * 1000
    local = parse_max_timestamp(ts, norm)
    assert local.utcoffset() == _td(hours=hours)


@pytest.mark.parametrize("raw", ["", "привет", "UTC+15", "UTC-13", "UTC+3:75", "Mars/Olympus", "5"])
def test_parse_timezone_invalid(raw) -> None:
    assert parse_timezone(raw) is None


def test_sign_plus_vs_minus() -> None:
    ts = int(datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc).timestamp()) * 1000
    assert parse_max_timestamp(ts, parse_timezone("UTC+3")).strftime("%H:%M") == "15:00"
    assert parse_max_timestamp(ts, parse_timezone("UTC-3")).strftime("%H:%M") == "09:00"


class _OwnerBot:
    async def get_chat_member(self, chat_id, user_id):
        owner = user_id == ADMIN
        return SimpleNamespace(user_id=user_id, is_owner=owner, is_admin=owner, permissions=[])

    async def get_list_admin_chat(self, chat_id):
        return SimpleNamespace(members=[])


def _group_app(tmp_path):
    cfg = BotConfig(
        max_bot_token="dummy",
        delivery_api_url="http://127.0.0.1:1",
        api_login="max_bot",
        api_password="x",
        admin_user_ids=frozenset(),
        db_path=str(tmp_path / "g.db"),
        retry_delays_sec=(0,),
        api_timeout_sec=1.0,
        log_level="INFO",
    )
    bot, dp, api, store, tasks = build_app(cfg)
    owner = _OwnerBot()
    bot.get_chat_member = owner.get_chat_member
    bot.get_list_admin_chat = owner.get_list_admin_chat
    order_calls: list = []

    async def orgs():
        return [
            Organization(1, KAM, "Камышин Нишитяко", "K"),
            Organization(2, TET, "1. Тетрис", "T"),
            Organization(3, NEW, "Новая точка", "N"),
        ]

    async def list_orders(*a, **k):
        order_calls.append(a)
        return []

    api.list_organizations = orgs
    api.list_orders = list_orders
    hs = {h.func_event.__name__: h.func_event for h in dp.event_handlers}
    return hs, api, store, tasks, order_calls


def _group_msg(text, user_id, replies, mid="m1"):
    async def reply(t=None, **k):
        replies.append(t)

    msg = SimpleNamespace(
        sender=SimpleNamespace(user_id=user_id, first_name="U", last_name="", username=None, is_bot=False),
        recipient=SimpleNamespace(chat_id=GROUP, chat_type="chat"),
        timestamp=1798033748089,
        body=SimpleNamespace(text=text, mid=mid),
        reply=reply,
    )
    return SimpleNamespace(message=msg, get_ids=lambda: (GROUP, user_id))


def _callback(payload, user_id, answers):
    async def answer(**k):
        answers.append(k)

    return SimpleNamespace(
        callback=SimpleNamespace(payload=payload, user=SimpleNamespace(first_name="U", username=None)),
        message=SimpleNamespace(recipient=SimpleNamespace(chat_id=GROUP, chat_type="chat")),
        get_ids=lambda: (GROUP, user_id),
        answer=answer,
    )


def _run(coro_fn):
    asyncio.run(coro_fn())


@pytest.mark.parametrize("org,tz,label", [(KAM, "Europe/Moscow", "UTC+3"), (TET, "Asia/Yekaterinburg", "UTC+5")])
def test_setup_one_step_known(tmp_path, org, tz, label) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    answers: list = []

    async def go():
        await hs["handle_callback"](_callback(f"s:{ADMIN}:org:{org}", ADMIN, answers))
        await api.close()

    _run(go)
    s = store.get_chat_settings(GROUP)
    assert s.organization_id == org and s.timezone == tz
    assert label in answers[0]["new_text"]
    assert store.get_pending_setup(GROUP) is None


def test_setup_unknown_pending_flow(tmp_path) -> None:
    hs, api, store, _, order_calls = _group_app(tmp_path)
    answers: list = []
    replies: list = []

    async def go():
        await hs["handle_callback"](_callback(f"s:{ADMIN}:org:{NEW}", ADMIN, answers))
        text = answers[0]["new_text"]
        assert "UTC+3" in text and "UTC+5" in text and "UTC-3" in text and "/cancel" in text
        assert store.get_pending_setup(GROUP).user_id == str(ADMIN)
        assert store.get_chat_settings(GROUP) is None

        # other user does not complete pending and gets no reply
        await hs["handle_regular_message"](_group_msg("UTC+3", OTHER, replies))
        assert replies == [] and store.get_pending_setup(GROUP) is not None

        # invalid input from initiator keeps pending
        await hs["handle_regular_message"](_group_msg("привет", ADMIN, replies))
        assert "UTC+3" in replies[-1] and store.get_pending_setup(GROUP) is not None

        # order-like from initiator while unbound -> hint, no delivery-api call
        await hs["handle_regular_message"](_group_msg("770, тест", ADMIN, replies))
        assert order_calls == [] and store.get_pending_setup(GROUP) is not None

        # valid tz
        await hs["handle_regular_message"](_group_msg("UTC-3", ADMIN, replies))
        s = store.get_chat_settings(GROUP)
        assert s.organization_id == NEW and s.timezone == "UTC-03:00"
        assert store.get_pending_setup(GROUP) is None
        await api.close()

    _run(go)


def test_pending_cancel_and_expiry(tmp_path) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    replies: list = []

    async def go():
        store.set_pending_setup(chat_id=GROUP, user_id=ADMIN, org_id=NEW, org_name="Новая", auth_source="chat_owner")
        await hs["cmd_cancel"](_group_msg("/cancel", OTHER, replies))
        assert store.get_pending_setup(GROUP) is not None
        await hs["cmd_cancel"](_group_msg("/cancel", ADMIN, replies))
        assert replies[-1] == "Настройка отменена." and store.get_pending_setup(GROUP) is None

        # expired pending is ignored
        old = datetime.now(timezone.utc) - _td(minutes=11)
        store.set_pending_setup(chat_id=GROUP, user_id=ADMIN, org_id=NEW, org_name="Новая", auth_source="chat_owner", now=old)
        assert store.get_pending_setup(GROUP) is None
        n = len(replies)
        await hs["handle_regular_message"](_group_msg("UTC+3", ADMIN, replies))
        assert len(replies) == n and store.get_chat_settings(GROUP) is None
        await api.close()

    _run(go)


@pytest.mark.parametrize(
    "text,org,tz",
    [
        ("/bind камышин UTC+3", KAM, "UTC+03:00"),
        ("/bind тетрис", TET, "Asia/Yekaterinburg"),
        ("/bind новая UTC-3", NEW, "UTC-03:00"),
    ],
)
def test_bind_formats(tmp_path, text, org, tz) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    replies: list = []

    async def go():
        await hs["cmd_bind"](_group_msg(text, ADMIN, replies))
        await api.close()

    _run(go)
    s = store.get_chat_settings(GROUP)
    assert s.organization_id == org and s.timezone == tz


def test_bind_unknown_without_tz_asks(tmp_path) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    replies: list = []

    async def go():
        await hs["cmd_bind"](_group_msg("/bind новая", ADMIN, replies))
        await api.close()

    _run(go)
    assert store.get_chat_settings(GROUP) is None and "UTC+3" in replies[-1]


def test_existing_iana_binding_still_valid(tmp_path) -> None:
    store = BotStore(str(tmp_path / "legacy.db"))
    store.upsert_chat_settings(chat_id=GROUP, organization_id=TET, organization_name="1. Тетрис", tz_name="Asia/Yekaterinburg", updated_by="x")
    s = store.get_chat_settings(GROUP)
    assert resolve_tzinfo(s.timezone) is not None



@pytest.mark.parametrize(
    "text,code",
    [
        ("770, Любимая 76А", "770"),
        ("100, текст", "100"),
        ("100,текст", "100"),
        (" 777, адрес", "777"),
        ("85, Антон сам 50 минут", "85"),
        ("770,", None),
        ("100,", None),
        ("100 , текст", None),
        ("25 минут примерно", None),
        ("99999 test", None),
        ("85 Антон сам 50 минут", None),
        ("773. Чайковского", None),
        ("999999", None),
        ("777", None),
        ("20:30 тест", None),
        ("10.12 адрес", None),
        ("5/1", None),
        ("85-ый", None),
        ("привет 777", None),
        ("UTC+3", None),
        ("utc +5", None),
    ],
)
def test_order_code_comma_or_space(text, code) -> None:
    assert parse_order_code(text) == code



@pytest.mark.parametrize(
    "first,last,username,expected",
    [
        ("Ольга", "Александровна", "olga", "Ольга Александровна"),
        ("Иван", None, "ivan", "Иван"),
        ("", "Петров", None, "Петров"),
        ("  ", "", "op_1", "op_1"),
        (None, None, None, ""),
        ("Очень  длинное", "имя " * 30, None, ("Очень длинное " + " ".join(["имя"] * 30))[:60]),
    ],
)
def test_extract_sender_full_name(first, last, username, expected) -> None:
    assert extract_sender_name(SimpleNamespace(first_name=first, last_name=last, username=username)) == expected


def _id_lines(reply: str) -> list[str]:
    return reply.split("\n")


def test_id_dialog_three_lines(tmp_path) -> None:
    hs, api, _ = _handlers(tmp_path, [])
    replies: list = []

    async def go():
        await hs["cmd_id"](_dialog_event("/id", replies))
        await api.close()

    _run(go)
    assert _id_lines(replies[0]) == ["user_id: 226035613", "chat_id: 721933737", "Привязка: недоступна (личный чат)"]


def test_id_group_three_lines(tmp_path) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    replies: list = []

    async def go():
        await hs["cmd_id"](_group_msg("/id", OTHER, replies))
        store.upsert_chat_settings(chat_id=GROUP, organization_id=TET, organization_name="1. Тетрис", tz_name="Asia/Yekaterinburg", updated_by="x")
        await hs["cmd_id"](_group_msg("/id", OTHER, replies))
        await api.close()

    _run(go)
    assert _id_lines(replies[0]) == [f"user_id: {OTHER}", f"chat_id: {GROUP}", "Привязка: не привязан"]
    assert _id_lines(replies[1])[2] == "Привязка: 1. Тетрис"
    assert all(len(_id_lines(r)) == 3 for r in replies)



# ---------------- /setup UX: initiator-only buttons, bound-chat menu ----------------


class _Markup:
    pass


def _buttons(attachments) -> list[tuple[str, str]]:
    out = []
    for att in attachments or []:
        payload = getattr(att, "payload", None)
        rows = getattr(payload, "buttons", None) or []
        for row in rows:
            for btn in row:
                out.append((btn.text, btn.payload))
    return out


def _setup_msg(user_id, replies_with_att):
    async def reply(t=None, attachments=None, **k):
        replies_with_att.append((t, attachments))

    ev = _group_msg("/setup", user_id, [])
    ev.message.reply = reply
    return ev


def test_setup_unbound_shows_points(tmp_path) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    out: list = []

    async def go():
        await hs["cmd_setup"](_setup_msg(ADMIN, out))
        await api.close()

    _run(go)
    text, att = out[0]
    assert text == "Выберите точку для этого чата:" and "Шаг" not in text
    btns = _buttons(att)
    assert len(btns) == 3 and all(p.startswith(f"s:{ADMIN}:org:") for _, p in btns)


def test_setup_bound_menu_toggle_change_and_foreign(tmp_path) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    out: list = []
    answers: list = []

    async def go():
        store.upsert_chat_settings(chat_id=GROUP, organization_id=TET, organization_name="1. Тетрис", tz_name="Asia/Yekaterinburg", updated_by="x")
        await hs["cmd_setup"](_setup_msg(ADMIN, out))
        text, att = out[0]
        assert "Чат привязан:" in text and "Статус: активен" in text and "Округление" not in text
        btns = _buttons(att)
        assert [b[0] for b in btns] == ["Изменить точку", "Деактивировать"]

        # foreign user (even if admin) rejected without changes
        await hs["handle_callback"](_callback(f"s:{ADMIN}:toggle", OTHER, answers))
        assert answers[-1] == {"notification": "Эти кнопки вызвал другой пользователь — напишите /setup сами."}
        assert store.get_chat_settings(GROUP).enabled is True

        # deactivate
        await hs["handle_callback"](_callback(f"s:{ADMIN}:toggle", ADMIN, answers))
        assert store.get_chat_settings(GROUP).enabled is False
        assert "Статус: неактивен" in answers[-1]["new_text"]
        assert [b[0] for b in _buttons(answers[-1]["attachments"])] == ["Изменить точку", "Активировать"]

        # activate
        await hs["handle_callback"](_callback(f"s:{ADMIN}:toggle", ADMIN, answers))
        assert store.get_chat_settings(GROUP).enabled is True
        assert "Статус: активен" in answers[-1]["new_text"]
        assert [b[0] for b in _buttons(answers[-1]["attachments"])] == ["Изменить точку", "Деактивировать"]

        # change point -> list of points, then pick Kamyshin -> clean confirm without buttons
        await hs["handle_callback"](_callback(f"s:{ADMIN}:change", ADMIN, answers))
        assert answers[-1]["new_text"] == "Выберите точку для этого чата:"
        assert len(_buttons(answers[-1]["attachments"])) == 3
        await hs["handle_callback"](_callback(f"s:{ADMIN}:org:{KAM}", ADMIN, answers))
        assert answers[-1]["attachments"] == [] and "Округление" not in answers[-1]["new_text"]
        assert store.get_chat_settings(GROUP).organization_id == KAM

        # foreign user on org button
        await hs["handle_callback"](_callback(f"s:{ADMIN}:org:{TET}", OTHER, answers))
        assert "new_text" not in answers[-1]
        assert store.get_chat_settings(GROUP).organization_id == KAM
        await api.close()

    _run(go)


def test_legacy_setup_payload_rejected(tmp_path) -> None:
    hs, api, store, _, _ = _group_app(tmp_path)
    answers: list = []

    async def go():
        await hs["handle_callback"](_callback(f"setup:org:{TET}", ADMIN, answers))
        await hs["handle_callback"](_callback("s:abc:org:x", ADMIN, answers))
        await api.close()

    _run(go)
    assert answers == [{"notification": "Меню устарело — отправьте /setup заново."}] * 2
    assert store.get_chat_settings(GROUP) is None


def test_disabled_chat_ignores_orders(tmp_path) -> None:
    hs, api, store, tasks, order_calls = _group_app(tmp_path)
    replies: list = []

    async def go():
        store.upsert_chat_settings(chat_id=GROUP, organization_id=TET, organization_name="1. Тетрис", tz_name="Asia/Yekaterinburg", updated_by="x", enabled=False)
        await hs["handle_regular_message"](_group_msg("770, тест", OTHER, replies))
        await api.close()

    _run(go)
    assert replies == [] and order_calls == [] and len(tasks) == 0
    assert store.get_chat_stats(GROUP).total_processed == 0
    assert store.is_message_processed("m1") is False
