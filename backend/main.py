"""ASGI composition and the local Uvicorn entry point."""

import logging
import os

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded

from app.api import authentication, chats, documents, knowledge_bases, providers, system
from app.core.lifecycle import Runtime, lifespan
from app.core.middleware import (
    CORSMiddleware,
    CSRFMiddleware,
    InnerErrorHandlingMiddleware,
    SecurityHeadersMiddleware,
    global_exception_handler,
    redact_chat_validation_error,
)
from app.core.rate_limits import custom_rate_limit_handler, dynamic_key_func
from app.domains.knowledge_bases import recover_stranded_kb_locks  # Offline operator entry point
from config import load_environment


def create_app(*, runtime: Runtime | None = None) -> FastAPI:
    app = FastAPI(title="CYPHR Backend", lifespan=lifespan)
    app.state.runtime = runtime
    limiter = app.state.limiter = Limiter(key_func=dynamic_key_func)

    def limit(name):
        return limiter.limit(lambda: app.state.runtime.settings.rate_limits[name])

    app.add_exception_handler(RateLimitExceeded, custom_rate_limit_handler)
    app.add_exception_handler(RequestValidationError, redact_chat_validation_error)
    app.add_exception_handler(Exception, global_exception_handler)

    for domain in (system, authentication, providers, knowledge_bases, documents, chats):
        app.include_router(domain.build_router(limit))

    # Starlette wraps user middleware in reverse registration order.
    app.add_middleware(InnerErrorHandlingMiddleware)
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(CORSMiddleware)
    return app


logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
app = create_app()


if __name__ == "__main__":
    import uvicorn

    load_environment()
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        workers=1,
        reload=os.getenv("ENVIRONMENT") != "production",
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
