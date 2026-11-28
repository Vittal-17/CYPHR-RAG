"""Per-application rate limit identity and error handling."""

from app.core.context import get_runtime
from fastapi import Request, Response
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.responses import JSONResponse


def dynamic_key_func(request: Request):
    creds = get_runtime(request).security.resolve_request_credentials(request)
    if creds["status"] == "authenticated" and creds["sub"]:
        return f"user:{creds['sub']}"
    return f"ip:{get_remote_address(request)}"


def custom_rate_limit_handler(request: Request, exc: RateLimitExceeded) -> Response:
    path = request.url.path
    if "/api/login" in path:
        msg = "Too many login attempts. Please try again later."
    elif "/api/register" in path:
        msg = "Too many registrations. Please try again later."
    elif "/api/auth/google" in path:
        msg = "Too many auth attempts. Please try again later."
    elif "/upload" in path:
        msg = "Upload rate limit exceeded. Please try again later."
    elif "/chat" in path:
        msg = "Too many chat requests. Please try again later."
    else:
        msg = "Too many requests. Please try again later."

    response = JSONResponse(
        {"detail": msg}, status_code=429
    )

    current_limit = getattr(request.state, "view_rate_limit", None)
    if current_limit:
        import time
        import math
        try:
            window_stats = request.app.state.limiter.limiter.get_window_stats(current_limit[0], *current_limit[1])
            reset_time = window_stats[0]
            retry_after = max(1, math.ceil(reset_time - time.time()))
            response.headers["Retry-After"] = str(retry_after)
        except Exception:
            pass

    response = request.app.state.limiter._inject_headers(
        response, getattr(request.state, "view_rate_limit", None)
    )
    return response
