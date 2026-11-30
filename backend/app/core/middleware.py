"""CORS, security headers, bound CSRF and error responses."""

import hmac
import logging
from config import BETA_API_HOST
from app.core.context import get_runtime
from app.core.security import _extract_request_origin, set_secure_cookie
from fastapi import Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware as StarletteCORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse


logger = logging.getLogger(__name__)


async def redact_chat_validation_error(request: Request, exc: RequestValidationError):
    if request.url.path == "/chat":
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid chat request. Send a message and an available provider/model selection."},
        )
    return await request_validation_exception_handler(request, exc)

async def global_exception_handler(request: Request, exc: Exception):
    return internal_error_response()


def internal_error_response():
    logger.exception("Unhandled application exception")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Please try again later."}
    )

class InnerErrorHandlingMiddleware(BaseHTTPMiddleware):
    """Catch unhandled route/dependency exceptions inside CORS and SecurityHeaders middleware."""

    async def dispatch(self, request, call_next):
        try:
            return await call_next(request)
        except Exception:
            return internal_error_response()

class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)

        security = get_runtime(request).security
        if (security.settings.is_production and security.settings.beta.enabled
                and request.method == "GET" and request.url.path == "/health"):
            return await call_next(request)
        creds = security.resolve_request_credentials(request)
        if creds["status"] == "conflict":
            logger.warning("Auth/CSRF validation failed: conflicting credentials")
            return JSONResponse(status_code=401, content={"detail": "Conflicting authentication credentials"})

        presented_binding = request.headers.get("x-session-binding")
        if presented_binding is not None:
            if creds["status"] != "authenticated":
                logger.warning("Session identity binding failed: no authenticated session")
                return JSONResponse(status_code=401, content={"detail": "Session identity mismatch"})
            expected_binding = security._session_binding_digest(creds["sub"], creds["session_id"])
            if not presented_binding or not hmac.compare_digest(presented_binding, expected_binding):
                logger.warning("Session identity binding failed: stale tab session mismatch")
                return JSONResponse(status_code=401, content={"detail": "Session identity mismatch"})

        request_origin = _extract_request_origin(request)
        subject = creds["sub"] or "anon"
        session_id = creds["session_id"] or ""

        if request.method in ["POST", "PUT", "PATCH", "DELETE"]:
            if request_origin and not security.is_origin_allowed(request_origin):
                logger.warning("CSRF validation failed: invalid origin %s", request_origin)
                return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})

            if request.url.path in ("/api/auth/oauth/exchange", "/api/auth/bearer-fallback"):
                return await call_next(request)

            csrf_cookie = request.cookies.get("csrf_token")
            csrf_header = request.headers.get("x-csrf-token")

            has_valid_bearer = creds["status"] == "authenticated" and creds["auth_mode"] == "bearer"
            has_cookies = creds["has_cookies"]

            # Enforce CSRF for cookie-bearing (including dual-auth) requests or any request without a valid Bearer token
            if has_cookies or not has_valid_bearer:
                if not request_origin or not security.is_origin_allowed(request_origin):
                    logger.warning("CSRF validation failed: missing or untrusted Origin/Referer")
                    return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})

                if not csrf_header:
                    missing = "header" if csrf_cookie else "both cookie and header"
                    logger.warning("CSRF validation failed: missing %s", missing)
                    return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})
                if csrf_cookie and not hmac.compare_digest(csrf_cookie, csrf_header):
                    logger.warning(
                        "CSRF validation failed: token length mismatch (cookie=%d, header=%d)",
                        len(csrf_cookie),
                        len(csrf_header),
                    )
                    return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})
                # Browsers without a CSRF cookie still need a signed, session-and-origin-bound header.
                if not security.verify_csrf_token(
                    csrf_cookie or csrf_header,
                    expected_subject=subject,
                    expected_session_id=session_id,
                    expected_origin=request_origin,
                ):
                    mode = "A" if csrf_cookie else "B"
                    logger.warning("CSRF validation failed: invalid, expired, or unbound Mode %s token", mode)
                    return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})

        origin_for_binding = security._resolve_get_csrf_origin(request)
        csrf_token = request.cookies.get("csrf_token")
        is_new_token = False
        if not csrf_token or not security.verify_csrf_token(
            csrf_token,
            expected_subject=subject,
            expected_session_id=session_id,
            expected_origin=origin_for_binding,
        ):
            csrf_token = security.create_csrf_token(subject=subject, session_id=session_id, origin=origin_for_binding)
            is_new_token = True

        request.state.csrf_token = csrf_token
        response = await call_next(request)

        # Avoid overwriting a CSRF token explicitly rotated by login/register/logout handlers
        has_csrf_set_cookie = any(
            h_name.lower() == b"set-cookie" and h_val.startswith(b"csrf_token=")
            for h_name, h_val in response.raw_headers
        )
        if is_new_token and not has_csrf_set_cookie:
            samesite = security.get_cookie_samesite(request)
            secure_flag = security.settings.is_production or (samesite == "none")
            set_secure_cookie(
                response,
                key="csrf_token",
                value=csrf_token,
                httponly=False,
                samesite=samesite,
                secure=secure_flag,
            )

        return response

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        if get_runtime(request).settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

class CORSMiddleware:
    """Construct Starlette CORS from validated startup settings on first HTTP use."""

    def __init__(self, app):
        self.app = app
        self._origins = ()
        self._cors = None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        runtime = scope["app"].state.runtime
        if runtime.settings.is_production and runtime.settings.beta.enabled:
            hosts = Request(scope).headers.getlist("host")
            if hosts != [BETA_API_HOST] and not (scope["method"] == "GET" and scope["path"] == "/health"):
                await JSONResponse({"detail": "Invalid beta host."}, status_code=400)(scope, receive, send)
                return
        origins = tuple(runtime.cors_origins)
        if self._cors is None or self._origins != origins:
            self._cors = StarletteCORSMiddleware(
                self.app,
                allow_origins=origins,
                allow_credentials=True,
                allow_methods=["*"],
                allow_headers=["*"],
                expose_headers=["Retry-After", "X-FreeLLM-Limit-Reason"],
            )
            self._origins = origins
        await self._cors(scope, receive, send)
