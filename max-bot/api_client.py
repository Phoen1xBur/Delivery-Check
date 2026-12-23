from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

logger = logging.getLogger("max_bot.api")


class DeliveryApiError(RuntimeError):
    """Raised when delivery-api returns an unexpected error or cannot be reached."""


class DeliveryAuthError(DeliveryApiError):
    """Raised when authentication against delivery-api fails."""


@dataclass(frozen=True)
class Organization:
    id: int
    org_id: str
    org_name: str
    org_code: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Organization":
        return cls(
            id=int(data["id"]),
            org_id=str(data["org_id"]),
            org_name=str(data["org_name"]),
            org_code=str(data.get("org_code") or ""),
        )


@dataclass(frozen=True)
class Order:
    id: int
    code: int
    order_time: str
    addr_phone: str
    description: str
    organization_id: str
    deleted: bool
    delivery: bool
    create_date: str
    unique_code: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Order":
        return cls(
            id=int(data["id"]),
            code=int(data["code"]),
            order_time=str(data.get("order_time") or ""),
            addr_phone=str(data.get("addr_phone") or ""),
            description=str(data.get("description") or ""),
            organization_id=str(data.get("organization_id") or ""),
            deleted=bool(data.get("deleted", False)),
            delivery=bool(data.get("delivery", True)),
            create_date=str(data.get("create_date") or ""),
            unique_code=str(data.get("unique_code") or ""),
        )


class DeliveryApiClient:
    def __init__(
        self,
        base_url: str,
        login: str,
        password: str,
        timeout_sec: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._login = login
        self._password = password
        self._token: str | None = None
        self._auth_lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_sec),
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _ensure_token(self, force_refresh: bool = False) -> str:
        async with self._auth_lock:
            if self._token and not force_refresh:
                return self._token
            try:
                resp = await self._client.post(
                    "/api/v1/auth/login",
                    json={"login": self._login, "password": self._password},
                )
            except httpx.HTTPError as exc:
                logger.error("Network error during delivery-api login: %s", exc)
                raise DeliveryAuthError("delivery-api login network error") from exc

            if resp.status_code != 200:
                logger.error("delivery-api login failed with status %s", resp.status_code)
                raise DeliveryAuthError(f"delivery-api login failed (HTTP {resp.status_code})")

            payload = resp.json()
            token = payload.get("token")
            if not token:
                raise DeliveryAuthError("delivery-api login response missing token")
            self._token = str(token)
            logger.info("Authenticated with delivery-api as user=%s", self._login)
            return self._token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        token = await self._ensure_token(force_refresh=False)
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {token}"}
            try:
                resp = await self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                logger.error("delivery-api %s %s network error: %s", method, path, exc)
                raise DeliveryApiError(f"delivery-api network error on {method} {path}") from exc

            if resp.status_code == 401 and attempt == 0:
                logger.warning("delivery-api returned 401 on %s %s; refreshing token", method, path)
                token = await self._ensure_token(force_refresh=True)
                continue

            if resp.status_code >= 400:
                logger.error("delivery-api %s %s returned HTTP %s", method, path, resp.status_code)
                raise DeliveryApiError(f"delivery-api error HTTP {resp.status_code} on {method} {path}")

            if resp.status_code == 204:
                return None
            return resp.json()

        raise DeliveryAuthError(f"delivery-api unauthorized after re-login on {method} {path}")

    async def list_organizations(self) -> list[Organization]:
        data = await self._request("GET", "/api/v1/organizations")
        return [Organization.from_dict(item) for item in data]

    async def list_orders(self, order_date: date, organization_id: str) -> list[Order]:
        data = await self._request(
            "GET",
            "/api/v1/orders",
            params={
                "date": order_date.isoformat(),
                "organization_id": organization_id,
                "include_deleted": "false",
                "limit": 2000,
            },
        )
        items = data.get("items", []) if isinstance(data, dict) else []
        return [Order.from_dict(item) for item in items]

    async def patch_order_description(self, order_id: int, description: str) -> Order:
        data = await self._request(
            "PATCH",
            f"/api/v1/orders/{order_id}",
            json_body={"description": description},
        )
        return Order.from_dict(data)
