"""FastAPI dependencies shared by authenticated endpoints."""

from app.core.context import get_runtime
from fastapi import Request


async def get_current_user_with_session(request: Request) -> tuple[dict, str]:
    return await get_runtime(request).identity.get_current_user_with_session(request)


async def get_current_user(request: Request):
    user, _ = await get_current_user_with_session(request)
    return user
