"""Credential resolution, cookie policy and request security tokens."""

import auth
import hashlib
import hmac
import logging
import re
import secrets
import time
from config import (
    Settings,
    additional_allowed_origins,
    validate_production_backend_url,
    validate_production_origin_url,
)
from fastapi import HTTPException, Request, Response
from urllib.parse import urlparse


logger = logging.getLogger(__name__)
_SLUG_RE = re.compile(r"^[a-zA-Z0-9-]+$")


def _extract_hostname(origin_or_referer: str) -> str:
    if not origin_or_referer:
        return ""
    try:
        parsed = urlparse(origin_or_referer)
        return (parsed.hostname or "").lower()
    except Exception:
        return ""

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



class RequestSecurity:
    """Apply the same credential, origin and signing rules in every request layer."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def create_access_token(self, data: dict, expires_delta=None):
        return auth.create_access_token(data, expires_delta, settings=self.settings.tokens)

    def decode_access_token(self, token: str):
        return auth.decode_access_token(token, settings=self.settings.tokens)

    def resolve_request_credentials(self, request: Request) -> dict:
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

        cookie_payload = self.decode_access_token(cookie_token) if cookie_token else None
        bearer_payload = self.decode_access_token(bearer_token) if bearer_token else None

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

    def get_cookie_samesite(self, request: Request | None = None) -> str:
        """
        Dynamically determine cookie SameSite policy:
        - If request comes from cyphr.cfd (apex or subdomains): returns 'lax' (same-site, immune to 3rd-party cookie blocking).
        - If request comes from localhost / local dev / not production: returns 'lax' (or explicit override).
        - If request comes from configured *.vercel.app (or external production origin): returns 'none'.
        - If COOKIE_SAMESITE is explicitly configured to 'strict' or modified by tests, preserve it.
        """
        if self.settings.is_production and self.settings.beta.enabled:
            return "lax"
        if self.settings.cookie_samesite == "strict":
            return "strict"
        if request:
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            host = _extract_hostname(origin)
            if host == "cyphr.cfd" or host.endswith(".cyphr.cfd"):
                return "lax"
            if host in ("localhost", "127.0.0.1") or not self.settings.is_production:
                return self.settings.cookie_samesite
            return "none"
        return self.settings.cookie_samesite

    def get_allowed_origins(self) -> list[str]:
        if self.settings.beta.enabled:
            return [self.settings.frontend_url]
        origins = {
            self.settings.frontend_url,
            "https://cyphr.cfd",
            "https://www.cyphr.cfd",
        }
        if self.settings.vercel_project_name and _SLUG_RE.match(self.settings.vercel_project_name):
            origins.add(f"https://{self.settings.vercel_project_name}.vercel.app")
        if not self.settings.is_production:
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
        addl = additional_allowed_origins()
        if addl:
            for o in addl.split(","):
                clean_o = o.strip().rstrip("/")
                if clean_o:
                    if self.settings.is_production:
                        try:
                            clean_o = validate_production_origin_url(clean_o, "ADDITIONAL_ALLOWED_ORIGINS")
                        except ValueError:
                            logger.warning("Ignoring invalid or insecure origin in production: %s", clean_o)
                            continue
                    origins.add(clean_o)
        return [o.rstrip("/") for o in origins if o]

    def is_origin_allowed(self, origin: str | None) -> bool:
        if not origin or not isinstance(origin, str):
            return False
        clean_origin = origin.strip().rstrip("/")
        if not clean_origin:
            return False
        if clean_origin in self.get_allowed_origins():
            return True
        return False

    def get_canonical_backend_url(self, request: Request) -> str:
        """
        Returns the deterministic base URL for backend OAuth callback endpoints.
        In production, BACKEND_URL is required and X-Forwarded-Host is never trusted.
        """
        if self.settings.is_production:
            try:
                return validate_production_backend_url(self.settings.backend_url)
            except ValueError as exc:
                logger.error("Canonical backend URL error: %s", exc)
                raise HTTPException(status_code=500, detail="Server misconfigured") from exc
        if self.settings.backend_url:
            return self.settings.backend_url
        return f"{request.url.scheme}://{request.url.netloc}".rstrip('/')

    def _extract_safe_origin(self, raw_url: str | None, *, require_origin_only: bool = False) -> str | None:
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
        return candidate if self.is_origin_allowed(candidate) else None

    def resolve_frontend_return_url(self, request: Request, return_to: str | None = None) -> str:
        """
        Safely resolves the frontend return URL for OAuth redirects.
        Strictly validates against allowed origins to prevent Open Redirect vulnerabilities.
        Falls back safely to FRONTEND_URL.
        """
        if return_to:
            safe = self._extract_safe_origin(return_to, require_origin_only=True)
            if safe:
                return safe
            logger.warning("Untrusted return_to origin rejected: %s. Falling back to FRONTEND_URL.", return_to)

        origin_hdr = request.headers.get("origin") or request.headers.get("referer") or ""
        if origin_hdr:
            safe = self._extract_safe_origin(origin_hdr, require_origin_only=False)
            if safe:
                return safe

        return self.settings.frontend_url

    def _resolve_get_csrf_origin(self, request: Request) -> str:
        """Resolve origin for GET /api/csrf even when same-origin browsers omit Origin/Referer."""
        req_origin = _extract_request_origin(request)
        if req_origin and self.is_origin_allowed(req_origin):
            return req_origin
        host_hdr = (request.headers.get("host") or "").strip()
        if host_hdr:
            scheme = "https" if self.settings.is_production else request.url.scheme
            candidate = f"{scheme}://{host_hdr}".rstrip("/")
            if self.is_origin_allowed(candidate):
                return candidate
        return self.settings.frontend_url

    def create_csrf_token(self, subject: str = "anon", session_id: str = "", origin: str = "") -> str:
        """
        Generates a cryptographically signed, timestamped, session+origin-bound CSRF token:
        format: <entropy>.<timestamp>.<binding>.<signature>
        Signed with SECRET_KEY using HMAC-SHA256.
        """
        entropy = secrets.token_hex(16)
        timestamp = int(time.time())
        binding = _csrf_binding(subject, session_id, origin)
        payload = f"{entropy}.{timestamp}.{binding}"
        signature = hmac.new(self.settings.tokens.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{signature}"

    def verify_csrf_token(
        self,
        token: str,
        *,
        expected_subject: str | None = None,
        expected_session_id: str | None = None,
        expected_origin: str | None = None,
        max_age_seconds: int | None = None,
    ) -> bool:
        """
        Validates the cryptographic HMAC signature, freshness, and unique session+origin binding of a CSRF token.
        """
        if max_age_seconds is None:
            max_age_seconds = self.settings.csrf_token_max_age_seconds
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
        expected_sig = hmac.new(self.settings.tokens.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected_sig):
            return False
        if expected_subject is not None and expected_origin is not None:
            expected_binding = _csrf_binding(expected_subject, expected_session_id or "", expected_origin)
            if not hmac.compare_digest(binding, expected_binding):
                return False
        return True

    def _issue_csrf_cookie(self, response: Response, request: Request, *, subject: str, session_id: str, origin: str) -> str:
        token = self.create_csrf_token(subject=subject, session_id=session_id, origin=origin)
        samesite = self.get_cookie_samesite(request)
        secure_flag = self.settings.is_production or (samesite == "none")
        set_secure_cookie(
            response,
            key="csrf_token",
            value=token,
            httponly=False,
            samesite=samesite,
            secure=secure_flag,
        )
        return token

    def _session_binding_digest(self, user_id: str, sid: str) -> str:
        return hmac.new(
            self.settings.tokens.secret_key.encode("utf-8"),
            f"{user_id}:{sid}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
