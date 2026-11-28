from collections import OrderedDict
import asyncio
import config
from fastapi import FastAPI, UploadFile, File, Form, Body, HTTPException, Response, Depends, Cookie, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
import database
from database import (
    check_db_connection,
    ensure_indexes,
    ensure_m01_indexes,
    ensure_default_kb,
    users_collection,
    knowledge_bases_collection,
    chats_collection,
    collection,
    sessions_collection,
    oauth_exchanges_collection,
    migration_state_collection,
)
from llm_providers import close_provider_clients, get_public_provider_catalog, resolve_provider
from embeddings import EmbeddingConfigurationError, EmbeddingError, resolve_embedding
from provider_privacy import ProviderPolicyError, ProviderRequestError, ProviderSelectionError
from services import DocumentStorageError, process_and_store_document, generate_chat_response, generate_auto_title
from auth import get_password_hash, verify_password, create_access_token, decode_access_token, SECRET_KEY
import uvicorn
import uuid
import re
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import os
import httpx
import secrets
import time
import hashlib
import inspect
from fastapi.responses import RedirectResponse
from urllib.parse import urlencode, urlparse
import logging
from google.oauth2 import id_token
from google.auth.transport import requests as google_requests

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from fastapi.responses import JSONResponse
from fastapi import Request

RATE_LIMIT_LOGIN = os.getenv("RATE_LIMIT_LOGIN", "10/minute")
RATE_LIMIT_REGISTER = os.getenv("RATE_LIMIT_REGISTER", "5/hour")
RATE_LIMIT_GOOGLE = os.getenv("RATE_LIMIT_GOOGLE", "20/minute")
RATE_LIMIT_UPLOAD = os.getenv("RATE_LIMIT_UPLOAD", "10/hour")
RATE_LIMIT_CHAT = os.getenv("RATE_LIMIT_CHAT", "20/minute")
RATE_LIMIT_GENERAL = os.getenv("RATE_LIMIT_GENERAL", "100/minute")


def resolve_request_credentials(request: Request) -> dict:
    """
    Unified credential resolver for auth, CSRF, and rate limiting.
    Rejects conflicting valid credentials (different subjects in cookie vs Bearer).
    """
    cookie_token = request.cookies.get("access_token")
    auth_header = request.headers.get("authorization") or request.headers.get("Authorization") or ""
    bearer_token = None
    if auth_header:
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer_token = parts[1].strip()

    cookie_payload = decode_access_token(cookie_token) if cookie_token else None
    bearer_payload = decode_access_token(bearer_token) if bearer_token else None

    cookie_sub = (cookie_payload.get("sub") or "").strip() if cookie_payload else None
    bearer_sub = (bearer_payload.get("sub") or "").strip() if bearer_payload else None

    cookie_sid = cookie_payload.get("sid") if cookie_payload else None
    bearer_sid = bearer_payload.get("sid") if bearer_payload else None

    has_cookies = bool(cookie_token or request.cookies.get("csrf_token"))

    if (cookie_sub and bearer_sub and cookie_sub != bearer_sub) or (
        cookie_sid and bearer_sid and str(cookie_sid) != str(bearer_sid)
    ):
        return {
            "status": "conflict",
            "sub": None,
            "session_id": None,
            "payload": None,
            "auth_mode": None,
            "has_bearer": bool(bearer_token),
            "has_cookies": has_cookies,
            "has_any_token": True,
        }

    if cookie_payload and cookie_sub:
        sid = cookie_payload.get("sid")
        return {
            "status": "authenticated",
            "sub": cookie_sub,
            "session_id": str(sid) if sid else None,
            "payload": cookie_payload,
            "auth_mode": "cookie",
            "has_bearer": bool(bearer_token),
            "has_cookies": has_cookies,
            "has_any_token": True,
        }

    if bearer_payload and bearer_sub:
        sid = bearer_payload.get("sid")
        return {
            "status": "authenticated",
            "sub": bearer_sub,
            "session_id": str(sid) if sid else None,
            "payload": bearer_payload,
            "auth_mode": "bearer",
            "has_bearer": True,
            "has_cookies": has_cookies,
            "has_any_token": True,
        }

    return {
        "status": "invalid" if (cookie_token or bearer_token) else "anonymous",
        "sub": None,
        "session_id": None,
        "payload": None,
        "auth_mode": None,
        "has_bearer": bool(bearer_token),
        "has_cookies": has_cookies,
        "has_any_token": bool(cookie_token or bearer_token),
    }


def dynamic_key_func(request: Request):
    creds = resolve_request_credentials(request)
    if creds["status"] == "authenticated" and creds["sub"]:
        return f"user:{creds['sub']}"
    return f"ip:{get_remote_address(request)}"

limiter = Limiter(key_func=dynamic_key_func)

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

@asynccontextmanager
async def lifespan(app: FastAPI):
    if int(os.getenv("WEB_CONCURRENCY", "1") or "1") > 1:
        raise RuntimeError(
            "FATAL: WEB_CONCURRENCY > 1 is not supported with process-local OAuth state store. "
            "Run single-worker uvicorn."
        )
    await check_db_connection()
    await ensure_indexes()
    if IS_PRODUCTION:
        validate_production_backend_url(BACKEND_URL)
        validate_production_origin_url(FRONTEND_URL, "FRONTEND_URL")
        if GOOGLE_CLIENT_ID and not GOOGLE_CLIENT_SECRET:
            logger.error("FATAL: GOOGLE_CLIENT_SECRET is missing in production environment!")
            raise ValueError("FATAL: GOOGLE_CLIENT_SECRET must be configured when GOOGLE_CLIENT_ID is set in production.")
        if GITHUB_CLIENT_ID and not GITHUB_CLIENT_SECRET:
            logger.error("FATAL: GITHUB_CLIENT_SECRET is missing in production environment!")
            raise ValueError("FATAL: GITHUB_CLIENT_SECRET must be configured when GITHUB_CLIENT_ID is set in production.")
    else:
        if GOOGLE_CLIENT_ID and not GOOGLE_CLIENT_SECRET:
            logger.warning("WARNING: GOOGLE_CLIENT_SECRET is not set. Google OAuth code exchange will fail until added to .env.")
    yield
    from embeddings import close_embedding_provider
    await close_embedding_provider()
    await close_provider_clients()

app = FastAPI(title="CYPHR Backend", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, custom_rate_limit_handler)

@app.exception_handler(RequestValidationError)
async def redact_chat_validation_error(request: Request, exc: RequestValidationError):
    if request.url.path == "/chat":
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid chat request. Send a message and an available provider/model selection."},
        )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled application exception")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Please try again later."}
    )

@app.get("/health", tags=["System"])
async def health_check():
    return {"status": "ok", "service": "CYPHR-RAG"}

# Read environment variables
IS_PRODUCTION = os.getenv("ENVIRONMENT") == "production"
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET")
BACKEND_URL = os.getenv("BACKEND_URL")
if BACKEND_URL:
    BACKEND_URL = BACKEND_URL.rstrip('/')


def validate_production_origin_url(url: str | None, name: str = "URL") -> str:
    """Validate that a configured production origin URL is a clean https:// origin."""
    if not url or not isinstance(url, str) or not url.strip():
        raise ValueError(f"FATAL: {name} environment variable must be set in production")
    clean = url.strip().rstrip("/")
    parsed = urlparse(clean)
    if not parsed.netloc or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError(f"FATAL: {name} must be a clean origin URL without path, credentials, query, or fragment")
    if parsed.scheme != "https":
        raise ValueError(f"FATAL: {name} must use https:// in production")
    return clean


def validate_production_backend_url(url: str | None) -> str:
    """Validate that BACKEND_URL is configured and safe for production OAuth callbacks."""
    return validate_production_origin_url(url, "BACKEND_URL")


if IS_PRODUCTION:
    COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "none").lower()
else:
    COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "lax").lower()

if COOKIE_SAMESITE not in ["lax", "strict", "none"]:
    raise ValueError("COOKIE_SAMESITE must be 'lax', 'strict', or 'none'")
if COOKIE_SAMESITE == "none" and not IS_PRODUCTION:
    COOKIE_SAMESITE = "lax"

FRONTEND_URL = os.getenv("FRONTEND_URL")
if not FRONTEND_URL:
    if IS_PRODUCTION:
        raise ValueError("FATAL: FRONTEND_URL environment variable must be set in production")
    FRONTEND_URL = "http://localhost:5173"
FRONTEND_URL = FRONTEND_URL.rstrip('/')
ALLOWED_ORIGIN = FRONTEND_URL

_SLUG_RE = re.compile(r"^[a-zA-Z0-9-]+$")
VERCEL_PROJECT_NAME = os.getenv("VERCEL_PROJECT_NAME", "cyphr-rag").strip()

def _extract_hostname(origin_or_referer: str) -> str:
    if not origin_or_referer:
        return ""
    try:
        parsed = urlparse(origin_or_referer)
        return (parsed.hostname or "").lower()
    except Exception:
        return ""

def get_cookie_samesite(request: Request | None = None) -> str:
    """
    Dynamically determine cookie SameSite policy:
    - If request comes from cyphr.cfd (apex or subdomains): returns 'lax' (same-site, immune to 3rd-party cookie blocking).
    - If request comes from localhost / local dev / not production: returns 'lax' (or explicit override).
    - If request comes from configured *.vercel.app (or external production origin): returns 'none'.
    - If COOKIE_SAMESITE is explicitly configured to 'strict' or modified by tests, preserve it.
    """
    if COOKIE_SAMESITE == "strict":
        return "strict"
    if request:
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        host = _extract_hostname(origin)
        if host == "cyphr.cfd" or host.endswith(".cyphr.cfd"):
            return "lax"
        if host in ("localhost", "127.0.0.1") or not IS_PRODUCTION:
            return COOKIE_SAMESITE
        return "none"
    return COOKIE_SAMESITE

def get_allowed_origins() -> list[str]:
    origins = {
        ALLOWED_ORIGIN,
        "https://cyphr.cfd",
        "https://www.cyphr.cfd",
    }
    if VERCEL_PROJECT_NAME and _SLUG_RE.match(VERCEL_PROJECT_NAME):
        origins.add(f"https://{VERCEL_PROJECT_NAME}.vercel.app")
    if not IS_PRODUCTION:
        origins.update({
            "http://localhost:5173",
            "http://localhost:3000",
            "http://localhost:8000",
            "http://localhost",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:8000",
            "http://127.0.0.1",
            "http://cyphr.cfd",
            "http://www.cyphr.cfd",
        })
    addl = os.getenv("ADDITIONAL_ALLOWED_ORIGINS")
    if addl:
        for o in addl.split(","):
            clean_o = o.strip().rstrip("/")
            if clean_o:
                if IS_PRODUCTION:
                    try:
                        clean_o = validate_production_origin_url(clean_o, "ADDITIONAL_ALLOWED_ORIGINS")
                    except ValueError:
                        logger.warning("Ignoring invalid or insecure origin in production: %s", clean_o)
                        continue
                origins.add(clean_o)
    return [o.rstrip("/") for o in origins if o]

