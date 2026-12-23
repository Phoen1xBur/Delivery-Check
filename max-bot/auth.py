from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Literal

logger = logging.getLogger("max_bot.auth")

AuthSource = Literal["global_admin", "chat_owner", "chat_admin", "not_admin", "api_error", "dialog"]

DIALOG_ERROR_MARKER = "not available for dialogs"


def _is_dialog_error(exc: Exception) -> bool:
    return DIALOG_ERROR_MARKER in str(exc).lower()


def is_dialog_chat_type(chat_type: object) -> bool:
    value = getattr(chat_type, "value", chat_type)
    return isinstance(value, str) and value.lower() == "dialog"


@dataclass(frozen=True)
class AuthDecision:
    allowed: bool
    auth_source: AuthSource
    is_owner: bool = False
    is_admin: bool = False
    permissions: tuple[str, ...] = ()
    error: str | None = None


class ChatAdminAuthorizer:
    """
    Authorizes config commands for:
    1) Global admins listed in MAX_ADMIN_USER_IDS (auth_source='global_admin')
    2) MAX group chat owner or admin fetched live via MAX API (auth_source='chat_owner' / 'chat_admin')
       with a short in-memory TTL cache. Fails closed on MAX API errors.
    """

    def __init__(
        self,
        bot: Any,
        global_admin_ids: frozenset[int],
        cache_ttl_sec: float = 60.0,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._bot = bot
        self._global_admin_ids = global_admin_ids
        self._cache_ttl_sec = cache_ttl_sec
        self._monotonic = monotonic_fn
        self._cache: dict[tuple[int, int], tuple[float, AuthDecision]] = {}

    def is_global_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self._global_admin_ids

    async def inspect_chat_member(
        self,
        chat_id: int | None,
        user_id: int | None,
        *,
        use_cache: bool = True,
        chat_type: object = None,
    ) -> AuthDecision:
        if is_dialog_chat_type(chat_type):
            return AuthDecision(allowed=False, auth_source="dialog")
        if chat_id is None or user_id is None:
            return AuthDecision(allowed=False, auth_source="not_admin", error="missing chat_id or user_id")

        cache_key = (chat_id, user_id)
        now = self._monotonic()
        if use_cache:
            cached = self._cache.get(cache_key)
            if cached and (now - cached[0]) < self._cache_ttl_sec:
                return cached[1]

        member_err: Exception | None = None
        member: Any = None
        try:
            member = await self._bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        except Exception as exc:
            if _is_dialog_error(exc):
                logger.info("chat_id=%s is a dialog (MAX reported); skipping admin check", chat_id)
                return AuthDecision(allowed=False, auth_source="dialog")
            member_err = exc
            logger.warning(
                "MAX get_chat_member failed for chat_id=%s user_id=%s: %s: %s",
                chat_id,
                user_id,
                type(exc).__name__,
                exc,
            )

        if member is not None:
            decision = self._decision_from_member(member, from_admin_list=False)
            self._cache[cache_key] = (now, decision)
            logger.info(
                "MAX member check chat_id=%s user_id=%s -> source=%s owner=%s admin=%s perms=%s",
                chat_id,
                user_id,
                decision.auth_source,
                decision.is_owner,
                decision.is_admin,
                list(decision.permissions),
            )
            return decision

        # Fallback: check get_list_admin_chat (handles cases where /members is restricted or empty)
        try:
            admins_resp = await self._bot.get_list_admin_chat(chat_id=chat_id)
            admins = getattr(admins_resp, "members", None) or []
            for adm in admins:
                if getattr(adm, "user_id", None) == user_id:
                    decision = self._decision_from_member(adm, from_admin_list=True)
                    self._cache[cache_key] = (now, decision)
                    logger.info(
                        "MAX admin-list check chat_id=%s user_id=%s -> source=%s owner=%s admin=%s perms=%s",
                        chat_id,
                        user_id,
                        decision.auth_source,
                        decision.is_owner,
                        decision.is_admin,
                        list(decision.permissions),
                    )
                    return decision
            if member_err is None:
                decision = AuthDecision(allowed=False, auth_source="not_admin")
                self._cache[cache_key] = (now, decision)
                return decision
        except Exception as exc:
            if _is_dialog_error(exc):
                logger.info("chat_id=%s is a dialog (MAX reported); skipping admin check", chat_id)
                return AuthDecision(allowed=False, auth_source="dialog")
            logger.error(
                "MAX get_list_admin_chat failed for chat_id=%s user_id=%s: %s: %s",
                chat_id,
                user_id,
                type(exc).__name__,
                exc,
            )
            err_msg = f"{type(exc).__name__}: {exc}"
            if member_err is not None:
                err_msg = f"get_chat_member={type(member_err).__name__}: {member_err}; get_list_admin_chat={err_msg}"
            # Fail closed and do NOT cache errors
            return AuthDecision(allowed=False, auth_source="api_error", error=err_msg)

        # member_err occurred, admins list succeeded and user was not in admins list
        decision = AuthDecision(allowed=False, auth_source="not_admin")
        self._cache[cache_key] = (now, decision)
        return decision

    async def authorize(self, chat_id: int | None, user_id: int | None, chat_type: object = None) -> AuthDecision:
        if is_dialog_chat_type(chat_type):
            return AuthDecision(allowed=False, auth_source="dialog")
        if self.is_global_admin(user_id):
            logger.info("Authorized user_id=%s in chat_id=%s via global_admin", user_id, chat_id)
            return AuthDecision(allowed=True, auth_source="global_admin")
        return await self.inspect_chat_member(chat_id, user_id, use_cache=True)

    @staticmethod
    def _decision_from_member(member: Any, *, from_admin_list: bool) -> AuthDecision:
        is_owner = bool(getattr(member, "is_owner", False))
        is_admin = bool(getattr(member, "is_admin", False)) or from_admin_list
        raw_perms = getattr(member, "permissions", None) or []
        perms = tuple(str(p) for p in raw_perms)
        if is_owner:
            return AuthDecision(
                allowed=True,
                auth_source="chat_owner",
                is_owner=True,
                is_admin=is_admin,
                permissions=perms,
            )
        if is_admin:
            return AuthDecision(
                allowed=True,
                auth_source="chat_admin",
                is_owner=False,
                is_admin=True,
                permissions=perms,
            )
        return AuthDecision(
            allowed=False,
            auth_source="not_admin",
            is_owner=False,
            is_admin=False,
            permissions=perms,
        )
