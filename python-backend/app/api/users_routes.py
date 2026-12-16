"""
Accounts and their permissions (app/services/auth.py). Super admin only:
the auth middleware refuses everyone else (403) before these run.

GET    /api/users              {users, permissions (every one, with labels), roles}
POST   /api/users              {email, name, password, role, permissions}
PATCH  /api/users/{id}         any of {name, role, permissions, is_active, password}
DELETE /api/users/{id}
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request

from app.services import auth

users_router = APIRouter()


def _me(request: Request) -> str:
    return (request.scope.get("state", {}).get("user") or {}).get("email", "")


@users_router.get("")
async def list_users():
    return {"users": await asyncio.to_thread(auth.list_users),
            "permissions": auth.PERMISSIONS, "roles": list(auth.ROLES)}


@users_router.post("")
async def create_user(data: dict):
    try:
        return await asyncio.to_thread(auth.create_user, str(data.get("email") or ""), str(data.get("password") or ""),
                                       str(data.get("name") or ""), str(data.get("role") or auth.USER),
                                       data.get("permissions") or [])
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))


@users_router.patch("/{user_id}")
async def update_user(user_id: int, data: dict, request: Request):
    allowed = {k: v for k, v in data.items() if k in ("name", "role", "permissions", "is_active", "password")}
    try:
        return await asyncio.to_thread(auth.update_user, user_id, allowed, _me(request))
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))


@users_router.delete("/{user_id}")
async def delete_user(user_id: int, request: Request):
    try:
        await asyncio.to_thread(auth.delete_user, user_id, _me(request))
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}