def is_origin_allowed(origin: str | None) -> bool:
    if not origin or not isinstance(origin, str):
        return False
    clean_origin = origin.strip().rstrip("/")
    if not clean_origin:
        return False
    if clean_origin in get_allowed_origins():
        return True
    return False

def get_canonical_backend_url(request: Request) -> str:
    """
    Returns the deterministic base URL for backend OAuth callback endpoints.
    In production, BACKEND_URL is required and X-Forwarded-Host is never trusted.
    """
    if IS_PRODUCTION:
        try:
            return validate_production_backend_url(BACKEND_URL)
        except ValueError as exc:
            logger.error("Canonical backend URL error: %s", exc)
            raise HTTPException(status_code=500, detail="Server misconfigured") from exc
    if BACKEND_URL:
        return BACKEND_URL
    return f"{request.url.scheme}://{request.url.netloc}".rstrip('/')


def _extract_safe_origin(raw_url: str | None, *, require_origin_only: bool = False) -> str | None:
    if not raw_url or not isinstance(raw_url, str):
        return None
    clean = raw_url.strip()
    if not clean:
        return None
    try:
        parsed = urlparse(clean)
    except Exception:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    if require_origin_only and (parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        return None
    candidate = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return candidate if is_origin_allowed(candidate) else None


def resolve_frontend_return_url(request: Request, return_to: str | None = None) -> str:
    """
    Safely resolves the frontend return URL for OAuth redirects.
    Strictly validates against allowed origins to prevent Open Redirect vulnerabilities.
    Falls back safely to FRONTEND_URL.
    """
    if return_to:
        safe = _extract_safe_origin(return_to, require_origin_only=True)
        if safe:
            return safe
        logger.warning("Untrusted return_to origin rejected: %s. Falling back to FRONTEND_URL.", return_to)

    origin_hdr = request.headers.get("origin") or request.headers.get("referer") or ""
    if origin_hdr:
        safe = _extract_safe_origin(origin_hdr, require_origin_only=False)
        if safe:
            return safe

    return FRONTEND_URL

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
import secrets
import hmac
import hashlib
import time
def set_secure_cookie(
    response: Response,
    *,
    key: str,
    value: str = "",
    httponly: bool = False,
    samesite: str = "lax",
    secure: bool = True,
    max_age: int | None = None,
    expires: int | None = None,
    path: str = "/",
    domain: str | None = None,
) -> None:
    """
    Sets a cookie with full cross-version compatibility across Python 3.10 - 3.14+.
    When samesite == 'none', ensures 'Secure' is True and appends the CHIPS 'Partitioned'
    attribute directly to the raw Set-Cookie header. This avoids Starlette's strict
    Python 3.14 version gate (ValueError: Partitioned cookies are only supported in Python 3.14 and above)
    while ensuring modern privacy browsers (Helium, Chrome, Safari) properly partition cross-site cookies.
    """
    cookie_kwargs = {
        "key": key,
        "value": value,
        "httponly": httponly,
        "samesite": samesite,
        "secure": secure,
        "path": path,
    }
    if max_age is not None:
        cookie_kwargs["max_age"] = max_age
    if expires is not None:
        cookie_kwargs["expires"] = expires
    if domain is not None:
        cookie_kwargs["domain"] = domain

    response.set_cookie(**cookie_kwargs)
    if samesite.lower() == "none" and secure:
        key_prefix = (key + "=").encode("latin-1")
        for i, (h_name, h_val) in enumerate(response.raw_headers):
            if h_name.lower() == b"set-cookie" and h_val.startswith(key_prefix) and b"partitioned" not in h_val.lower():
                response.raw_headers[i] = (h_name, h_val + b"; Partitioned")

def delete_secure_cookie(
    response: Response,
    *,
    key: str,
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    httponly: bool = False,
    samesite: str = "lax",
) -> None:
    """Deletes a cookie with matching path, domain, secure, and SameSite attributes."""
    set_secure_cookie(
        response,
        key=key,
        value="",
        max_age=0,
        expires=0,
        path=path,
        domain=domain,
        secure=secure,
        httponly=httponly,
        samesite=samesite,
    )

CSRF_TOKEN_MAX_AGE_SECONDS = int(os.getenv("CSRF_TOKEN_MAX_AGE_SECONDS", "3600"))


def _csrf_binding(subject: str, session_id: str, origin: str) -> str:
    return hashlib.sha256(f"{subject}:{session_id}:{origin}".encode("utf-8")).hexdigest()[:16]


def _extract_request_origin(request: Request) -> str | None:
    origin_hdr = request.headers.get("origin")
    if origin_hdr:
        clean = origin_hdr.strip().rstrip("/")
        if clean:
            return clean
    referer_hdr = request.headers.get("referer")
    if referer_hdr:
        try:
            parsed = urlparse(referer_hdr.strip())
            if parsed.scheme in ("http", "https") and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        except Exception:
            return None
    return None


def _resolve_get_csrf_origin(request: Request) -> str:
    """Resolve origin for GET /api/csrf even when same-origin browsers omit Origin/Referer."""
    req_origin = _extract_request_origin(request)
    if req_origin and is_origin_allowed(req_origin):
        return req_origin
    host_hdr = (request.headers.get("host") or "").strip()
    if host_hdr:
        scheme = "https" if IS_PRODUCTION else request.url.scheme
        candidate = f"{scheme}://{host_hdr}".rstrip("/")
        if is_origin_allowed(candidate):
            return candidate
    return ALLOWED_ORIGIN


def create_csrf_token(subject: str = "anon", session_id: str = "", origin: str = "") -> str:
    """
    Generates a cryptographically signed, timestamped, session+origin-bound CSRF token:
    format: <entropy>.<timestamp>.<binding>.<signature>
    Signed with SECRET_KEY using HMAC-SHA256.
    """
    entropy = secrets.token_hex(16)
    timestamp = int(time.time())
    binding = _csrf_binding(subject, session_id, origin)
    payload = f"{entropy}.{timestamp}.{binding}"
    signature = hmac.new(SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def verify_csrf_token(
    token: str,
    *,
    expected_subject: str | None = None,
    expected_session_id: str | None = None,
    expected_origin: str | None = None,
    max_age_seconds: int = CSRF_TOKEN_MAX_AGE_SECONDS,
) -> bool:
    """
    Validates the cryptographic HMAC signature, freshness, and unique session+origin binding of a CSRF token.
    """
    if not token or not isinstance(token, str):
        return False
    parts = token.split(".")
    if len(parts) != 4:
        return False
    entropy, ts_str, binding, signature = parts
    if not entropy or not binding or not signature:
        return False
    try:
        timestamp = int(ts_str)
    except ValueError:
        return False
    now = int(time.time())
    if (now - timestamp) > max_age_seconds or timestamp > (now + 300):
        return False
    payload = f"{entropy}.{timestamp}.{binding}"
    expected_sig = hmac.new(SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected_sig):
        return False
    if expected_subject is not None and expected_origin is not None:
        expected_binding = _csrf_binding(expected_subject, expected_session_id or "", expected_origin)
        if not hmac.compare_digest(binding, expected_binding):
            return False
    return True


def _issue_csrf_cookie(response: Response, request: Request, *, subject: str, session_id: str, origin: str) -> str:
    token = create_csrf_token(subject=subject, session_id=session_id, origin=origin)
    samesite = get_cookie_samesite(request)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    set_secure_cookie(
        response,
        key="csrf_token",
        value=token,
        httponly=False,
        samesite=samesite,
        secure=secure_flag,
    )
    return token


class InnerErrorHandlingMiddleware(BaseHTTPMiddleware):
    """Catch unhandled route/dependency exceptions inside CORS and SecurityHeaders middleware."""

    async def dispatch(self, request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Unhandled application exception")
            return JSONResponse(
                status_code=500,
                content={"detail": "Internal server error. Please try again later."},
            )


class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)

        creds = resolve_request_credentials(request)
        if creds["status"] == "conflict":
            logger.warning("Auth/CSRF validation failed: conflicting credentials")
            return JSONResponse(status_code=401, content={"detail": "Conflicting authentication credentials"})

        presented_binding = request.headers.get("x-session-binding")
        if presented_binding is not None:
            if creds["status"] != "authenticated":
                logger.warning("Session identity binding failed: no authenticated session")
                return JSONResponse(status_code=401, content={"detail": "Session identity mismatch"})
            expected_binding = _session_binding_digest(creds["sub"], creds["session_id"])
            if not presented_binding or not hmac.compare_digest(presented_binding, expected_binding):
                logger.warning("Session identity binding failed: stale tab session mismatch")
                return JSONResponse(status_code=401, content={"detail": "Session identity mismatch"})

        request_origin = _extract_request_origin(request)
        subject = creds["sub"] or "anon"
        session_id = creds["session_id"] or ""

        if request.method in ["POST", "PUT", "PATCH", "DELETE"]:
            if request_origin and not is_origin_allowed(request_origin):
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
                if not request_origin or not is_origin_allowed(request_origin):
                    logger.warning("CSRF validation failed: missing or untrusted Origin/Referer")
                    return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})

                # Mode A: Browser sent a CSRF cookie (Double-Submit + HMAC + unique session+origin binding)
                if csrf_cookie:
                    if not csrf_header:
                        logger.warning("CSRF validation failed: missing header")
                        return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})
                    if not hmac.compare_digest(csrf_cookie, csrf_header):
                        logger.warning(
                            "CSRF validation failed: token length mismatch (cookie=%d, header=%d)",
                            len(csrf_cookie),
                            len(csrf_header),
                        )
                        return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})
                    if not verify_csrf_token(
                        csrf_cookie,
                        expected_subject=subject,
                        expected_session_id=session_id,
                        expected_origin=request_origin,
                    ):
                        logger.warning("CSRF validation failed: invalid, expired, or unbound Mode A token")
                        return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})
                # Mode B: Browser blocked 3rd-party cookies (require authentic, expiring, session+origin-bound token)
                else:
                    if not csrf_header:
                        logger.warning("CSRF validation failed: missing both cookie and header")
                        return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})
                    if not verify_csrf_token(
                        csrf_header,
                        expected_subject=subject,
                        expected_session_id=session_id,
                        expected_origin=request_origin,
                    ):
                        logger.warning("CSRF validation failed: invalid, expired, or unbound Mode B token")
                        return JSONResponse(status_code=403, content={"detail": "CSRF validation failed."})

        origin_for_binding = _resolve_get_csrf_origin(request)
        csrf_token = request.cookies.get("csrf_token")
        is_new_token = False
        if not csrf_token or not verify_csrf_token(
            csrf_token,
            expected_subject=subject,
            expected_session_id=session_id,
            expected_origin=origin_for_binding,
        ):
            csrf_token = create_csrf_token(subject=subject, session_id=session_id, origin=origin_for_binding)
            is_new_token = True

        request.state.csrf_token = csrf_token
        response = await call_next(request)

        # Avoid overwriting a CSRF token explicitly rotated by login/register/logout handlers
        has_csrf_set_cookie = any(
            h_name.lower() == b"set-cookie" and h_val.startswith(b"csrf_token=")
            for h_name, h_val in response.raw_headers
        )
        if is_new_token and not has_csrf_set_cookie:
            samesite = get_cookie_samesite(request)
            secure_flag = IS_PRODUCTION or (samesite == "none")
            set_secure_cookie(
                response,
                key="csrf_token",
                value=csrf_token,
                httponly=False,
                samesite=samesite,
                secure=secure_flag,
            )

        return response


