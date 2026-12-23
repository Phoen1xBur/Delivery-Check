import logging
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from pymysql.err import IntegrityError, MySQLError

from config import settings
from db import API_ONLY_PASSWORD_MARKER, get_db, init_api_tables_and_seed, write_audit
from schemas import (
    AuditEntryOut,
    AuditListResponse,
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    OrderCreateRequest,
    OrderListResponse,
    OrderOut,
    OrderPatchRequest,
    OrganizationOut,
    UserCreateRequest,
    UserPatchRequest,
    UserPublic,
)
from security import (
    SlidingWindowRateLimiter,
    generate_token,
    hash_password,
    hash_token,
    verify_password,
)

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("delivery_api")

login_limiter = SlidingWindowRateLimiter(
    max_attempts=settings.login_rate_limit_max,
    window_seconds=settings.login_rate_limit_window_sec,
)
ip_login_limiter = SlidingWindowRateLimiter(
    max_attempts=settings.login_rate_limit_max * 3,
    window_seconds=settings.login_rate_limit_window_sec,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("Initializing Delivery-Check API tables and auth seeder")
    init_api_tables_and_seed()
    yield
    logger.info("Shutting down Delivery-Check API")


app = FastAPI(
    title="Delivery-Check API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url="/redoc" if settings.enable_docs else None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)


def get_client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if peer in settings.trusted_proxy_ips:
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            first_ip = forwarded_for.split(",")[0].strip()
            if first_ip:
                return first_ip
        real_ip = request.headers.get("x-real-ip")
        if real_ip:
            return real_ip.strip()
    return peer


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Authorization header")
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Authorization header")
    return parts[1].strip()


class AuthContext:
    def __init__(self, user: UserPublic, token_hash: str) -> None:
        self.user = user
        self.token_hash = token_hash


def get_current_auth(authorization: str | None = Header(default=None)) -> AuthContext:
    raw_token = _extract_bearer_token(authorization)
    t_hash = hash_token(raw_token)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT t.`expires_at`, t.`revoked`,
                           u.`id`, u.`login`, u.`isAdmin`, u.`deleted`
                    FROM `api_tokens` t
                    JOIN `idealist-users` u ON u.`id` = t.`user_id`
                    WHERE t.`token_hash` = %s
                    LIMIT 1
                    """,
                    (t_hash,),
                )
                row = cur.fetchone()
    except MySQLError:
        logger.exception("Database error during token validation")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database unavailable")

    if not row or row["revoked"] or row["deleted"] or row["expires_at"] <= now_utc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

    return AuthContext(
        user=UserPublic(
            id=int(row["id"]),
            login=str(row["login"]),
            is_admin=bool(row["isAdmin"]),
            deleted=bool(row["deleted"]),
        ),
        token_hash=t_hash,
    )


def require_admin(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    if not auth.user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required")
    return auth


def _row_to_order(row: dict[str, Any]) -> OrderOut:
    return OrderOut(
        id=int(row["id"]),
        code=int(row["code"]),
        order_time=str(row["order_time"] or "00:00"),
        step=str(row["step"] or "00:00"),
        addr_phone=str(row["addr_phone"] or ""),
        can_delivered=str(row["can_delivered"] or "00:00"),
        courier_received=str(row["courier_received"] or ""),
        courier_gave=str(row["courier_gave"] or ""),
        last=str(row["last"] or ""),
        description=str(row["description"] or ""),
        organization_id=str(row["organization_id"] or ""),
        deleted=bool(row["deleted"]),
        delivery=bool(row["delivery"]),
        create_date=row["create_date"],
        unique_code=str(row["unique_code"] or ""),
    )


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
    except MySQLError:
        logger.exception("Health check DB error")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")
    return {"status": "ok"}


@app.post("/api/v1/auth/login", response_model=LoginResponse)
def login(payload: LoginRequest, request: Request) -> LoginResponse:
    client_ip = get_client_ip(request)
    login_clean = payload.login.strip()
    rate_key = f"{client_ip}:{login_clean.lower()}"

    if login_limiter.is_limited(rate_key) or ip_login_limiter.is_limited(client_ip):
        logger.warning("Rate limit exceeded for login attempt from ip=%s", client_ip)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Try again later.",
        )

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.`id`, u.`login`, u.`password` AS legacy_password,
                           u.`isAdmin`, u.`deleted`, a.`password_hash`
                    FROM `idealist-users` u
                    LEFT JOIN `api_user_auth` a ON a.`user_id` = u.`id`
                    WHERE u.`login` = %s AND u.`deleted` = 0
                    LIMIT 1
                    """,
                    (login_clean,),
                )
                row = cur.fetchone()

                if not row:
                    login_limiter.record_failure(rate_key)
                    ip_login_limiter.record_failure(client_ip)
                    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

                pw_hash = row.get("password_hash")
                if not pw_hash:
                    legacy_pw = row.get("legacy_password") or ""
                    if legacy_pw and legacy_pw != API_ONLY_PASSWORD_MARKER and legacy_pw == payload.password:
                        pw_hash = hash_password(payload.password)
                        cur.execute(
                            "INSERT IGNORE INTO `api_user_auth` (`user_id`, `password_hash`) VALUES (%s, %s)",
                            (row["id"], pw_hash),
                        )
                    else:
                        login_limiter.record_failure(rate_key)
                        ip_login_limiter.record_failure(client_ip)
                        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
                elif not verify_password(payload.password, pw_hash):
                    login_limiter.record_failure(rate_key)
                    ip_login_limiter.record_failure(client_ip)
                    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

                login_limiter.reset(rate_key)
                raw_token = generate_token()
                t_hash = hash_token(raw_token)
                expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=settings.token_ttl_days)
                user_agent = (request.headers.get("user-agent") or "")[:255] or None

                cur.execute(
                    """
                    INSERT INTO `api_tokens` (`user_id`, `token_hash`, `expires_at`, `ip_address`, `user_agent`)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (row["id"], t_hash, expires_at, client_ip[:64], user_agent),
                )
                write_audit(
                    cur,
                    user_id=int(row["id"]),
                    user_login=str(row["login"]),
                    ip_address=client_ip,
                    caption_action="Авторизация",
                    action="Вход в систему",
                    entity_type="auth",
                    entity_id=str(row["id"]),
                )
    except HTTPException:
        raise
    except MySQLError:
        logger.exception("Database error during login")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return LoginResponse(
        token=raw_token,
        expires_at=expires_at.replace(tzinfo=timezone.utc),
        user=UserPublic(
            id=int(row["id"]),
            login=str(row["login"]),
            is_admin=bool(row["isAdmin"]),
            deleted=False,
        ),
    )


@app.post("/api/v1/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(auth: AuthContext = Depends(get_current_auth)) -> None:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE `api_tokens` SET `revoked` = 1 WHERE `token_hash` = %s",
                    (auth.token_hash,),
                )
    except MySQLError:
        logger.exception("Database error during logout")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")


@app.get("/api/v1/auth/me", response_model=UserPublic)
def me(auth: AuthContext = Depends(get_current_auth)) -> UserPublic:
    return auth.user


@app.post("/api/v1/auth/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
) -> None:
    client_ip = get_client_ip(request)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT `password_hash` FROM `api_user_auth` WHERE `user_id` = %s LIMIT 1",
                    (auth.user.id,),
                )
                row = cur.fetchone()
                if not row or not verify_password(payload.old_password, row["password_hash"]):
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid current password")

                new_hash = hash_password(payload.new_password)
                cur.execute(
                    "UPDATE `api_user_auth` SET `password_hash` = %s WHERE `user_id` = %s",
                    (new_hash, auth.user.id),
                )
                cur.execute(
                    "UPDATE `api_tokens` SET `revoked` = 1 WHERE `user_id` = %s",
                    (auth.user.id,),
                )
                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="CHANGE",
                    action="Смена пароля",
                    entity_type="user",
                    entity_id=str(auth.user.id),
                )
    except HTTPException:
        raise
    except MySQLError:
        logger.exception("Database error during change_password")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")


@app.get("/api/v1/organizations", response_model=list[OrganizationOut])
def list_organizations(_auth: AuthContext = Depends(get_current_auth)) -> list[OrganizationOut]:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT `id`, `org_id`, `org_name`, `org_code` FROM `organization` ORDER BY `id` ASC")
                rows = cur.fetchall()
    except MySQLError:
        logger.exception("Database error listing organizations")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return [
        OrganizationOut(
            id=int(r["id"]),
            org_id=str(r["org_id"]),
            org_name=str(r["org_name"]),
            org_code=str(r["org_code"]),
        )
        for r in rows
    ]


@app.get("/api/v1/orders", response_model=OrderListResponse)
def list_orders(
    order_date: date | None = Query(default=None, alias="date"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    organization_id: str | None = Query(default=None, max_length=40),
    delivery: Literal["all", "delivery", "pickup", "0", "1"] = Query(default="all"),
    include_deleted: bool = Query(default=False),
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    _auth: AuthContext = Depends(get_current_auth),
) -> OrderListResponse:
    where: list[str] = []
    params: list[Any] = []

    if order_date is not None:
        where.append("`create_date` = %s")
        params.append(order_date)
    else:
        if date_from is not None:
            where.append("`create_date` >= %s")
            params.append(date_from)
        if date_to is not None:
            where.append("`create_date` <= %s")
            params.append(date_to)
        if date_from is None and date_to is None:
            where.append("`create_date` = CURDATE()")

    if not include_deleted:
        where.append("`deleted` = 0")

    if organization_id:
        where.append("`organization_id` = %s")
        params.append(organization_id)

    if delivery in ("delivery", "1"):
        where.append("`delivery` = 1")
    elif delivery in ("pickup", "0"):
        where.append("`delivery` = 0")

    if search and search.strip():
        like_term = f"%{search.strip()}%"
        where.append(
            "(CAST(`code` AS CHAR) LIKE %s OR `addr_phone` LIKE %s OR `description` LIKE %s OR `courier_received` LIKE %s)"
        )
        params.extend([like_term, like_term, like_term, like_term])

    where_sql = " AND ".join(where) if where else "1=1"

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) AS cnt FROM `orders` WHERE {where_sql}", params)
                total = int(cur.fetchone()["cnt"])
                cur.execute(
                    f"""
                    SELECT `id`, `code`, `order_time`, `step`, `addr_phone`, `can_delivered`,
                           `courier_received`, `courier_gave`, `last`, `description`,
                           `organization_id`, `deleted`, `delivery`, `create_date`, `unique_code`
                    FROM `orders`
                    WHERE {where_sql}
                    ORDER BY `id` DESC
                    LIMIT %s OFFSET %s
                    """,
                    [*params, limit, offset],
                )
                rows = cur.fetchall()
    except MySQLError:
        logger.exception("Database error listing orders")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return OrderListResponse(items=[_row_to_order(r) for r in rows], total=total)


@app.get("/api/v1/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, _auth: AuthContext = Depends(get_current_auth)) -> OrderOut:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT `id`, `code`, `order_time`, `step`, `addr_phone`, `can_delivered`,
                           `courier_received`, `courier_gave`, `last`, `description`,
                           `organization_id`, `deleted`, `delivery`, `create_date`, `unique_code`
                    FROM `orders`
                    WHERE `id` = %s
                    LIMIT 1
                    """,
                    (order_id,),
                )
                row = cur.fetchone()
    except MySQLError:
        logger.exception("Database error fetching order id=%s", order_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return _row_to_order(row)


@app.post("/api/v1/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: OrderCreateRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
) -> OrderOut:
    client_ip = get_client_ip(request)
    unique_code = str(uuid.uuid4())
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO `orders`
                        (`code`, `order_time`, `step`, `addr_phone`, `can_delivered`,
                         `courier_received`, `courier_gave`, `last`, `description`,
                         `organization_id`, `deleted`, `delivery`, `create_date`, `unique_code`)
                    VALUES (%s, %s, %s, %s, %s, '', '', '', %s, %s, 0, %s, %s, %s)
                    """,
                    (
                        payload.code,
                        payload.order_time,
                        payload.step,
                        payload.addr_phone,
                        payload.can_delivered,
                        payload.description,
                        payload.organization_id,
                        1 if payload.delivery else 0,
                        payload.create_date,
                        unique_code,
                    ),
                )
                new_id = int(cur.lastrowid)
                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="CREATE",
                    action=f"Создание предзаказа на дату {payload.create_date.strftime('%d.%m.%Y')}",
                    entity_type="order",
                    entity_id=str(new_id),
                    new_value=payload.model_dump(mode="json"),
                )
                cur.execute(
                    """
                    SELECT `id`, `code`, `order_time`, `step`, `addr_phone`, `can_delivered`,
                           `courier_received`, `courier_gave`, `last`, `description`,
                           `organization_id`, `deleted`, `delivery`, `create_date`, `unique_code`
                    FROM `orders`
                    WHERE `id` = %s
                    """,
                    (new_id,),
                )
                row = cur.fetchone()
    except MySQLError:
        logger.exception("Database error creating order")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return _row_to_order(row)


@app.patch("/api/v1/orders/{order_id}", response_model=OrderOut)
def patch_order(
    order_id: int,
    payload: OrderPatchRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
) -> OrderOut:
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields provided to update")

    client_ip = get_client_ip(request)
    allowed_columns = {
        "courier_received": "courier_received",
        "courier_gave": "courier_gave",
        "can_delivered": "can_delivered",
        "last": "last",
        "description": "description",
        "deleted": "deleted",
    }

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT `id`, `code`, `order_time`, `step`, `addr_phone`, `can_delivered`,
                           `courier_received`, `courier_gave`, `last`, `description`,
                           `organization_id`, `deleted`, `delivery`, `create_date`, `unique_code`
                    FROM `orders`
                    WHERE `id` = %s
                    LIMIT 1
                    """,
                    (order_id,),
                )
                existing = cur.fetchone()
                if not existing:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

                set_clauses: list[str] = []
                params: list[Any] = []
                old_diff: dict[str, Any] = {}
                new_diff: dict[str, Any] = {}
                audit_parts: list[str] = []

                field_labels = {
                    "courier_received": "Курьер взял",
                    "courier_gave": "Курьер отдал",
                    "can_delivered": "Должны привезти",
                    "last": "Остаток",
                    "description": "Описание",
                    "deleted": "Удалён",
                }

                for key, val in updates.items():
                    col = allowed_columns[key]
                    db_val = (1 if val else 0) if key == "deleted" else val
                    set_clauses.append(f"`{col}` = %s")
                    params.append(db_val)
                    old_diff[key] = bool(existing[col]) if key == "deleted" else (existing[col] or "")
                    new_diff[key] = val
                    if key != "last" or len(updates) == 1:
                        shown = "[Удалено]" if (key == "courier_gave" and val == "") else val
                        audit_parts.append(f"{field_labels[key]} = {shown}")

                params.append(order_id)
                cur.execute(
                    f"UPDATE `orders` SET {', '.join(set_clauses)} WHERE `id` = %s",
                    params,
                )

                action_text = f"Заказ № {existing['code']} | " + "; ".join(audit_parts)
                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="UPDATE",
                    action=action_text,
                    entity_type="order",
                    entity_id=str(order_id),
                    old_value=old_diff,
                    new_value=new_diff,
                )

                cur.execute(
                    """
                    SELECT `id`, `code`, `order_time`, `step`, `addr_phone`, `can_delivered`,
                           `courier_received`, `courier_gave`, `last`, `description`,
                           `organization_id`, `deleted`, `delivery`, `create_date`, `unique_code`
                    FROM `orders`
                    WHERE `id` = %s
                    """,
                    (order_id,),
                )
                updated = cur.fetchone()
    except HTTPException:
        raise
    except MySQLError:
        logger.exception("Database error updating order id=%s", order_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return _row_to_order(updated)


@app.delete("/api/v1/orders/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_order(
    order_id: int,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
) -> None:
    client_ip = get_client_ip(request)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT `id`, `code`, `deleted` FROM `orders` WHERE `id` = %s LIMIT 1", (order_id,))
                existing = cur.fetchone()
                if not existing:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

                cur.execute("UPDATE `orders` SET `deleted` = 1 WHERE `id` = %s", (order_id,))
                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="DELETE",
                    action=f"Удаление заказа № {existing['code']}",
                    entity_type="order",
                    entity_id=str(order_id),
                    old_value={"deleted": bool(existing["deleted"])},
                    new_value={"deleted": True},
                )
    except HTTPException:
        raise
    except MySQLError:
        logger.exception("Database error deleting order id=%s", order_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")


@app.get("/api/v1/users", response_model=list[UserPublic])
def list_users(_auth: AuthContext = Depends(require_admin)) -> list[UserPublic]:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT `id`, `login`, `isAdmin`, `deleted` FROM `idealist-users` ORDER BY `id` ASC")
                rows = cur.fetchall()
    except MySQLError:
        logger.exception("Database error listing users")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return [
        UserPublic(
            id=int(r["id"]),
            login=str(r["login"]),
            is_admin=bool(r["isAdmin"]),
            deleted=bool(r["deleted"]),
        )
        for r in rows
    ]


@app.post("/api/v1/users", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    request: Request,
    auth: AuthContext = Depends(require_admin),
) -> UserPublic:
    client_ip = get_client_ip(request)
    pw_hash = hash_password(payload.password)

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT `id` FROM `idealist-users` WHERE `login` = %s LIMIT 1", (payload.login,))
                if cur.fetchone():
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="User with this login already exists")

                cur.execute(
                    """
                    INSERT INTO `idealist-users` (`login`, `password`, `deleted`, `isAdmin`)
                    VALUES (%s, %s, 0, %s)
                    """,
                    (payload.login, API_ONLY_PASSWORD_MARKER, 1 if payload.is_admin else 0),
                )
                new_user_id = int(cur.lastrowid)
                cur.execute(
                    "INSERT INTO `api_user_auth` (`user_id`, `password_hash`) VALUES (%s, %s)",
                    (new_user_id, pw_hash),
                )
                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="CREATE",
                    action=f"Создание пользователя {payload.login}",
                    entity_type="user",
                    entity_id=str(new_user_id),
                    new_value={"login": payload.login, "is_admin": payload.is_admin},
                )
    except HTTPException:
        raise
    except IntegrityError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="User conflict")
    except MySQLError:
        logger.exception("Database error creating user")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return UserPublic(id=new_user_id, login=payload.login, is_admin=payload.is_admin, deleted=False)


