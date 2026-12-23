# Delivery-Check FastAPI Backend

Lightweight HTTPS API for the Delivery-Check desktop client.

## Endpoints
- `GET /health` — service & DB health check
- `POST /api/v1/auth/login` — authenticate, returns opaque Bearer token
- `POST /api/v1/auth/logout` — revoke current Bearer token
- `GET /api/v1/auth/me` — current user info
- `POST /api/v1/auth/change-password` — change own password & revoke active tokens
- `GET /api/v1/organizations` — list organizations
- `GET /api/v1/orders` — list orders (filters: `date`, `date_from`, `date_to`, `organization_id`, `delivery`, `search`, `limit`, `offset`)
- `GET /api/v1/orders/{id}` — get single order
- `POST /api/v1/orders` — create order / preorder
- `PATCH /api/v1/orders/{id}` — update order fields (audited)
- `DELETE /api/v1/orders/{id}` — soft-delete order (audited)
- `GET /api/v1/users` — list users (admin)
- `POST /api/v1/users` — create user with bcrypt hash (admin)
- `PATCH /api/v1/users/{id}` — update user password / role / deleted flag (admin)
- `DELETE /api/v1/users/{id}` — soft-delete user & revoke tokens (admin)
- `GET /api/v1/audit` — view audit log (admin)

## Setup
```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env
# Edit .env with DB credentials
./venv/bin/uvicorn main:app --host 127.0.0.1 --port 8085
```
