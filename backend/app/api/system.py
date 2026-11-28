"""System API routes."""

from app.core.http import set_no_store_headers
from fastapi import APIRouter, Request, Response


async def health_check():
    return {"status": "ok", "service": "CYPHR-RAG"}


async def get_csrf(request: Request, response: Response):
    set_no_store_headers(response)
    return {"message": "CSRF cookie set", "csrf_token": request.state.csrf_token}


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/health", tags=["System"])(health_check)
    router.get("/api/csrf")(limit("general")(get_csrf))
    return router