@app.patch("/api/v1/users/{user_id}", response_model=UserPublic)
def patch_user(
    user_id: int,
    payload: UserPatchRequest,
    request: Request,
    auth: AuthContext = Depends(require_admin),
) -> UserPublic:
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields provided to update")

    client_ip = get_client_ip(request)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT `id`, `login`, `isAdmin`, `deleted` FROM `idealist-users` WHERE `id` = %s LIMIT 1",
                    (user_id,),
                )
                existing = cur.fetchone()
                if not existing:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

                if user_id == auth.user.id and updates.get("deleted") is True:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete yourself")

                revoke_tokens = False
                audit_notes: list[str] = []

                if "password" in updates and updates["password"] is not None:
                    pw_hash = hash_password(updates["password"])
                    cur.execute(
                        """
                        INSERT INTO `api_user_auth` (`user_id`, `password_hash`)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE `password_hash` = VALUES(`password_hash`)
                        """,
                        (user_id, pw_hash),
                    )
                    revoke_tokens = True
                    audit_notes.append(f"Обновление пароля пользователя {existing['login']}")

                user_sets: list[str] = []
                user_params: list[Any] = []
                if "is_admin" in updates and updates["is_admin"] is not None:
                    user_sets.append("`isAdmin` = %s")
                    user_params.append(1 if updates["is_admin"] else 0)
                    audit_notes.append(f"is_admin={updates['is_admin']}")
                if "deleted" in updates and updates["deleted"] is not None:
                    user_sets.append("`deleted` = %s")
                    user_params.append(1 if updates["deleted"] else 0)
                    if updates["deleted"]:
                        revoke_tokens = True
                    audit_notes.append(f"deleted={updates['deleted']}")

                if user_sets:
                    user_params.append(user_id)
                    cur.execute(f"UPDATE `idealist-users` SET {', '.join(user_sets)} WHERE `id` = %s", user_params)

                if revoke_tokens:
                    cur.execute("UPDATE `api_tokens` SET `revoked` = 1 WHERE `user_id` = %s", (user_id,))

                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="UPDATE",
                    action="; ".join(audit_notes) or f"Обновление пользователя {existing['login']}",
                    entity_type="user",
                    entity_id=str(user_id),
                )

                cur.execute(
                    "SELECT `id`, `login`, `isAdmin`, `deleted` FROM `idealist-users` WHERE `id` = %s",
                    (user_id,),
                )
                updated = cur.fetchone()
    except HTTPException:
        raise
    except MySQLError:
        logger.exception("Database error updating user id=%s", user_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return UserPublic(
        id=int(updated["id"]),
        login=str(updated["login"]),
        is_admin=bool(updated["isAdmin"]),
        deleted=bool(updated["deleted"]),
    )


@app.delete("/api/v1/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: int,
    request: Request,
    auth: AuthContext = Depends(require_admin),
) -> None:
    if user_id == auth.user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete yourself")

    client_ip = get_client_ip(request)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT `id`, `login` FROM `idealist-users` WHERE `id` = %s LIMIT 1", (user_id,))
                existing = cur.fetchone()
                if not existing:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

                cur.execute("UPDATE `idealist-users` SET `deleted` = 1 WHERE `id` = %s", (user_id,))
                cur.execute("UPDATE `api_tokens` SET `revoked` = 1 WHERE `user_id` = %s", (user_id,))
                write_audit(
                    cur,
                    user_id=auth.user.id,
                    user_login=auth.user.login,
                    ip_address=client_ip,
                    caption_action="DELETE",
                    action=f"Удаление пользователя {existing['login']}",
                    entity_type="user",
                    entity_id=str(user_id),
                )
    except HTTPException:
        raise
    except MySQLError:
        logger.exception("Database error deleting user id=%s", user_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")


@app.get("/api/v1/audit", response_model=AuditListResponse)
def list_audit(
    user: str | None = Query(default=None, max_length=30),
    source: Literal["all", "api", "legacy"] = Query(default="all"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    _auth: AuthContext = Depends(require_admin),
) -> AuditListResponse:
    items: list[AuditEntryOut] = []
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                if source in ("all", "api"):
                    if user:
                        cur.execute(
                            """
                            SELECT DATE_FORMAT(`created_at`, '%%Y-%%m-%%d %%H:%%i:%%s') AS created_at,
                                   `user_login`, `caption_action`, `action`, `ip_address`
                            FROM `api_audit`
                            WHERE `user_login` = %s
                            ORDER BY `id` DESC
                            LIMIT %s OFFSET %s
                            """,
                            (user, limit, offset),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT DATE_FORMAT(`created_at`, '%%Y-%%m-%%d %%H:%%i:%%s') AS created_at,
                                   `user_login`, `caption_action`, `action`, `ip_address`
                            FROM `api_audit`
                            ORDER BY `id` DESC
                            LIMIT %s OFFSET %s
                            """,
                            (limit, offset),
                        )
                    for r in cur.fetchall():
                        items.append(
                            AuditEntryOut(
                                created_at=str(r["created_at"]),
                                user=str(r["user_login"]),
                                caption_action=str(r["caption_action"]),
                                action=str(r["action"]),
                                ip_address=r.get("ip_address"),
                                source="api",
                            )
                        )

                remaining = limit - len(items)
                if source == "legacy" or (source == "all" and remaining > 0):
                    legacy_limit = limit if source == "legacy" else remaining
                    legacy_offset = offset if source == "legacy" else 0
                    if user:
                        cur.execute(
                            """
                            SELECT DATE_FORMAT(`created`, '%%Y-%%m-%%d') AS created_at,
                                   `user`, `caption-action`, `action`
                            FROM `idealist-users-action`
                            WHERE `user` = %s
                            ORDER BY `id` DESC
                            LIMIT %s OFFSET %s
                            """,
                            (user, legacy_limit, legacy_offset),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT DATE_FORMAT(`created`, '%%Y-%%m-%%d') AS created_at,
                                   `user`, `caption-action`, `action`
                            FROM `idealist-users-action`
                            ORDER BY `id` DESC
                            LIMIT %s OFFSET %s
                            """,
                            (legacy_limit, legacy_offset),
                        )
                    for r in cur.fetchall():
                        items.append(
                            AuditEntryOut(
                                created_at=str(r["created_at"]),
                                user=str(r["user"]),
                                caption_action=str(r["caption-action"]),
                                action=str(r["action"]),
                                ip_address=None,
                                source="legacy",
                            )
                        )
    except MySQLError:
        logger.exception("Database error listing audit")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database error")

    return AuditListResponse(items=items)
