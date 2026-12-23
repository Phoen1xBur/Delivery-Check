from __future__ import annotations

import os
from dataclasses import dataclass


def _parse_int_set(raw: str) -> frozenset[int]:
    result: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        result.add(int(cleaned))
    return frozenset(result)


def _parse_int_tuple(raw: str, default: tuple[int, ...]) -> tuple[int, ...]:
    cleaned_parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not cleaned_parts:
        return default
    return tuple(max(0, int(p)) for p in cleaned_parts)


@dataclass(frozen=True)
class BotConfig:
    max_bot_token: str
    delivery_api_url: str
    api_login: str
    api_password: str
    admin_user_ids: frozenset[int]
    db_path: str
    retry_delays_sec: tuple[int, ...]
    api_timeout_sec: float
    log_level: str

    @classmethod
    def from_env(cls) -> "BotConfig":
        token = os.getenv("MAX_BOT_TOKEN", "").strip()
        api_url = os.getenv("DELIVERY_API_URL", "http://127.0.0.1:8085").strip().rstrip("/")
        api_login = os.getenv("MAX_BOT_API_LOGIN", "max_bot").strip()
        api_password = os.getenv("MAX_BOT_API_PASSWORD", "").strip()
        admin_ids = _parse_int_set(os.getenv("MAX_ADMIN_USER_IDS", ""))
        db_path = os.getenv("BOT_DB_PATH", "/data/bot.db").strip() or "/data/bot.db"
        retry_delays = _parse_int_tuple(os.getenv("RETRY_DELAYS_SEC", "60,30"), (60, 30))
        api_timeout = float(os.getenv("API_TIMEOUT_SEC", "15"))
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

        return cls(
            max_bot_token=token,
            delivery_api_url=api_url,
            api_login=api_login,
            api_password=api_password,
            admin_user_ids=admin_ids,
            db_path=db_path,
            retry_delays_sec=retry_delays,
            api_timeout_sec=api_timeout,
            log_level=log_level,
        )
