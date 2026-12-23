import json
import logging
from contextlib import contextmanager
from typing import Any, Generator

import pymysql
from pymysql.cursors import DictCursor

from config import settings
from security import hash_password

logger = logging.getLogger("delivery_api.db")

API_ONLY_PASSWORD_MARKER = "$api_only$"


@contextmanager
def get_db() -> Generator[pymysql.connections.Connection, None, None]:
    conn = pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        database=settings.db_name,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
        connect_timeout=5,
        read_timeout=15,
        write_timeout=15,
    )
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_api_tables_and_seed() -> None:
    """Create API-only tables without altering legacy tables, and seed password hashes idempotently."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS `api_user_auth` (
                    `user_id` INT(11) NOT NULL,
                    `password_hash` VARCHAR(255) NOT NULL,
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    PRIMARY KEY (`user_id`),
                    CONSTRAINT `fk_api_user_auth_user`
                        FOREIGN KEY (`user_id`) REFERENCES `idealist-users`(`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS `api_tokens` (
                    `id` BIGINT NOT NULL AUTO_INCREMENT,
                    `user_id` INT(11) NOT NULL,
                    `token_hash` CHAR(64) NOT NULL,
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    `expires_at` DATETIME NOT NULL,
                    `revoked` TINYINT(1) NOT NULL DEFAULT 0,
                    `ip_address` VARCHAR(64) DEFAULT NULL,
                    `user_agent` VARCHAR(255) DEFAULT NULL,
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uq_api_tokens_hash` (`token_hash`),
                    KEY `idx_api_tokens_user` (`user_id`),
                    CONSTRAINT `fk_api_tokens_user`
                        FOREIGN KEY (`user_id`) REFERENCES `idealist-users`(`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS `api_audit` (
                    `id` BIGINT NOT NULL AUTO_INCREMENT,
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    `user_id` INT(11) DEFAULT NULL,
                    `user_login` VARCHAR(30) NOT NULL,
                    `ip_address` VARCHAR(64) DEFAULT NULL,
                    `caption_action` VARCHAR(100) NOT NULL,
                    `action` VARCHAR(500) NOT NULL,
                    `entity_type` VARCHAR(32) DEFAULT NULL,
                    `entity_id` VARCHAR(64) DEFAULT NULL,
                    `old_value` TEXT DEFAULT NULL,
                    `new_value` TEXT DEFAULT NULL,
                    PRIMARY KEY (`id`),
                    KEY `idx_api_audit_user` (`user_login`, `id`),
                    KEY `idx_api_audit_created` (`created_at`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
                """
            )

            # Idempotently seed bcrypt hashes for active legacy users that don't yet have api_user_auth
            cur.execute(
                """
                SELECT u.`id`, u.`login`, u.`password`
                FROM `idealist-users` u
                LEFT JOIN `api_user_auth` a ON a.`user_id` = u.`id`
                WHERE u.`deleted` = 0 AND a.`user_id` IS NULL
                """
            )
            rows = cur.fetchall()
            seeded = 0
            for row in rows:
                legacy_pw = row.get("password") or ""
                if not legacy_pw or legacy_pw == API_ONLY_PASSWORD_MARKER:
                    continue
                pw_hash = hash_password(legacy_pw)
                cur.execute(
                    """
                    INSERT IGNORE INTO `api_user_auth` (`user_id`, `password_hash`)
                    VALUES (%s, %s)
                    """,
                    (row["id"], pw_hash),
                )
                seeded += 1
            if seeded:
                logger.info("Seeded bcrypt auth records for %d active user(s)", seeded)


def write_audit(
    cur: DictCursor,
    *,
    user_id: int | None,
    user_login: str,
    ip_address: str | None,
    caption_action: str,
    action: str,
    entity_type: str | None = None,
    entity_id: str | None = None,
    old_value: Any = None,
    new_value: Any = None,
    sync_legacy: bool = True,
) -> None:
    old_json = json.dumps(old_value, ensure_ascii=False) if old_value is not None else None
    new_json = json.dumps(new_value, ensure_ascii=False) if new_value is not None else None

    cur.execute(
        """
        INSERT INTO `api_audit`
            (`user_id`, `user_login`, `ip_address`, `caption_action`, `action`,
             `entity_type`, `entity_id`, `old_value`, `new_value`)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            user_id,
            user_login[:30],
            (ip_address or "")[:64] or None,
            caption_action[:100],
            action[:500],
            entity_type[:32] if entity_type else None,
            str(entity_id)[:64] if entity_id is not None else None,
            old_json,
            new_json,
        ),
    )

    if sync_legacy:
        cur.execute(
            """
            INSERT INTO `idealist-users-action` (`user`, `caption-action`, `action`)
            VALUES (%s, %s, %s)
            """,
            (user_login[:30], caption_action[:100], action[:100]),
        )
