from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Awaitable, Callable, Literal, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from api_client import DeliveryApiClient, DeliveryApiError, Order
from store import BotStore, ChatSettings

logger = logging.getLogger("max_bot.logic")

ORDER_CODE_RE = re.compile(r"^\s*(\d{1,6})(?:\s*,|\s+(?=\S))")
DIGIT_PREFIX_RE = re.compile(r"^\s*\d{1,6}\b")


def parse_order_code(text: str | None) -> str | None:
    """Extract leading 1..6 digit order code followed by a comma or by whitespace and more text
    (e.g. '770, Любимая 76А', '85 Антон сам 50 минут'). Bare numbers, '20:30', '10.12', '5/1', '85-ый' are ignored."""
    if not text:
        return None
    match = ORDER_CODE_RE.match(text)
    if not match:
        return None
    return match.group(1)


def starts_with_digits_without_comma(text: str | None) -> bool:
    """Diagnostic helper for logging ignored digit-prefixed messages during testing."""
    if not text:
        return False
    return bool(DIGIT_PREFIX_RE.match(text)) and not bool(ORDER_CODE_RE.match(text))


def round_datetime_minutes(dt: datetime, round_minutes: int) -> datetime:
    """Round datetime to the nearest N minutes (half-up). round_minutes <= 1 returns dt unchanged."""
    if round_minutes <= 1:
        return dt.replace(second=0, microsecond=0)
    total_seconds = dt.minute * 60 + dt.second + dt.microsecond / 1_000_000.0
    step_seconds = round_minutes * 60
    rounded_steps = int((total_seconds + step_seconds / 2.0) // step_seconds)
    base = dt.replace(minute=0, second=0, microsecond=0)
    return base + timedelta(minutes=rounded_steps * round_minutes)


_UTC_OFFSET_RE = re.compile(r"^\s*(?:utc|gmt)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?\s*$", re.IGNORECASE)
_NORMALIZED_OFFSET_RE = re.compile(r"^UTC([+-])(\d{2}):(\d{2})$")
_MIN_OFFSET_MIN = -12 * 60
_MAX_OFFSET_MIN = 14 * 60


def _format_offset(total_minutes: int) -> str:
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def parse_timezone(raw: str | None) -> str | None:
    """
    Parse user input into a normalized timezone name.
    'UTC+3' -> 'UTC+03:00', 'UTC-3' -> 'UTC-03:00', 'UTC+5:30' -> 'UTC+05:30',
    IANA names ('Europe/Moscow') are returned as-is. Returns None if invalid.
    Sign is taken literally (UTC+3 = 3 hours AHEAD of UTC), unlike POSIX Etc/GMT+N.
    """
    text = (raw or "").strip()
    if not text:
        return None
    if text.upper() in ("UTC", "GMT"):
        return "UTC+00:00"
    match = _UTC_OFFSET_RE.match(text)
    if match:
        sign, hours_raw, minutes_raw = match.groups()
        hours = int(hours_raw)
        minutes = int(minutes_raw) if minutes_raw else 0
        if minutes >= 60:
            return None
        total = hours * 60 + minutes
        if sign == "-":
            total = -total
        if not _MIN_OFFSET_MIN <= total <= _MAX_OFFSET_MIN:
            return None
        return _format_offset(total)
    if "/" not in text or " " in text:
        return None
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return text


def resolve_tzinfo(tz_name: str) -> tzinfo:
    """Turn a stored timezone name (IANA or normalized 'UTC+HH:MM') into tzinfo."""
    match = _NORMALIZED_OFFSET_RE.match(tz_name or "")
    if match:
        sign, hours, minutes = match.groups()
        delta = timedelta(hours=int(hours), minutes=int(minutes))
        return timezone(delta if sign == "+" else -delta)
    return ZoneInfo(tz_name)


def tz_label(tz_name: str) -> str:
    """Human label, e.g. 'Europe/Moscow (UTC+3)' or 'UTC+05:30'."""
    if _NORMALIZED_OFFSET_RE.match(tz_name or ""):
        return tz_name
    try:
        offset = datetime.now(resolve_tzinfo(tz_name)).utcoffset() or timedelta(0)
    except (ZoneInfoNotFoundError, ValueError):
        return tz_name
    total = int(offset.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    hours, minutes = divmod(abs(total), 60)
    suffix = f"{hours}" if minutes == 0 else f"{hours}:{minutes:02d}"
    return f"{tz_name} (UTC{sign}{suffix})"


def parse_max_timestamp(
    ts: int | float | None,
    tz_name: str,
    round_minutes: int = 0,
) -> datetime:
    """Convert MAX Unix timestamp (milliseconds or seconds, UTC) to local timezone."""
    tz = resolve_tzinfo(tz_name)
    if ts is None:
        utc_dt = datetime.now(timezone.utc)
    else:
        ts_val = float(ts)
        # MAX sends milliseconds; defensively support seconds as well.
        if ts_val > 10_000_000_000:
            ts_val /= 1000.0
        utc_dt = datetime.fromtimestamp(ts_val, tz=timezone.utc)
    local_dt = utc_dt.astimezone(tz)
    if round_minutes > 1:
        local_dt = round_datetime_minutes(local_dt, round_minutes)
    return local_dt


def extract_sender_name(sender: Any) -> str:
    """Operator display name: 'first_name last_name' (whatever exists), else username, else ''."""
    if sender is None:
        return ""
    first_name = (getattr(sender, "first_name", None) or "").strip()
    last_name = (getattr(sender, "last_name", None) or "").strip()
    raw = " ".join(p for p in (first_name, last_name) if p)
    if not raw:
        raw = (getattr(sender, "username", None) or "").strip()
    return " ".join(raw.split())[:60]

def format_note(local_dt: datetime, sender_name: str) -> str:
    hhmm = local_dt.strftime("%H:%M")
    cleaned_name = " ".join((sender_name or "").split())
    if cleaned_name:
        return f"{hhmm} {cleaned_name}"
    return hhmm


def merge_description(existing: str | None, note: str, max_length: int = 5000) -> tuple[str, bool]:
    """Append note non-destructively using '; '. Returns (new_description, changed)."""
    clean_note = note.strip()
    if not clean_note:
        return (existing or "", False)
    current = (existing or "").strip()
    if not current:
        return (clean_note[:max_length], True)

    segments = [seg.strip() for seg in re.split(r"[;|]", current) if seg.strip()]
    if clean_note in segments or clean_note == current:
        return (current, False)

    combined = f"{current}; {clean_note}"
    if len(combined) > max_length:
        combined = combined[:max_length]
    return (combined, True)


@dataclass(frozen=True)
class MatchResult:
    status: Literal["matched", "not_found", "ambiguous"]
    order: Order | None = None
    candidates: tuple[Order, ...] = ()


def match_orders(orders: Sequence[Order], raw_digits: str) -> MatchResult:
    """Match an order within an organization by exact code first, then 3+ digit suffix."""
    active = [o for o in orders if not o.deleted]
    if not active:
        return MatchResult(status="not_found")

    try:
        parsed_int = int(raw_digits)
    except ValueError:
        return MatchResult(status="not_found")

    exact = [o for o in active if o.code == parsed_int]
    if len(exact) == 1:
        return MatchResult(status="matched", order=exact[0], candidates=(exact[0],))
    if len(exact) > 1:
        return MatchResult(status="ambiguous", candidates=tuple(exact))

    if len(raw_digits) >= 3:
        suffix_matches = [o for o in active if str(o.code).endswith(raw_digits)]
        if len(suffix_matches) == 1:
            return MatchResult(status="matched", order=suffix_matches[0], candidates=(suffix_matches[0],))
        if len(suffix_matches) > 1:
            return MatchResult(status="ambiguous", candidates=tuple(suffix_matches))

    return MatchResult(status="not_found")


def search_dates_for_local_dt(local_dt: datetime) -> list[date]:
    """
    Primary search date is the local date of the organization.
    Between 00:00 and 02:59 local time, also allow fallback to the previous calendar day
    because MariaDB create_date uses Europe/Moscow (UTC+3), which lags UTC+5 by 2 hours.
    """
    today = local_dt.date()
    if local_dt.hour < 3:
        return [today, today - timedelta(days=1)]
    return [today]


@dataclass(frozen=True)
class ProcessOutcome:
    status: Literal["updated", "already_present", "not_found", "ambiguous", "api_error", "skipped_duplicate"]
    order_id: int | None = None
    order_code: int | None = None
    note_written: str | None = None
    reply_text: str | None = None


async def process_order_message(
    *,
    api: DeliveryApiClient,
    store: BotStore,
    settings: ChatSettings,
    message_id: str,
    raw_digits: str,
    timestamp: int | float | None,
    sender_name: str,
    retry_delays_sec: Sequence[int] = (60, 30),
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ProcessOutcome:
    """Lookup order with retries and update description non-destructively."""
    if store.is_message_processed(message_id):
        logger.info("Skipping already processed message_id=%s", message_id)
        return ProcessOutcome(status="skipped_duplicate")

    local_dt = parse_max_timestamp(timestamp, settings.timezone, settings.round_minutes)
    note = format_note(local_dt, sender_name)
    dates_to_check = search_dates_for_local_dt(local_dt)

    attempts = [0, *retry_delays_sec]
    last_error: Exception | None = None

    for idx, delay in enumerate(attempts):
        if delay > 0:
            logger.info(
                "Order %s not found yet (org=%s); waiting %ss before retry %s/%s",
                raw_digits,
                settings.organization_name,
                delay,
                idx,
                len(attempts) - 1,
            )
            await sleep_fn(delay)

        match_res = MatchResult(status="not_found")
        try:
            for check_date in dates_to_check:
                orders = await api.list_orders(check_date, settings.organization_id)
                match_res = match_orders(orders, raw_digits)
                if match_res.status != "not_found":
                    break
        except DeliveryApiError as exc:
            last_error = exc
            logger.warning("API error looking up order %s on attempt %s: %s", raw_digits, idx + 1, exc)
            continue

        if match_res.status == "ambiguous":
            codes = ", ".join(str(o.code) for o in match_res.candidates[:10])
            reply = f"Найдено несколько заказов на {raw_digits}: {codes} — напишите полный номер."
            store.record_processed_message(
                message_id=message_id,
                chat_id=settings.chat_id,
                order_id=None,
                order_code=None,
                note_written=None,
                status="ambiguous",
            )
            logger.warning(
                "Ambiguous order match chat=%s org=%s digits=%s candidates=%s",
                settings.chat_id,
                settings.organization_name,
                raw_digits,
                codes,
            )
            return ProcessOutcome(status="ambiguous", reply_text=reply)

        if match_res.status == "matched" and match_res.order is not None:
            order = match_res.order
            new_desc, changed = merge_description(order.description, note)
            if not changed:
                store.record_processed_message(
                    message_id=message_id,
                    chat_id=settings.chat_id,
                    order_id=order.id,
                    order_code=order.code,
                    note_written=note,
                    status="already_present",
                )
                logger.info(
                    "Note already present for order id=%s code=%s (chat=%s)",
                    order.id,
                    order.code,
                    settings.chat_id,
                )
                return ProcessOutcome(
                    status="already_present",
                    order_id=order.id,
                    order_code=order.code,
                    note_written=note,
                )

            try:
                await api.patch_order_description(order.id, new_desc)
            except DeliveryApiError as exc:
                logger.error("Failed to patch order id=%s code=%s: %s", order.id, order.code, exc)
                store.record_processed_message(
                    message_id=message_id,
                    chat_id=settings.chat_id,
                    order_id=order.id,
                    order_code=order.code,
                    note_written=None,
                    status="api_error",
                )
                return ProcessOutcome(
                    status="api_error",
                    order_id=order.id,
                    order_code=order.code,
                    reply_text=f"Не удалось обновить заказ {order.code}: ошибка API.",
                )

            store.record_processed_message(
                message_id=message_id,
                chat_id=settings.chat_id,
                order_id=order.id,
                order_code=order.code,
                note_written=note,
                status="updated",
            )
            logger.info(
                "Updated order id=%s code=%s org=%s note=%r",
                order.id,
                order.code,
                settings.organization_name,
                note,
            )
            return ProcessOutcome(
                status="updated",
                order_id=order.id,
                order_code=order.code,
                note_written=note,
            )

    if last_error is not None:
        store.record_processed_message(
            message_id=message_id,
            chat_id=settings.chat_id,
            order_id=None,
            order_code=None,
            note_written=None,
            status="api_error",
        )
        return ProcessOutcome(
            status="api_error",
            reply_text=f"Не удалось проверить заказ {raw_digits}: ошибка связи с Delivery-Check API.",
        )

    store.record_processed_message(
        message_id=message_id,
        chat_id=settings.chat_id,
        order_id=None,
        order_code=None,
        note_written=None,
        status="not_found",
    )
    logger.warning(
        "Order not found after retries chat=%s org=%s digits=%s dates=%s",
        settings.chat_id,
        settings.organization_name,
        raw_digits,
        [d.isoformat() for d in dates_to_check],
    )
    return ProcessOutcome(
        status="not_found",
        reply_text=(
            f"Заказ {raw_digits} за сегодня не найден. "
            "Убедитесь в корректности номера и продублируйте сообщение с полным номером заказа."
        ),
    )
