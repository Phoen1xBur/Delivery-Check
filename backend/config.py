import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "3306"))
    db_user: str = os.getenv("DB_USER", "delivery_api")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_name: str = os.getenv("DB_NAME", "all_orders")
    token_ttl_days: int = int(os.getenv("TOKEN_TTL_DAYS", "30"))
    login_rate_limit_max: int = int(os.getenv("LOGIN_RATE_LIMIT_MAX", "10"))
    login_rate_limit_window_sec: int = int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SEC", "300"))
    enable_docs: bool = _parse_bool(os.getenv("ENABLE_DOCS"), default=False)
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    trusted_proxy_ips: tuple[str, ...] = tuple(
        ip.strip() for ip in os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",") if ip.strip()
    )


settings = Settings()