app.add_middleware(InnerErrorHandlingMiddleware)
app.add_middleware(CSRFMiddleware)

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        if IS_PRODUCTION:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

app.add_middleware(SecurityHeadersMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Retry-After"],
)

class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fullname: str = Field(..., min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=1024)
    include_bearer_fallback: bool = False

    @field_validator("fullname")
    @classmethod
    def _validate_fullname(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Full name must not be empty")
        return stripped

class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=1024)
    include_bearer_fallback: bool = False

class GoogleAuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential: str = Field(..., min_length=1, max_length=8192)

class CreateKBRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Knowledge base name must not be empty")
        return stripped

class UpdateKBRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Knowledge base name must not be empty")
        return stripped

class NewChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kb_id: str | None = Field(default=None, max_length=128)

class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=16000)
    chat_id: str | None = Field(default=None, max_length=128)
    kb_id: str | None = Field(default=None, max_length=128)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)

    @field_validator("message")
    @classmethod
    def _validate_message(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Message must not be empty")
        return v


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


@app.get("/api/csrf")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_csrf(request: Request, response: Response):
    _set_no_store_headers(response)
    return {"message": "CSRF cookie set", "csrf_token": request.state.csrf_token}


def is_maintenance_mode() -> bool:
    return os.getenv("MAINTENANCE_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def _require_indexes_ready() -> None:
    if is_maintenance_mode():
        raise HTTPException(
            status_code=503,
            detail="Service unavailable during maintenance mode.",
        )
    if database.M01_INDEX_STATUS != "ready" or database.M03_INDEX_STATUS != "ready":
        raise HTTPException(
            status_code=503,
            detail="Authentication unavailable: mandatory identity and schema index verification not ready.",
        )


_require_m01_indexes_ready = _require_indexes_ready


_KB_INTERNAL_FIELDS = frozenset(
    {
        "_id",
        "name_canonical",
        "delete_in_flight",
        "delete_token",
        "delete_lease_expires_at",
        "delete_started_at",
        "delete_error",
        "active_write_leases",
    }
)
KB_WRITE_LEASE_SECONDS = 60
KB_DELETE_LEASE_SECONDS = 30
KB_DELETE_DRAIN_TIMEOUT_SECONDS = 5.0


def _active_lease_count(kb_doc: dict | None) -> int:
    if not isinstance(kb_doc, dict):
        return 0
    leases = kb_doc.get("active_write_leases")
    if not isinstance(leases, dict):
        return 0
    return len(leases)


async def resolve_user_kb(user_id: str, requested_kb_id: str | None = None, *, allow_deleting: bool = False) -> dict:
    """Resolve and strictly verify ownership of a user's requested KB (or Default KB when omitted)."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=401, detail="Not authenticated")
    clean_uid = user_id.strip()
    if requested_kb_id is None:
        return await ensure_default_kb(clean_uid, kbs_col=knowledge_bases_collection)
    if not isinstance(requested_kb_id, str) or not requested_kb_id.strip():
        raise HTTPException(status_code=422, detail="Knowledge base identifier must not be empty.")
    clean_kb_id = requested_kb_id.strip()
    kb = await knowledge_bases_collection.find_one({"kb_id": clean_kb_id, "user_id": clean_uid})
    if not kb:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    if not allow_deleting and kb.get("status") == "deleting":
        raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
    return kb


async def _acquire_kb_write_lease(user_id: str, kb_id: str) -> str:
    """
    Atomically acquire a write lease on an active KB so concurrent deletion
    drains or blocks writes and never leaves orphaned documents or chats.
    """
    lease_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=KB_WRITE_LEASE_SECONDS)
    claimed = await knowledge_bases_collection.find_one_and_update(
        {"kb_id": kb_id, "user_id": user_id, "status": {"$ne": "deleting"}},
        {"$set": {f"active_write_leases.{lease_id}": expires_at}},
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        existing = await knowledge_bases_collection.find_one({"kb_id": kb_id, "user_id": user_id})
        if existing and existing.get("status") == "deleting":
            raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    return lease_id


async def _release_kb_write_lease(user_id: str, kb_id: str, lease_id: str | None) -> None:
    if not lease_id:
        return
    try:
        await knowledge_bases_collection.update_one(
            {"kb_id": kb_id, "user_id": user_id},
            {"$unset": {f"active_write_leases.{lease_id}": ""}},
        )
    except Exception:
        logger.warning("Failed to clear KB write lease cleanly.")


async def _assert_kb_active_for_write(user_id: str, kb_id: str) -> None:
    kb = await knowledge_bases_collection.find_one({"kb_id": kb_id, "user_id": user_id})
    if not kb:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    if kb.get("status") == "deleting":
        raise HTTPException(status_code=409, detail="Knowledge base is being deleted")


async def recover_stranded_kb_locks(
    *,
    user_id: str,
    kb_id: str,
    expected_delete_token: str | None = None,
    expected_lease_ids: list[str] | None = None,
    writers_stopped_confirmed: bool = False,
    db_writes_drained_confirmed: bool = False,
    kbs_col=None,
) -> dict:
    """
    Explicit offline recovery for stranded KB writer/deletion locks after a hard crash
    or cancelled/uncertain DB write. Never clears locks based on elapsed time; requires
    confirmed stopped writers, drained DB operations, and expected-owner CAS.
    Preserves 'deleting' tombstones.
    """
    if not writers_stopped_confirmed or not db_writes_drained_confirmed:
        raise ValueError(
            "Offline KB lock recovery requires writers_stopped_confirmed=True and db_writes_drained_confirmed=True."
        )
    if not expected_delete_token and not expected_lease_ids:
        raise ValueError("Expected-owner CAS target (expected_delete_token or expected_lease_ids) is required.")

    target = kbs_col if kbs_col is not None else knowledge_bases_collection
    cas_filter: dict = {"kb_id": kb_id, "user_id": user_id}
    update_ops: dict = {"$set": {"updated_at": datetime.now(timezone.utc)}}
    if expected_delete_token:
        cas_filter["delete_in_flight"] = True
        cas_filter["delete_token"] = expected_delete_token
        update_ops["$set"]["delete_in_flight"] = False
    if expected_lease_ids:
        unset_map = {}
        for lid in expected_lease_ids:
            cas_filter[f"active_write_leases.{lid}"] = {"$exists": True}
            unset_map[f"active_write_leases.{lid}"] = ""
        update_ops["$unset"] = unset_map

    res = await target.update_one(cas_filter, update_ops)
    if getattr(res, "matched_count", 0) != 1:
        return {"status": "conflict_or_not_found", "kb_id": kb_id, "recovered": False}
    return {"status": "ok", "kb_id": kb_id, "recovered": True}


async def _create_persisted_session(user_id: str, sid: str, expires_delta: timedelta | None = None) -> None:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id is required for session creation")
    from auth import ACCESS_TOKEN_EXPIRE_MINUTES
    now = datetime.now(timezone.utc)
    delta = expires_delta if expires_delta is not None else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    await sessions_collection.insert_one(
        {
            "sid": sid,
            "user_id": user_id.strip(),
            "created_at": now,
            "expires_at": now + delta,
            "revoked_at": None,
        }
    )


async def _is_session_active(sid: str | None, user_id: str) -> bool:
    if not sid or not isinstance(user_id, str) or not user_id.strip():
        return False
    session_doc = await sessions_collection.find_one(
        {"sid": sid, "user_id": user_id.strip(), "revoked_at": None}
    )
    if not session_doc:
        return False
    expires_at = session_doc.get("expires_at")
    if not isinstance(expires_at, datetime):
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > datetime.now(timezone.utc)


async def _revoke_session(sid: str | None) -> None:
    if not sid:
        return
    await sessions_collection.update_one(
        {"sid": sid, "revoked_at": None},
        {"$set": {"revoked_at": datetime.now(timezone.utc)}},
    )


async def get_current_user_with_session(request: Request) -> tuple[dict, str]:
    _require_indexes_ready()
    creds = resolve_request_credentials(request)
    if creds["status"] == "conflict":
        raise HTTPException(status_code=401, detail="Conflicting authentication credentials")
    if creds["status"] != "authenticated" or not creds["sub"]:
        if not creds["has_any_token"]:
            raise HTTPException(status_code=401, detail="Not authenticated")
        raise HTTPException(status_code=401, detail="Invalid token")

    user_id = creds["sub"]
    session_id = str(creds.get("session_id") or "")
    if not await _is_session_active(session_id, user_id):
        raise HTTPException(status_code=401, detail="Session expired or revoked")

    user = await users_collection.find_one({"user_id": user_id})
    if not user or not isinstance(user.get("user_id"), str) or user["user_id"] != user_id:
        raise HTTPException(status_code=401, detail="User not found")
    if _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before access.")
    return {"user_id": user["user_id"], "email": user["email"], "fullname": user["fullname"]}, session_id


async def get_current_user(request: Request):
    user, _ = await get_current_user_with_session(request)
    return user

OAUTH_STATE_MAX_ENTRIES = int(os.getenv("OAUTH_STATE_MAX_ENTRIES", "10000"))
# Single-worker in-memory OAuth transaction store (single-process uvicorn deployment)
_oauth_state_store: OrderedDict[str, dict] = OrderedDict()


def create_oauth_state(
    provider: str,
    *,
    return_origin: str = "",
    redirect_uri: str = "",
    tx_challenge: str = "",
    ttl_seconds: int = 300,
) -> tuple[str, str]:
    """Create a bounded, single-use OAuth state bound to browser tx, provider, return origin, and callback URI."""
    now = time.time()
    expired = [k for k, v in _oauth_state_store.items() if v["expires_at"] < now]
    for k in expired:
        _oauth_state_store.pop(k, None)
    while len(_oauth_state_store) >= OAUTH_STATE_MAX_ENTRIES:
        _oauth_state_store.popitem(last=False)

    state = secrets.token_urlsafe(24)
    tx_nonce = secrets.token_urlsafe(24)
    _oauth_state_store[state] = {
        "provider": provider,
        "tx_hash": hashlib.sha256(tx_nonce.encode("utf-8")).hexdigest(),
        "tx_challenge": tx_challenge.strip() if tx_challenge else "",
        "return_origin": return_origin,
        "redirect_uri": redirect_uri,
        "expires_at": now + ttl_seconds,
    }
    return state, tx_nonce


def consume_oauth_state(
    provider: str,
    state: str | None,
    *,
    tx_nonce: str | None = None,
    return_origin: str = "",
    redirect_uri: str = "",
    out_entry: dict | None = None,
) -> bool:
    """Atomically consume and verify an OAuth state transaction against all bound parameters."""
    if not state or not isinstance(state, str):
        return False
    if not tx_nonce or not isinstance(tx_nonce, str):
        return False
    entry = _oauth_state_store.pop(state, None)
    if not entry:
        return False
    if time.time() > entry["expires_at"]:
        return False
    if entry["provider"] != provider:
        return False
    expected_tx_hash = hashlib.sha256(tx_nonce.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(entry["tx_hash"], expected_tx_hash):
        return False
    if entry["return_origin"] != return_origin:
        return False
    if entry["redirect_uri"] != redirect_uri:
        return False
    if out_entry is not None:
        out_entry.update(entry)
    return True


def _is_ambiguous_mixed_auth(user: dict) -> bool:
    """Return True if a legacy account has both password and OAuth auth without verified ownership."""
    has_password = bool(user.get("hashed_password"))
    has_oauth = user.get("auth_provider") in ("google", "github") or bool(user.get("oauth_providers"))
    return has_password and has_oauth and user.get("ownership_verified") is not True


async def _find_or_create_oauth_user(*, provider: str, provider_id: str, email: str, name: str) -> tuple[dict | None, str | None]:
    """
    Resolve an OAuth user strictly by stable provider identity.
    Never performs email-only linking, provider-subject reassignment, or ambiguous mixed-auth login.
    """
    canonical_email = email.strip().lower()
    user = await users_collection.find_one({f"oauth_providers.{provider}": provider_id})
    if user:
        if user.get("auth_provider") == provider and user.get("provider_id") and user.get("provider_id") != provider_id:
            logger.warning("%s OAUTH BLOCKED: conflicting provider_id for %s", provider.upper(), canonical_email)
            return None, "Provider identity conflict for this account."
        if _is_ambiguous_mixed_auth(user):
            logger.warning("%s OAUTH BLOCKED: ambiguous mixed-auth account for %s", provider.upper(), canonical_email)
            return None, "Account requires ownership verification before sign-in."
        if user.get("email_verified") is not True:
            logger.warning("%s OAUTH BLOCKED: unverified account for %s", provider.upper(), canonical_email)
            return None, "Account verification required before sign-in."
        if not isinstance(user.get("user_id"), str) or not user["user_id"].strip():
            logger.warning("%s OAUTH BLOCKED: missing immutable user_id", provider.upper())
            return None, "Account migration required before sign-in."
        await ensure_default_kb(user["user_id"], kbs_col=knowledge_bases_collection)
        return user, None

    user = await users_collection.find_one({"auth_provider": provider, "provider_id": provider_id})
    if user:
        existing_mapped = (user.get("oauth_providers") or {}).get(provider)
        if existing_mapped and existing_mapped != provider_id:
            logger.warning("%s OAUTH BLOCKED: conflicting oauth_providers mapping for %s", provider.upper(), canonical_email)
            return None, "Provider identity conflict for this account."
        if _is_ambiguous_mixed_auth(user):
            logger.warning("%s OAUTH BLOCKED: ambiguous mixed-auth account for %s", provider.upper(), canonical_email)
            return None, "Account requires ownership verification before sign-in."
        if user.get("email_verified") is not True:
            logger.warning("%s OAUTH BLOCKED: unverified account for %s", provider.upper(), canonical_email)
            return None, "Account verification required before sign-in."
        if not isinstance(user.get("user_id"), str) or not user["user_id"].strip():
            logger.warning("%s OAUTH BLOCKED: missing immutable user_id", provider.upper())
            return None, "Account migration required before sign-in."
        if not existing_mapped:
            await users_collection.update_one(
                {"_id": user["_id"]},
                {"$set": {f"oauth_providers.{provider}": provider_id}},
            )
        await ensure_default_kb(user["user_id"], kbs_col=knowledge_bases_collection)
        return user, None

    existing = await users_collection.find_one({"email": canonical_email})
    if existing:
        if _is_ambiguous_mixed_auth(existing):
            logger.warning("%s OAUTH BLOCKED: ambiguous mixed-auth account for %s", provider.upper(), canonical_email)
            return None, "Account requires ownership verification before sign-in."
        if existing.get("hashed_password"):
            logger.warning("%s OAUTH BLOCKED: existing password account for %s", provider.upper(), canonical_email)
            return None, "An account with this email already exists. Please sign in with your password."
        existing_provider = existing.get("auth_provider")
        existing_pid = existing.get("provider_id")
        if existing_provider == provider and existing_pid and existing_pid != provider_id:
            logger.warning("%s OAUTH BLOCKED: provider_id mismatch for %s", provider.upper(), canonical_email)
            return None, "Provider identity mismatch for this account."
        logger.warning("%s OAUTH BLOCKED: implicit email-only linking prohibited for %s", provider.upper(), canonical_email)
        return None, "Account linking is disabled. Please sign in with your existing method."

    user_doc = {
        "user_id": str(uuid.uuid4()),
        "email": canonical_email,
        "fullname": name,
        "hashed_password": None,
        "auth_provider": provider,
        "provider_id": provider_id,
        "oauth_providers": {provider: provider_id},
        "email_verified": True,
        "created_at": datetime.now(timezone.utc),
    }
    try:
        await users_collection.insert_one(user_doc)
        await ensure_default_kb(user_doc["user_id"], kbs_col=knowledge_bases_collection)
        return user_doc, None
    except DuplicateKeyError:
        existing = await users_collection.find_one({f"oauth_providers.{provider}": provider_id})
        if (
            existing
            and not _is_ambiguous_mixed_auth(existing)
            and existing.get("email_verified") is True
            and isinstance(existing.get("user_id"), str)
            and existing["user_id"].strip()
        ):
            await ensure_default_kb(existing["user_id"], kbs_col=knowledge_bases_collection)
            return existing, None
        return None, "An account with this email already exists. Please sign in with your existing method."


@app.post("/api/register")
@limiter.limit(RATE_LIMIT_REGISTER)
async def register(request: Request, body_req: RegisterRequest, response: Response):
    _require_indexes_ready()
    request_obj = request
    request = body_req
    canonical_email = str(request.email).strip().lower()
    existing_user = await users_collection.find_one({"email": canonical_email})
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    user_id = str(uuid.uuid4())
    hashed_password = get_password_hash(request.password)
    user_doc = {
        "user_id": user_id,
        "fullname": request.fullname,
        "email": canonical_email,
        "hashed_password": hashed_password,
        "auth_provider": "password",
        "email_verified": False,
        "created_at": datetime.now(timezone.utc),
    }

    try:
        await users_collection.insert_one(user_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=400, detail="Email already registered")

    default_kb = await ensure_default_kb(user_id, kbs_col=knowledge_bases_collection)

    access_token = create_access_token(data={"sub": user_id})
    payload = decode_access_token(access_token) or {}
    session_id = str(payload["sid"])
    await _create_persisted_session(user_id, session_id)
    bearer_fallback = create_access_token(
        data={"sub": user_id, "sid": session_id},
        expires_delta=timedelta(minutes=15),
    )
    from auth import ACCESS_TOKEN_EXPIRE_MINUTES
    samesite = get_cookie_samesite(request_obj)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    set_secure_cookie(
        response,
        key="access_token",
        value=access_token,
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    req_origin = _extract_request_origin(request_obj) or ALLOWED_ORIGIN
    new_csrf = _issue_csrf_cookie(response, request_obj, subject=user_id, session_id=session_id, origin=req_origin)
    _set_no_store_headers(response)
    user_payload = {"user_id": user_id, "email": canonical_email, "fullname": request.fullname}
    if request.include_bearer_fallback:
        return {
            "message": "User registered successfully",
            "user": user_payload,
            "default_kb_id": default_kb["kb_id"],
            "access": bearer_fallback,
            "access_token": bearer_fallback,
            "csrf_token": new_csrf,
        }
    bootstrap_proof = await _create_bearer_bootstrap_proof(user_id, session_id, req_origin)
    return {
        "message": "User registered successfully",
        "user": user_payload,
        "default_kb_id": default_kb["kb_id"],
        "bootstrap_proof": bootstrap_proof,
        "session_binding": _session_binding_digest(user_id, session_id),
        "csrf_token": new_csrf,
    }

@app.post("/api/login")
@limiter.limit(RATE_LIMIT_LOGIN)
async def login(request: Request, body_req: LoginRequest, response: Response):
    _require_indexes_ready()
    request_obj = request
    request = body_req
    canonical_email = str(request.email).strip().lower()
    user = await users_collection.find_one({"email": canonical_email})
    if user and _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before password sign-in.")
    if user and user.get("hashed_password"):
        try:
            is_valid = verify_password(request.password, user["hashed_password"])
        except (ValueError, TypeError):
            logger.warning("Corrupted password hash encountered for login")
            is_valid = False
    else:
        dummy_hash = "$2b$12$Ad.JhLIiX8Dtu/AtpaiCWuGzdVRHNgX/Rs8tH5m7nTXfA8VZ74LJC"
        verify_password(request.password, dummy_hash)
        is_valid = False
    if not is_valid:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    user_id = user.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=403, detail="Account migration required before sign-in.")
    user_id = user_id.strip()
    default_kb = await ensure_default_kb(user_id, kbs_col=knowledge_bases_collection)

    access_token = create_access_token(data={"sub": user_id})
    payload = decode_access_token(access_token) or {}
    session_id = str(payload["sid"])
    await _create_persisted_session(user_id, session_id)
    bearer_fallback = create_access_token(
        data={"sub": user_id, "sid": session_id},
        expires_delta=timedelta(minutes=15),
    )
    from auth import ACCESS_TOKEN_EXPIRE_MINUTES
    samesite = get_cookie_samesite(request_obj)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    set_secure_cookie(
        response,
        key="access_token",
        value=access_token,
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    req_origin = _extract_request_origin(request_obj) or ALLOWED_ORIGIN
    new_csrf = _issue_csrf_cookie(response, request_obj, subject=user_id, session_id=session_id, origin=req_origin)
    _set_no_store_headers(response)
    user_payload = {"user_id": user_id, "email": user["email"], "fullname": user["fullname"]}
    if request.include_bearer_fallback:
        return {
            "message": "Login successful",
            "user": user_payload,
            "default_kb_id": default_kb["kb_id"],
            "access": bearer_fallback,
            "access_token": bearer_fallback,
            "csrf_token": new_csrf,
        }
    bootstrap_proof = await _create_bearer_bootstrap_proof(user_id, session_id, req_origin)
    return {
        "message": "Login successful",
        "user": user_payload,
        "default_kb_id": default_kb["kb_id"],
        "bootstrap_proof": bootstrap_proof,
        "session_binding": _session_binding_digest(user_id, session_id),
        "csrf_token": new_csrf,
    }

@app.get("/api/auth/google/login")
async def google_login(request: Request, return_to: str = None, redirect_uri: str = None, tx_challenge: str = None):
    _require_indexes_ready()
    frontend_return_url = resolve_frontend_return_url(request, return_to)
    canonical_redirect_uri = f"{get_canonical_backend_url(request)}/api/auth/google/callback"
    state, tx_nonce = create_oauth_state(
        "google",
        return_origin=frontend_return_url,
        redirect_uri=canonical_redirect_uri,
        tx_challenge=tx_challenge or "",
    )

    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": canonical_redirect_uri,
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
        "prompt": "select_account"
    }
    url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
    response = RedirectResponse(url=url)
    _set_no_store_headers(response)

    samesite = get_cookie_samesite(request)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    for ck, val in (
        ("google_oauth_state", state),
        ("google_oauth_tx", tx_nonce),
        ("google_oauth_return_to", frontend_return_url),
        ("google_oauth_redirect_uri", canonical_redirect_uri),
    ):
        set_secure_cookie(
            response,
            key=ck,
            value=val,
            httponly=True,
            samesite=samesite,
            secure=secure_flag,
            max_age=300,
        )

    return response

@app.get("/api/auth/google/callback")
async def google_callback(request: Request, response: Response, state: str | None = None, code: str | None = None, error: str | None = None):
    _require_m01_indexes_ready()
    raw_return_to = request.cookies.get("google_oauth_return_to")
    frontend_return_url = resolve_frontend_return_url(request, raw_return_to)
    req_samesite = get_cookie_samesite(request)
    req_secure = IS_PRODUCTION or (req_samesite == "none")

    def _cleanup_and_redirect(url: str) -> RedirectResponse:
        res = RedirectResponse(url=url)
        for ck in ("google_oauth_state", "google_oauth_tx", "google_oauth_return_to", "google_oauth_redirect_uri"):
            delete_secure_cookie(res, key=ck, httponly=True, samesite=req_samesite, secure=req_secure)
        _set_no_store_headers(res)
        return res

    def _error_redirect(msg: str) -> RedirectResponse:
        encoded = urlencode({"error": msg})
        return _cleanup_and_redirect(f"{frontend_return_url}/login?{encoded}")

    if error:
        logger.warning(f"GOOGLE OAUTH ERROR: {error}")
        return _error_redirect("Authentication cancelled")

    if not code:
        logger.warning("GOOGLE OAUTH ERROR: Missing authorization code")
        return _error_redirect("Missing code")

    canonical_redirect_uri = f"{get_canonical_backend_url(request)}/api/auth/google/callback"
    cookie_redirect_uri = request.cookies.get("google_oauth_redirect_uri") or canonical_redirect_uri
    cookie_state = request.cookies.get("google_oauth_state")
    cookie_tx = request.cookies.get("google_oauth_tx")
    oauth_entry: dict = {}
    if (
        not state
        or not cookie_state
        or not hmac.compare_digest(cookie_state, state)
        or not consume_oauth_state(
            "google",
            state,
            tx_nonce=cookie_tx,
            return_origin=frontend_return_url,
            redirect_uri=cookie_redirect_uri,
            out_entry=oauth_entry,
        )
    ):
        logger.warning("GOOGLE OAUTH ERROR: Invalid or replayed state parameter")
        return _error_redirect("Invalid state")

    if not GOOGLE_CLIENT_SECRET:
        logger.error("GOOGLE OAUTH ERROR: GOOGLE_CLIENT_SECRET is missing or unconfigured.")
        return _error_redirect("Authentication failed - server misconfigured")

    async with httpx.AsyncClient() as client:
        token_response = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": cookie_redirect_uri
            },
            timeout=10.0
        )
        token_data = token_response.json()
        id_token_str = token_data.get("id_token")

        if not id_token_str:
            err_detail = token_data.get("error_description") or token_data.get("error") or "Failed to exchange authorization code"
            logger.warning(f"GOOGLE OAUTH ERROR: {err_detail}")
            return _error_redirect("Authentication failed")

        try:
            idinfo = id_token.verify_oauth2_token(
                id_token_str, google_requests.Request(), GOOGLE_CLIENT_ID, clock_skew_in_seconds=60
            )
        except ValueError:
            logger.warning("GOOGLE OAUTH ERROR: Invalid Google token")
            return _error_redirect("Invalid Google token")

        if idinfo.get("email_verified") is not True:
            logger.warning("GOOGLE OAUTH ERROR: Unverified email")
            return _error_redirect("No verified email")

        provider_id = idinfo.get("sub")
        raw_email = idinfo.get("email")
        if not provider_id or not isinstance(provider_id, str) or not raw_email:
            logger.warning("GOOGLE OAUTH ERROR: Missing sub or email claim")
            return _error_redirect("Invalid Google token")

        email = raw_email.strip().lower()
        name = idinfo.get("name", "Google User")

        user, link_err = await _find_or_create_oauth_user(
            provider="google",
            provider_id=provider_id,
            email=email,
            name=name,
        )
        if link_err or not user:
            return _error_redirect(link_err or "Authentication failed")

        return await _issue_oauth_exchange_redirect(
            frontend_return_url=frontend_return_url,
            user_id=user["user_id"],
            tx_nonce=cookie_tx,
            tx_challenge=oauth_entry.get("tx_challenge", ""),
            cleanup_fn=_cleanup_and_redirect,
        )


@app.get("/api/auth/github/login")
async def github_login(request: Request, return_to: str = None, redirect_uri: str = None, tx_challenge: str = None):
    _require_indexes_ready()
    frontend_return_url = resolve_frontend_return_url(request, return_to)
    canonical_redirect_uri = f"{get_canonical_backend_url(request)}/api/auth/github/callback"
    state, tx_nonce = create_oauth_state(
        "github",
        return_origin=frontend_return_url,
        redirect_uri=canonical_redirect_uri,
        tx_challenge=tx_challenge or "",
    )

    params = {
        "client_id": GITHUB_CLIENT_ID,
        "redirect_uri": canonical_redirect_uri,
        "state": state,
        "scope": "user:email"
    }
    url = f"https://github.com/login/oauth/authorize?{urlencode(params)}"
    response = RedirectResponse(url=url)
    _set_no_store_headers(response)

    samesite = get_cookie_samesite(request)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    for ck, val in (
        ("github_oauth_state", state),
        ("github_oauth_tx", tx_nonce),
        ("github_oauth_return_to", frontend_return_url),
        ("github_oauth_redirect_uri", canonical_redirect_uri),
    ):
        set_secure_cookie(
            response,
            key=ck,
            value=val,
            httponly=True,
            samesite=samesite,
            secure=secure_flag,
            max_age=300,
        )

    return response

@app.get("/api/auth/github/callback")
async def github_callback(request: Request, response: Response, state: str | None = None, code: str | None = None, error: str | None = None):
    _require_m01_indexes_ready()
    raw_return_to = request.cookies.get("github_oauth_return_to")
    frontend_return_url = resolve_frontend_return_url(request, raw_return_to)
    req_samesite = get_cookie_samesite(request)
    req_secure = IS_PRODUCTION or (req_samesite == "none")

    def _cleanup_and_redirect(url: str) -> RedirectResponse:
        res = RedirectResponse(url=url)
        for ck in ("github_oauth_state", "github_oauth_tx", "github_oauth_return_to", "github_oauth_redirect_uri"):
            delete_secure_cookie(res, key=ck, httponly=True, samesite=req_samesite, secure=req_secure)
        _set_no_store_headers(res)
        return res

    def _error_redirect(msg: str) -> RedirectResponse:
        encoded = urlencode({"error": msg})
        return _cleanup_and_redirect(f"{frontend_return_url}/login?{encoded}")

    if error:
        logger.warning(f"GITHUB OAUTH ERROR: {error}")
        return _error_redirect("Authentication cancelled")

    if not code:
        logger.warning("GITHUB OAUTH ERROR: Missing authorization code")
        return _error_redirect("Missing code")

    canonical_redirect_uri = f"{get_canonical_backend_url(request)}/api/auth/github/callback"
    cookie_redirect_uri = request.cookies.get("github_oauth_redirect_uri") or canonical_redirect_uri
    cookie_state = request.cookies.get("github_oauth_state")
    cookie_tx = request.cookies.get("github_oauth_tx")
    oauth_entry: dict = {}
    if (
        not state
        or not cookie_state
        or not hmac.compare_digest(cookie_state, state)
        or not consume_oauth_state(
            "github",
            state,
            tx_nonce=cookie_tx,
            return_origin=frontend_return_url,
            redirect_uri=cookie_redirect_uri,
            out_entry=oauth_entry,
        )
    ):
        logger.warning("GITHUB OAUTH ERROR: Invalid or replayed state parameter")
        return _error_redirect("Invalid state")

    if not GITHUB_CLIENT_SECRET:
        logger.error("GITHUB OAUTH ERROR: GITHUB_CLIENT_SECRET is missing or unconfigured.")
        return _error_redirect("Authentication failed - server misconfigured")

    async with httpx.AsyncClient() as client:
        token_response = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": GITHUB_CLIENT_ID,
                "client_secret": GITHUB_CLIENT_SECRET,
                "code": code,
                "redirect_uri": cookie_redirect_uri,
                "state": state
            },
            timeout=10.0
        )
        token_data = token_response.json()
        access_token = token_data.get("access_token")

        if not access_token:
            logger.warning("GITHUB OAUTH ERROR: Failed to get access token")
            return _error_redirect("Authentication failed")

        user_response = await client.get(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10.0
        )
        user_data = user_response.json()
        if not isinstance(user_data, dict) or user_data.get("id") is None:
            logger.warning("GITHUB OAUTH ERROR: Missing stable provider user id")
            return _error_redirect("Authentication failed")

        provider_id = str(user_data["id"])
        name = user_data.get("name") or user_data.get("login") or "GitHub User"

        # Always verify email via /user/emails rather than trusting unverified /user.email
        emails_response = await client.get(
            "https://api.github.com/user/emails",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10.0
        )
        emails_data = emails_response.json()
        if getattr(emails_response, "status_code", 200) != 200 or not isinstance(emails_data, list):
            logger.warning("GITHUB OAUTH ERROR: Invalid /user/emails response")
            return _error_redirect("Authentication failed")

        email = None
        for e in emails_data:
            if isinstance(e, dict) and e.get("primary") and e.get("verified") and e.get("email"):
                email = e.get("email")
                break
        if not email:
            for e in emails_data:
                if isinstance(e, dict) and e.get("verified") and e.get("email"):
                    email = e.get("email")
                    break

        if not email:
            logger.warning("GITHUB OAUTH ERROR: No verified email found")
            return _error_redirect("No verified email")

        email = email.strip().lower()
        user, link_err = await _find_or_create_oauth_user(
            provider="github",
            provider_id=provider_id,
            email=email,
            name=name,
        )
        if link_err or not user:
            return _error_redirect(link_err or "Authentication failed")

        return await _issue_oauth_exchange_redirect(
            frontend_return_url=frontend_return_url,
            user_id=user["user_id"],
            tx_nonce=cookie_tx,
            tx_challenge=oauth_entry.get("tx_challenge", ""),
            cleanup_fn=_cleanup_and_redirect,
        )

class OAuthExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=16, max_length=256)
    tx_verifier: str | None = Field(default=None, min_length=16, max_length=256)
    include_bearer_fallback: bool = False


class BearerFallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bootstrap_proof: str = Field(..., min_length=16, max_length=256)


def _session_binding_digest(user_id: str, sid: str) -> str:
    return hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"{user_id}:{sid}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


async def _create_bearer_bootstrap_proof(
    user_id: str,
    sid: str,
    origin: str,
    ttl_seconds: int = 60,
) -> str:
    """Create a short-lived, single-use, session-and-origin-bound proof for on-demand Bearer fallback."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id is required for bearer bootstrap proof")
    proof = secrets.token_urlsafe(32)
    proof_hash = hashlib.sha256(f"bearer_bootstrap:{proof}".encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    await oauth_exchanges_collection.insert_one(
        {
            "code_hash": proof_hash,
            "kind": "bearer_bootstrap",
            "fallback_eligible": True,
            "user_id": user_id.strip(),
            "sid": sid,
            "origin": origin,
            "created_at": now,
            "expires_at": now + timedelta(seconds=ttl_seconds),
            "consumed_at": None,
        }
    )
    return proof


async def _issue_oauth_exchange_redirect(
    *,
    frontend_return_url: str,
    user_id: str,
    tx_nonce: str,
    tx_challenge: str = "",
    cleanup_fn,
) -> RedirectResponse:
    """Issue a short-lived, single-use, origin-and-transaction-bound OAuth exchange code."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id is required for OAuth exchange issuance")
    exchange_code = secrets.token_urlsafe(32)
    code_hash = hashlib.sha256(exchange_code.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    await oauth_exchanges_collection.insert_one(
        {
            "code_hash": code_hash,
            "user_id": user_id.strip(),
            "origin": frontend_return_url,
            "tx_nonce": tx_nonce,
            "tx_challenge": tx_challenge or None,
            "created_at": now,
            "expires_at": now + timedelta(seconds=120),
            "consumed_at": None,
        }
    )
    redirect_url = f"{frontend_return_url}/#{urlencode({'oauth_code': exchange_code})}"
    redirect_response = cleanup_fn(redirect_url)
    redirect_response.headers["Cache-Control"] = "no-store"
    redirect_response.headers["Pragma"] = "no-cache"

    return_host = _extract_hostname(frontend_return_url)
    if return_host == "cyphr.cfd" or return_host.endswith(".cyphr.cfd"):
        samesite = "lax"
    elif return_host in ("localhost", "127.0.0.1") or not IS_PRODUCTION:
        samesite = COOKIE_SAMESITE
    else:
        samesite = "none"
    secure_flag = IS_PRODUCTION or (samesite == "none")
    set_secure_cookie(
        redirect_response,
        key="cyphr_oauth_tx",
        value=tx_nonce,
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
        max_age=120,
    )
    return redirect_response


@app.post("/api/auth/oauth/exchange")
@limiter.limit(RATE_LIMIT_LOGIN)
async def exchange_oauth_code(request: Request, body_req: OAuthExchangeRequest, response: Response):
    """Atomically exchange a single-use OAuth code for a persisted session and HttpOnly cookie."""
    _require_indexes_ready()
    req_origin = _extract_request_origin(request)
    if not req_origin or not is_origin_allowed(req_origin):
        raise HTTPException(status_code=403, detail="Untrusted origin for OAuth exchange")

    tx_cookie = request.cookies.get("cyphr_oauth_tx")
    verifier = body_req.tx_verifier.strip() if body_req.tx_verifier else None
    if not tx_cookie and not verifier:
        raise HTTPException(status_code=401, detail="Missing OAuth transaction verifier")

    code_hash = hashlib.sha256(body_req.code.strip().encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    query_filter = {
        "code_hash": code_hash,
        "kind": {"$ne": "bearer_bootstrap"},
        "consumed_at": None,
        "expires_at": {"$gt": now},
        "origin": req_origin,
    }
    if verifier:
        query_filter["tx_challenge"] = hashlib.sha256(verifier.encode("utf-8")).hexdigest()
    else:
        query_filter["tx_nonce"] = tx_cookie
        query_filter["tx_challenge"] = None
    exchange_doc = await oauth_exchanges_collection.find_one_and_update(
        query_filter,
        {"$set": {"consumed_at": now}},
    )
    if not exchange_doc:
        raise HTTPException(status_code=401, detail="Invalid, expired, or already used OAuth exchange code")

    user_id = exchange_doc.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=401, detail="User not found")
    user_id = user_id.strip()
    user = await users_collection.find_one({"user_id": user_id})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before access.")

    default_kb = await ensure_default_kb(user_id, kbs_col=knowledge_bases_collection)

    from auth import ACCESS_TOKEN_EXPIRE_MINUTES
    jwt_token = create_access_token(data={"sub": user_id})
    payload = decode_access_token(jwt_token) or {}
    session_id = str(payload["sid"])
    await _create_persisted_session(user_id, session_id)

    samesite = get_cookie_samesite(request)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    delete_secure_cookie(response, key="cyphr_oauth_tx", httponly=True, samesite=samesite, secure=secure_flag)
    set_secure_cookie(
        response,
        key="access_token",
        value=jwt_token,
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    new_csrf = _issue_csrf_cookie(response, request, subject=user_id, session_id=session_id, origin=req_origin)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    user_payload = {"user_id": user_id, "email": user["email"], "fullname": user["fullname"]}
    if body_req.include_bearer_fallback:
        bearer_fallback = create_access_token(
            data={"sub": user_id, "sid": session_id},
            expires_delta=timedelta(minutes=15),
        )
        return {
            "access_token": bearer_fallback,
            "token_type": "bearer",
            "user": user_payload,
            "default_kb_id": default_kb["kb_id"],
            "csrf_token": new_csrf,
        }
    bootstrap_proof = await _create_bearer_bootstrap_proof(user_id, session_id, req_origin)
    return {
        "user": user_payload,
        "default_kb_id": default_kb["kb_id"],
        "bootstrap_proof": bootstrap_proof,
        "session_binding": _session_binding_digest(user_id, session_id),
        "csrf_token": new_csrf,
    }


@app.post("/api/auth/bearer-fallback")
@limiter.limit(RATE_LIMIT_LOGIN)
async def issue_bearer_fallback(request: Request, body_req: BearerFallbackRequest, response: Response):
    """Exchange a single-use, origin-and-session-bound bootstrap proof for a short-lived Bearer token."""
    _require_indexes_ready()
    req_origin = _extract_request_origin(request)
    if not req_origin or not is_origin_allowed(req_origin):
        raise HTTPException(status_code=403, detail="Untrusted origin for Bearer fallback")

    creds = resolve_request_credentials(request)
    if creds["status"] == "conflict":
        raise HTTPException(status_code=401, detail="Conflicting authentication credentials")
    if request.cookies.get("access_token") or (request.headers.get("authorization") or request.headers.get("Authorization")):
        if creds["status"] == "authenticated":
            raise HTTPException(status_code=403, detail="Bearer fallback is unnecessary when session credentials are already present")
        raise HTTPException(status_code=401, detail="Cannot redeem Bearer bootstrap proof alongside invalid or stale credentials")

    proof_hash = hashlib.sha256(f"bearer_bootstrap:{body_req.bootstrap_proof.strip()}".encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    proof_doc = await oauth_exchanges_collection.find_one_and_update(
        {
            "code_hash": proof_hash,
            "kind": "bearer_bootstrap",
            "fallback_eligible": True,
            "origin": req_origin,
            "consumed_at": None,
            "expires_at": {"$gt": now},
        },
        {"$set": {"consumed_at": now}},
    )
    if not proof_doc:
        raise HTTPException(status_code=401, detail="Invalid, expired, or already used Bearer bootstrap proof")

    user_id = proof_doc.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=401, detail="User not found")
    user_id = user_id.strip()
    session_id = str(proof_doc["sid"])
    if not await _is_session_active(session_id, user_id):
        raise HTTPException(status_code=401, detail="Session expired or revoked")

    user = await users_collection.find_one({"user_id": user_id})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before access.")

    bearer_fallback = create_access_token(
        data={"sub": user_id, "sid": session_id},
        expires_delta=timedelta(minutes=15),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "access_token": bearer_fallback,
        "token_type": "bearer",
    }


@app.post("/api/logout")
@limiter.limit(RATE_LIMIT_GENERAL)
async def logout(request: Request, response: Response):
    creds = resolve_request_credentials(request)
    if creds.get("session_id"):
        await _revoke_session(creds["session_id"])
    samesite = get_cookie_samesite(request)
    secure_flag = IS_PRODUCTION or (samesite == "none")
    delete_secure_cookie(
        response,
        key="access_token",
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
    )
    req_origin = _extract_request_origin(request) or ALLOWED_ORIGIN
    new_csrf = _issue_csrf_cookie(response, request, subject="anon", session_id="", origin=req_origin)
    _set_no_store_headers(response)
    return {"message": "Logged out successfully", "csrf_token": new_csrf}

@app.get("/api/me")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_me(request: Request, response: Response, user_and_sid: tuple[dict, str] = Depends(get_current_user_with_session)):
    _set_no_store_headers(response)
    current_user, session_id = user_and_sid
    default_kb = await ensure_default_kb(current_user["user_id"], kbs_col=knowledge_bases_collection)
    return {
        "user": current_user,
        "default_kb_id": default_kb["kb_id"],
        "session_binding": _session_binding_digest(current_user["user_id"], session_id),
    }

@app.get("/api/llm/providers")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_llm_providers(request: Request, response: Response, current_user: dict = Depends(get_current_user)):
    _set_no_store_headers(response)
    try:
        resolve_embedding()
    except EmbeddingConfigurationError:
        return {"providers": [], "default_provider": None, "default_model": None}
    return get_public_provider_catalog()


@app.get("/api/kbs")
@limiter.limit(RATE_LIMIT_GENERAL)
async def list_knowledge_bases(request: Request, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    await ensure_default_kb(user_id, kbs_col=knowledge_bases_collection)
    projection = {f: 0 for f in _KB_INTERNAL_FIELDS}
    cursor = knowledge_bases_collection.find(
        {"user_id": user_id, "status": {"$ne": "deleting"}},
        projection,
    ).sort([("is_default", -1), ("created_at", 1)])
    return await cursor.to_list(length=None)


@app.post("/api/kbs")
@limiter.limit(RATE_LIMIT_GENERAL)
async def create_knowledge_base(request: Request, body_req: CreateKBRequest, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    await ensure_default_kb(user_id, kbs_col=knowledge_bases_collection)
    clean_name = body_req.name
    name_canonical = clean_name.lower()
    existing = await knowledge_bases_collection.find_one(
        {"user_id": user_id, "$or": [{"name": clean_name}, {"name_canonical": name_canonical}]}
    )
    if existing:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    now = datetime.now(timezone.utc)
    kb_doc = {
        "kb_id": str(uuid.uuid4()),
        "user_id": user_id,
        "name": clean_name,
        "name_canonical": name_canonical,
        "is_default": False,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }
    try:
        await knowledge_bases_collection.insert_one(kb_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    return {
        "kb_id": kb_doc["kb_id"],
        "user_id": user_id,
        "name": kb_doc["name"],
        "is_default": False,
        "created_at": kb_doc["created_at"],
        "updated_at": kb_doc["updated_at"],
    }


@app.get("/api/kbs/{kb_id}")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_knowledge_base(request: Request, kb_id: str, current_user: dict = Depends(get_current_user)):
    kb = await resolve_user_kb(current_user["user_id"], kb_id)
    return {k: v for k, v in kb.items() if k not in _KB_INTERNAL_FIELDS}


@app.patch("/api/kbs/{kb_id}")
@limiter.limit(RATE_LIMIT_GENERAL)
async def update_knowledge_base(request: Request, kb_id: str, body_req: UpdateKBRequest, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    if kb.get("is_default"):
        raise HTTPException(status_code=400, detail="Default knowledge base cannot be renamed")
    clean_name = body_req.name
    name_canonical = clean_name.lower()
    dup = await knowledge_bases_collection.find_one(
        {
            "user_id": user_id,
            "kb_id": {"$ne": kb["kb_id"]},
            "$or": [{"name": clean_name}, {"name_canonical": name_canonical}],
        }
    )
    if dup:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    try:
        res = await knowledge_bases_collection.update_one(
            {"kb_id": kb["kb_id"], "user_id": user_id, "status": {"$ne": "deleting"}},
            {"$set": {"name": clean_name, "name_canonical": name_canonical, "updated_at": datetime.now(timezone.utc)}},
        )
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    if res.matched_count == 0:
        cur = await knowledge_bases_collection.find_one({"kb_id": kb["kb_id"], "user_id": user_id})
        if cur and cur.get("status") == "deleting":
            raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    return {"kb_id": kb["kb_id"], "name": clean_name, "is_default": bool(kb.get("is_default"))}


@app.delete("/api/kbs/{kb_id}")
@limiter.limit(RATE_LIMIT_GENERAL)
async def delete_knowledge_base(request: Request, kb_id: str, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id, allow_deleting=True)
    if kb.get("is_default"):
        raise HTTPException(status_code=400, detail="Default knowledge base cannot be deleted")

    target_kb_id = kb["kb_id"]
    now = datetime.now(timezone.utc)
    delete_token = str(uuid.uuid4())
    lease_expires_at = now + timedelta(seconds=KB_DELETE_LEASE_SECONDS)

    claimed = await knowledge_bases_collection.find_one_and_update(
        {
            "kb_id": target_kb_id,
            "user_id": user_id,
            "is_default": {"$ne": True},
            "$or": [
                {"status": {"$ne": "deleting"}},
                {"delete_in_flight": {"$ne": True}},
            ],
        },
        {
            "$set": {
                "status": "deleting",
                "delete_in_flight": True,
                "delete_token": delete_token,
                "delete_lease_expires_at": lease_expires_at,
                "delete_started_at": kb.get("delete_started_at") or now,
                "updated_at": now,
            },
            "$unset": {"delete_error": ""},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        current_kb = await knowledge_bases_collection.find_one({"kb_id": target_kb_id, "user_id": user_id})
        if not current_kb:
            raise HTTPException(status_code=404, detail="Knowledge base not found")
        if current_kb.get("is_default"):
            raise HTTPException(status_code=400, detail="Default knowledge base cannot be deleted")
        raise HTTPException(status_code=409, detail="Knowledge base deletion already in progress")

    deadline = time.monotonic() + KB_DELETE_DRAIN_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        snapshot = await knowledge_bases_collection.find_one({"kb_id": target_kb_id, "user_id": user_id})
        if not snapshot:
            raise HTTPException(status_code=404, detail="Knowledge base not found")
        if _active_lease_count(snapshot) == 0:
            break
        await asyncio.sleep(0.02)
    else:
        snapshot = await knowledge_bases_collection.find_one({"kb_id": target_kb_id, "user_id": user_id})
        if snapshot and _active_lease_count(snapshot) > 0:
            await knowledge_bases_collection.update_one(
                {"kb_id": target_kb_id, "user_id": user_id, "delete_token": delete_token},
                {
                    "$set": {
                        "delete_in_flight": False,
                        "delete_error": "Timed out waiting for in-flight KB writers to drain",
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
            raise HTTPException(
                status_code=409,
                detail="Knowledge base has active operations in progress; retry DELETE to complete cleanup.",
            )

    try:
        await collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})
        await chats_collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})

        rem_docs = await collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
        if rem_docs > 0:
            await collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})
            rem_docs = await collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
            if rem_docs > 0:
                raise RuntimeError(f"Residual documents ({rem_docs}) remain after KB delete sweep")

        rem_chats = await chats_collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
        if rem_chats > 0:
            await chats_collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})
            rem_chats = await chats_collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
            if rem_chats > 0:
                raise RuntimeError(f"Residual chats ({rem_chats}) remain after KB delete sweep")

        del_filter = {"kb_id": target_kb_id, "user_id": user_id, "status": "deleting", "delete_token": delete_token}
        res = await knowledge_bases_collection.delete_one(del_filter)
        if res.deleted_count == 0:
            raise RuntimeError("Knowledge base tombstone missing or deletion token superseded")
        return {"message": "Knowledge base deleted successfully", "kb_id": target_kb_id}
    except HTTPException:
        raise
    except Exception:
        logger.error("Partial failure deleting KB %s; preserving tombstone for recovery.", target_kb_id)
        try:
            await knowledge_bases_collection.update_one(
                {"kb_id": target_kb_id, "user_id": user_id, "delete_token": delete_token},
                {
                    "$set": {
                        "delete_in_flight": False,
                        "delete_error": "Partial KB deletion failed; retry DELETE to complete cleanup",
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
        except Exception:
            logger.warning("Unable to clear delete_in_flight flag after partial KB deletion failure.")
        raise HTTPException(
            status_code=500,
            detail="Knowledge base deletion partially failed and remains recoverable. Retry DELETE to complete cleanup.",
        ) from None


@app.get("/api/documents")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_documents(request: Request, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    pipeline = [
        {"$match": {"user_id": user_id, "kb_id": kb["kb_id"]}},
        {"$group": {"_id": "$doc_id", "filename": {"$first": "$filename"}, "kb_id": {"$first": "$kb_id"}}},
        {"$sort": {"filename": 1}},
    ]
    cursor = collection.aggregate(pipeline)
    docs = await cursor.to_list(length=None)
    return [
        {
            "doc_id": doc["_id"],
            "filename": doc["filename"],
            "kb_id": doc.get("kb_id", kb["kb_id"]),
        }
        for doc in docs
        if doc.get("_id") and doc.get("filename")
    ]

@app.delete("/api/documents/{doc_ref}")
@limiter.limit(RATE_LIMIT_GENERAL)
async def delete_document(request: Request, doc_ref: str, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    result = await collection.delete_many({"user_id": user_id, "kb_id": kb["kb_id"], "doc_id": doc_ref})
    if result.deleted_count == 0:
        result = await collection.delete_many({"user_id": user_id, "kb_id": kb["kb_id"], "filename": doc_ref})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"message": "Document deleted successfully"}

@app.get("/api/chats")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_chats(request: Request, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    cursor = chats_collection.find(
        {"user_id": user_id, "kb_id": kb["kb_id"]},
        {"messages": 0},
    ).sort("created_at", -1)
    chats = await cursor.to_list(length=None)
    for chat in chats:
        chat["_id"] = str(chat["_id"])
    return chats

@app.post("/api/chats/new")
@limiter.limit(RATE_LIMIT_GENERAL)
async def create_new_chat(
    request: Request,
    kb_id: str | None = None,
    body_req: NewChatRequest | None = Body(default=None),
    current_user: dict = Depends(get_current_user),
):
    body_kb_id = body_req.kb_id if body_req is not None else None
    if kb_id is not None and body_kb_id is not None and kb_id.strip() != body_kb_id.strip():
        raise HTTPException(status_code=400, detail="Conflicting kb_id parameters")
    requested_kb_id = body_kb_id if body_kb_id is not None else kb_id

    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, requested_kb_id)
    target_kb_id = kb["kb_id"]
    lease_id = await _acquire_kb_write_lease(user_id, target_kb_id)
    safe_to_release = False
    compensation_failed = False
    try:
        await _assert_kb_active_for_write(user_id, target_kb_id)
        chat_id = str(uuid.uuid4())
        chat_doc = {
            "chat_id": chat_id,
            "user_id": user_id,
            "kb_id": target_kb_id,
            "title": "New Conversation",
            "created_at": datetime.now(timezone.utc),
            "messages": []
        }
        await chats_collection.insert_one(chat_doc)
        try:
            await _assert_kb_active_for_write(user_id, target_kb_id)
        except HTTPException:
            await chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": target_kb_id})
            safe_to_release = True
            raise
        safe_to_release = True
        return {"chat_id": chat_id, "kb_id": target_kb_id, "title": chat_doc["title"]}
    except HTTPException:
        if not compensation_failed:
            safe_to_release = True
        raise
    finally:
        if safe_to_release:
            await _release_kb_write_lease(user_id, target_kb_id, lease_id)

@app.get("/api/chats/{chat_id}")
@limiter.limit(RATE_LIMIT_GENERAL)
async def get_chat(request: Request, chat_id: str, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    chat = await chats_collection.find_one(
        {"chat_id": chat_id, "user_id": user_id, "kb_id": kb["kb_id"]},
        {"_id": 0},
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat

MAX_PDF_SIZE_MB = int(os.getenv("MAX_PDF_SIZE_MB", 25))
MAX_PDF_SIZE_BYTES = MAX_PDF_SIZE_MB * 1024 * 1024

@app.post("/upload")
@limiter.limit(RATE_LIMIT_UPLOAD)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    kb_id: str | None = Form(default=None),
    current_user: dict = Depends(get_current_user),
):
    query_kb_id = request.query_params.get("kb_id")
    if query_kb_id is not None and kb_id is not None and query_kb_id.strip() != kb_id.strip():
        raise HTTPException(status_code=400, detail="Conflicting kb_id parameters")
    requested_kb_id = kb_id if kb_id is not None else query_kb_id

    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, requested_kb_id)
    target_kb_id = kb["kb_id"]

    if not file.filename or not file.filename.endswith('.pdf'):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    contents = bytearray()
    while chunk := await file.read(1024 * 1024):
        contents.extend(chunk)
        if len(contents) > MAX_PDF_SIZE_BYTES:
            raise HTTPException(status_code=413, detail=f"PDF is too large. Maximum size is {MAX_PDF_SIZE_MB} MB.")

    lease_id = await _acquire_kb_write_lease(user_id, target_kb_id)
    safe_to_release = False
    compensation_failed = False
    compensation_failed = False

    async def _pre_insert_kb_check() -> None:
        await _assert_kb_active_for_write(user_id, target_kb_id)

    try:
        doc_id = await process_and_store_document(
            file.filename,
            bytes(contents),
            user_id,
            target_kb_id,
            pre_insert_check=_pre_insert_kb_check,
        )
        try:
            await _assert_kb_active_for_write(user_id, target_kb_id)
        except HTTPException:
            compensation_failed = True
            await collection.delete_many({"user_id": user_id, "kb_id": target_kb_id, "doc_id": doc_id})
            compensation_failed = False
            safe_to_release = True
            raise
        safe_to_release = True
        return {
            "message": f"Successfully processed and stored {file.filename}",
            "doc_id": doc_id,
            "kb_id": target_kb_id,
            "filename": file.filename,
        }
    except HTTPException:
        if not compensation_failed:
            safe_to_release = True
        raise
    except EmbeddingConfigurationError as exc:
        safe_to_release = True
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ValueError as ve:
        safe_to_release = True
        error_msg = str(ve)
        if "too many" in error_msg.lower():
            raise HTTPException(status_code=413, detail=error_msg)
        raise HTTPException(status_code=400, detail=error_msg)
    except DocumentStorageError as e:
        logger.error("Document storage failed with uncertain DB outcome.")
        raise HTTPException(status_code=500, detail=str(e)) from None
    except Exception as e:
        if not compensation_failed:
            safe_to_release = True
        logger.error("Document processing failed.")
        # Only pass through our own controlled Exception messages, otherwise generic 500
        safe_messages = ["Failed to generate embeddings. Upload aborted."]
        detail = str(e) if str(e) in safe_messages else "An internal server error occurred while processing the document."
        raise HTTPException(status_code=500, detail=detail)
    finally:
        if safe_to_release:
            await _release_kb_write_lease(user_id, target_kb_id, lease_id)

class TitleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Title must not be empty")
        return stripped

@app.patch("/api/chats/{chat_id}/title")
@limiter.limit(RATE_LIMIT_GENERAL)
async def update_chat_title(
    request: Request,
    chat_id: str,
    req: TitleRequest,
    kb_id: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    result = await chats_collection.update_one(
        {"chat_id": chat_id, "user_id": user_id, "kb_id": kb["kb_id"]},
        {"$set": {"title": req.title}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"message": "Title updated successfully"}

@app.delete("/api/chats/{chat_id}")
@limiter.limit(RATE_LIMIT_GENERAL)
async def delete_chat(
    request: Request,
    chat_id: str,
    kb_id: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    user_id = current_user["user_id"]
    kb = await resolve_user_kb(user_id, kb_id)
    result = await chats_collection.delete_one(
        {"chat_id": chat_id, "user_id": user_id, "kb_id": kb["kb_id"]}
    )
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"message": "Chat successfully deleted"}

@app.post("/chat")
@limiter.limit(RATE_LIMIT_CHAT)
async def chat(request: Request, body_req: ChatRequest, current_user: dict = Depends(get_current_user)):
    request = body_req
    lease_id = None
    kb_id = ""
    user_id = ""
    safe_to_release = False
    compensation_failed = False
    try:
        user_id = current_user["user_id"]
        kb = await resolve_user_kb(user_id, request.kb_id)
        kb_id = kb["kb_id"]

        chat_id = request.chat_id
        is_new_chat = not chat_id
        chat_exists = None
        if not is_new_chat:
            chat_exists = await chats_collection.find_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
            if not chat_exists:
                raise HTTPException(status_code=404, detail="Chat not found")

        # Reject blocked chat choices before any provider sees the prompt, including utility calls.
        resolve_provider(request.provider, request.model)
        resolve_embedding()

        lease_id = await _acquire_kb_write_lease(user_id, kb_id)

        if is_new_chat:
            await _assert_kb_active_for_write(user_id, kb_id)
            chat_id = str(uuid.uuid4())
            chat_doc = {
                "chat_id": chat_id,
                "user_id": user_id,
                "kb_id": kb_id,
                "title": "New Conversation",
                "created_at": datetime.now(timezone.utc),
                "messages": []
            }
            await chats_collection.insert_one(chat_doc)
            try:
                await _assert_kb_active_for_write(user_id, kb_id)
            except HTTPException:
                try:
                    await chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
                except Exception:
                    compensation_failed = True
                    logger.warning("Failed to compensate chat %s after concurrent KB deletion.", chat_id)
                raise

        chat_kwargs = {"provider_id": request.provider, "model_id": request.model}
        if chat_exists and chat_exists.get("messages"):
            chat_kwargs["chat_history"] = chat_exists["messages"]
        answer = await generate_chat_response(request.message, user_id, kb_id, **chat_kwargs)

        compensation_failed = False
        try:
            await _assert_kb_active_for_write(user_id, kb_id)
        except HTTPException:
            if is_new_chat:
                try:
                    await chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
                except Exception:
                    compensation_failed = True
                    logger.warning("Failed to compensate chat %s after concurrent KB deletion.", chat_id)
            raise

        # Auto-title logic
        chat_title = "New Conversation"
        if not is_new_chat:
            chat_title = chat_exists.get("title", "New Conversation")

        generated_title = None
        if chat_title == "New Conversation":
            new_title = await generate_auto_title(request.message)
            if new_title and new_title != "New Conversation":
                await chats_collection.update_one(
                    {"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id},
                    {"$set": {"title": new_title}}
                )
                generated_title = new_title

        # Update chat thread
        user_msg = {"role": "user", "content": request.message, "timestamp": datetime.now(timezone.utc)}
        assistant_msg = {"role": "assistant", "content": answer, "timestamp": datetime.now(timezone.utc)}

        await chats_collection.update_one(
            {"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id},
            {"$push": {"messages": {"$each": [user_msg, assistant_msg]}}}
        )

        compensation_failed = False
        try:
            await _assert_kb_active_for_write(user_id, kb_id)
        except HTTPException:
            if is_new_chat:
                try:
                    await chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
                except Exception:
                    compensation_failed = True
                    logger.warning("Failed to compensate chat %s after concurrent KB deletion.", chat_id)
            raise

        response_payload = {"response": answer, "chat_id": chat_id, "kb_id": kb_id}
        if generated_title:
            response_payload["title"] = generated_title
        elif not is_new_chat:
            response_payload["title"] = chat_title
        else:
            # If it's a new chat, but title generation failed, provide the default.
            response_payload["title"] = "New Conversation"

        safe_to_release = True
        return response_payload
    except HTTPException:
        if not compensation_failed:
            safe_to_release = True
        raise
    except ProviderSelectionError as exc:
        safe_to_release = True
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except (ProviderPolicyError, EmbeddingConfigurationError) as exc:
        safe_to_release = True
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ProviderRequestError as exc:
        safe_to_release = True
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except EmbeddingError:
        safe_to_release = True
        raise HTTPException(status_code=502, detail="The embedding request failed. Please try again.") from None
    except PyMongoError:
        logger.error("Chat DB operation failed with uncertain outcome.")
        raise HTTPException(status_code=500, detail="Failed to generate response. Please try again.") from None
    except Exception:
        safe_to_release = True
        logger.error("Chat generation failed.")
        raise HTTPException(status_code=500, detail="Failed to generate response. Please try again.") from None
    finally:
        if lease_id and safe_to_release:
            await _release_kb_write_lease(user_id, kb_id, lease_id)

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, workers=1, reload=not IS_PRODUCTION, proxy_headers=True, forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"))
