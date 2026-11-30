"""Authentication API routes."""

import hashlib
import hmac
import httpx
import logging
import uuid
from app.api.schemas import (
    BearerFallbackRequest,
    LoginRequest,
    OAuthExchangeRequest,
    RegisterRequest,
)
from app.core.context import get_runtime
from app.core.dependencies import get_current_user_with_session
from app.core.http import set_no_store_headers
from app.core.security import _extract_request_origin, delete_secure_cookie, set_secure_cookie
from app.domains.identity import _is_ambiguous_mixed_auth
from auth import ACCESS_TOKEN_EXPIRE_MINUTES, get_password_hash, verify_password
from database import ensure_default_kb
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from pymongo.errors import DuplicateKeyError
from urllib.parse import urlencode


logger = logging.getLogger(__name__)


async def _issue_password_session(
    request: Request,
    response: Response,
    *,
    user_payload: dict,
    default_kb_id: str,
    message: str,
    include_bearer_fallback: bool,
) -> dict:
    runtime = get_runtime(request)
    user_id = user_payload["user_id"]
    access_token = runtime.security.create_access_token(data={"sub": user_id})
    payload = runtime.security.decode_access_token(access_token) or {}
    session_id = str(payload["sid"])
    await runtime.identity._create_persisted_session(user_id, session_id)
    bearer_fallback = runtime.security.create_access_token(
        data={"sub": user_id, "sid": session_id},
        expires_delta=timedelta(minutes=15),
    )
    samesite = runtime.security.get_cookie_samesite(request)
    secure_flag = runtime.settings.is_production or (samesite == "none")
    set_secure_cookie(
        response,
        key="access_token",
        value=access_token,
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    req_origin = _extract_request_origin(request) or runtime.settings.frontend_url
    new_csrf = runtime.security._issue_csrf_cookie(response, request, subject=user_id, session_id=session_id, origin=req_origin)
    set_no_store_headers(response)
    if include_bearer_fallback:
        return {
            "message": message,
            "user": user_payload,
            "default_kb_id": default_kb_id,
            "access": bearer_fallback,
            "access_token": bearer_fallback,
            "csrf_token": new_csrf,
        }
    bootstrap_proof = await runtime.identity._create_bearer_bootstrap_proof(user_id, session_id, req_origin)
    return {
        "message": message,
        "user": user_payload,
        "default_kb_id": default_kb_id,
        "bootstrap_proof": bootstrap_proof,
        "session_binding": runtime.security._session_binding_digest(user_id, session_id),
        "csrf_token": new_csrf,
    }


def require_public_auth(runtime):
    if runtime.settings.beta.enabled:
        raise HTTPException(403, "This beta workspace requires an invitation.")


async def auth_policy(request: Request, response: Response):
    set_no_store_headers(response)
    return {"invite_only": get_runtime(request).settings.beta.enabled}


async def register(request: Request, body_req: RegisterRequest, response: Response):
    runtime = get_runtime(request)
    require_public_auth(runtime)
    runtime.identity._require_indexes_ready()
    canonical_email = str(body_req.email).strip().lower()
    existing_user = await runtime.mongo.users_collection.find_one({"email": canonical_email})
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    user_id = str(uuid.uuid4())
    hashed_password = await run_in_threadpool(get_password_hash, body_req.password)
    user_doc = {
        "user_id": user_id,
        "fullname": body_req.fullname,
        "email": canonical_email,
        "hashed_password": hashed_password,
        "auth_provider": "password",
        "email_verified": False,
        "created_at": datetime.now(timezone.utc),
    }

    try:
        await runtime.mongo.users_collection.insert_one(user_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=400, detail="Email already registered")

    default_kb = await ensure_default_kb(user_id, kbs_col=runtime.mongo.knowledge_bases_collection)

    return await _issue_password_session(
        request,
        response,
        user_payload={"user_id": user_id, "email": canonical_email, "fullname": body_req.fullname},
        default_kb_id=default_kb["kb_id"],
        message="User registered successfully",
        include_bearer_fallback=body_req.include_bearer_fallback,
    )


async def login(request: Request, body_req: LoginRequest, response: Response):
    runtime = get_runtime(request)
    runtime.identity._require_indexes_ready()
    canonical_email = str(body_req.email).strip().lower()
    user = await runtime.mongo.users_collection.find_one({"email": canonical_email})
    if user and _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before password sign-in.")
    if user and user.get("hashed_password"):
        try:
            is_valid = await run_in_threadpool(verify_password, body_req.password, user["hashed_password"])
        except (ValueError, TypeError):
            logger.warning("Corrupted password hash encountered for login")
            is_valid = False
    else:
        dummy_hash = "$2b$12$Ad.JhLIiX8Dtu/AtpaiCWuGzdVRHNgX/Rs8tH5m7nTXfA8VZ74LJC"
        await run_in_threadpool(verify_password, body_req.password, dummy_hash)
        is_valid = False
    if not is_valid:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    user_id = user.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=403, detail="Account migration required before sign-in.")
    user_id = user_id.strip()
    runtime.identity.require_approved_account(user_id)
    default_kb = await ensure_default_kb(user_id, kbs_col=runtime.mongo.knowledge_bases_collection)

    return await _issue_password_session(
        request,
        response,
        user_payload={"user_id": user_id, "email": user["email"], "fullname": user["fullname"]},
        default_kb_id=default_kb["kb_id"],
        message="Login successful",
        include_bearer_fallback=body_req.include_bearer_fallback,
    )


async def google_login(request: Request, return_to: str = None, redirect_uri: str = None, tx_challenge: str = None):
    runtime = get_runtime(request)
    require_public_auth(runtime)
    runtime.identity._require_indexes_ready()
    frontend_return_url = runtime.security.resolve_frontend_return_url(request, return_to)
    canonical_redirect_uri = f"{runtime.security.get_canonical_backend_url(request)}/api/auth/google/callback"
    state, tx_nonce = runtime.identity.create_oauth_state(
        "google",
        return_origin=frontend_return_url,
        redirect_uri=canonical_redirect_uri,
        tx_challenge=tx_challenge or "",
    )

    params = {
        "client_id": runtime.settings.google_client_id,
        "response_type": "code",
        "redirect_uri": canonical_redirect_uri,
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
        "prompt": "select_account"
    }
    url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
    response = RedirectResponse(url=url)
    set_no_store_headers(response)

    samesite = runtime.security.get_cookie_samesite(request)
    secure_flag = runtime.settings.is_production or (samesite == "none")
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


async def google_callback(request: Request, response: Response, state: str | None = None, code: str | None = None, error: str | None = None):
    runtime = get_runtime(request)
    require_public_auth(runtime)
    runtime.identity._require_indexes_ready()
    raw_return_to = request.cookies.get("google_oauth_return_to")
    frontend_return_url = runtime.security.resolve_frontend_return_url(request, raw_return_to)
    req_samesite = runtime.security.get_cookie_samesite(request)
    req_secure = runtime.settings.is_production or (req_samesite == "none")

    def _cleanup_and_redirect(url: str) -> RedirectResponse:
        res = RedirectResponse(url=url)
        for ck in ("google_oauth_state", "google_oauth_tx", "google_oauth_return_to", "google_oauth_redirect_uri"):
            delete_secure_cookie(res, key=ck, httponly=True, samesite=req_samesite, secure=req_secure)
        set_no_store_headers(res)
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

    canonical_redirect_uri = f"{runtime.security.get_canonical_backend_url(request)}/api/auth/google/callback"
    cookie_redirect_uri = request.cookies.get("google_oauth_redirect_uri") or canonical_redirect_uri
    cookie_state = request.cookies.get("google_oauth_state")
    cookie_tx = request.cookies.get("google_oauth_tx")
    oauth_entry: dict = {}
    if (
        not state
        or not cookie_state
        or not hmac.compare_digest(cookie_state, state)
        or not runtime.identity.consume_oauth_state(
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

    if not runtime.settings.google_client_secret:
        logger.error("GOOGLE OAUTH ERROR: GOOGLE_CLIENT_SECRET is missing or unconfigured.")
        return _error_redirect("Authentication failed - server misconfigured")

    async with httpx.AsyncClient() as client:
        token_response = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": runtime.settings.google_client_id,
                "client_secret": runtime.settings.google_client_secret,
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
                id_token_str, google_requests.Request(), runtime.settings.google_client_id, clock_skew_in_seconds=60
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

        user, link_err = await runtime.identity._find_or_create_oauth_user(
            provider="google",
            provider_id=provider_id,
            email=email,
            name=name,
        )
        if link_err or not user:
            return _error_redirect(link_err or "Authentication failed")

        return await runtime.identity._issue_oauth_exchange_redirect(
            frontend_return_url=frontend_return_url,
            user_id=user["user_id"],
            tx_nonce=cookie_tx,
            tx_challenge=oauth_entry.get("tx_challenge", ""),
            cleanup_fn=_cleanup_and_redirect,
        )


async def github_login(request: Request, return_to: str = None, redirect_uri: str = None, tx_challenge: str = None):
    runtime = get_runtime(request)
    require_public_auth(runtime)
    runtime.identity._require_indexes_ready()
    frontend_return_url = runtime.security.resolve_frontend_return_url(request, return_to)
    canonical_redirect_uri = f"{runtime.security.get_canonical_backend_url(request)}/api/auth/github/callback"
    state, tx_nonce = runtime.identity.create_oauth_state(
        "github",
        return_origin=frontend_return_url,
        redirect_uri=canonical_redirect_uri,
        tx_challenge=tx_challenge or "",
    )

    params = {
        "client_id": runtime.settings.github_client_id,
        "redirect_uri": canonical_redirect_uri,
        "state": state,
        "scope": "user:email"
    }
    url = f"https://github.com/login/oauth/authorize?{urlencode(params)}"
    response = RedirectResponse(url=url)
    set_no_store_headers(response)

    samesite = runtime.security.get_cookie_samesite(request)
    secure_flag = runtime.settings.is_production or (samesite == "none")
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


async def github_callback(request: Request, response: Response, state: str | None = None, code: str | None = None, error: str | None = None):
    runtime = get_runtime(request)
    require_public_auth(runtime)
    runtime.identity._require_indexes_ready()
    raw_return_to = request.cookies.get("github_oauth_return_to")
    frontend_return_url = runtime.security.resolve_frontend_return_url(request, raw_return_to)
    req_samesite = runtime.security.get_cookie_samesite(request)
    req_secure = runtime.settings.is_production or (req_samesite == "none")

    def _cleanup_and_redirect(url: str) -> RedirectResponse:
        res = RedirectResponse(url=url)
        for ck in ("github_oauth_state", "github_oauth_tx", "github_oauth_return_to", "github_oauth_redirect_uri"):
            delete_secure_cookie(res, key=ck, httponly=True, samesite=req_samesite, secure=req_secure)
        set_no_store_headers(res)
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

    canonical_redirect_uri = f"{runtime.security.get_canonical_backend_url(request)}/api/auth/github/callback"
    cookie_redirect_uri = request.cookies.get("github_oauth_redirect_uri") or canonical_redirect_uri
    cookie_state = request.cookies.get("github_oauth_state")
    cookie_tx = request.cookies.get("github_oauth_tx")
    oauth_entry: dict = {}
    if (
        not state
        or not cookie_state
        or not hmac.compare_digest(cookie_state, state)
        or not runtime.identity.consume_oauth_state(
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

    if not runtime.settings.github_client_secret:
        logger.error("GITHUB OAUTH ERROR: GITHUB_CLIENT_SECRET is missing or unconfigured.")
        return _error_redirect("Authentication failed - server misconfigured")

    async with httpx.AsyncClient() as client:
        token_response = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": runtime.settings.github_client_id,
                "client_secret": runtime.settings.github_client_secret,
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
        user, link_err = await runtime.identity._find_or_create_oauth_user(
            provider="github",
            provider_id=provider_id,
            email=email,
            name=name,
        )
        if link_err or not user:
            return _error_redirect(link_err or "Authentication failed")

        return await runtime.identity._issue_oauth_exchange_redirect(
            frontend_return_url=frontend_return_url,
            user_id=user["user_id"],
            tx_nonce=cookie_tx,
            tx_challenge=oauth_entry.get("tx_challenge", ""),
            cleanup_fn=_cleanup_and_redirect,
        )


async def exchange_oauth_code(request: Request, body_req: OAuthExchangeRequest, response: Response):
    """Atomically exchange a single-use OAuth code for a persisted session and HttpOnly cookie."""
    runtime = get_runtime(request)
    require_public_auth(runtime)
    runtime.identity._require_indexes_ready()
    req_origin = _extract_request_origin(request)
    if not req_origin or not runtime.security.is_origin_allowed(req_origin):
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
    exchange_doc = await runtime.mongo.oauth_exchanges_collection.find_one_and_update(
        query_filter,
        {"$set": {"consumed_at": now}},
    )
    if not exchange_doc:
        raise HTTPException(status_code=401, detail="Invalid, expired, or already used OAuth exchange code")

    user_id = exchange_doc.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=401, detail="User not found")
    user_id = user_id.strip()
    user = await runtime.mongo.users_collection.find_one({"user_id": user_id})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before access.")

    default_kb = await ensure_default_kb(user_id, kbs_col=runtime.mongo.knowledge_bases_collection)

    jwt_token = runtime.security.create_access_token(data={"sub": user_id})
    payload = runtime.security.decode_access_token(jwt_token) or {}
    session_id = str(payload["sid"])
    await runtime.identity._create_persisted_session(user_id, session_id)

    samesite = runtime.security.get_cookie_samesite(request)
    secure_flag = runtime.settings.is_production or (samesite == "none")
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
    new_csrf = runtime.security._issue_csrf_cookie(response, request, subject=user_id, session_id=session_id, origin=req_origin)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    user_payload = {"user_id": user_id, "email": user["email"], "fullname": user["fullname"]}
    if body_req.include_bearer_fallback:
        bearer_fallback = runtime.security.create_access_token(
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
    bootstrap_proof = await runtime.identity._create_bearer_bootstrap_proof(user_id, session_id, req_origin)
    return {
        "user": user_payload,
        "default_kb_id": default_kb["kb_id"],
        "bootstrap_proof": bootstrap_proof,
        "session_binding": runtime.security._session_binding_digest(user_id, session_id),
        "csrf_token": new_csrf,
    }


async def issue_bearer_fallback(request: Request, body_req: BearerFallbackRequest, response: Response):
    """Exchange a single-use, origin-and-session-bound bootstrap proof for a short-lived Bearer token."""
    runtime = get_runtime(request)
    runtime.identity._require_indexes_ready()
    req_origin = _extract_request_origin(request)
    if not req_origin or not runtime.security.is_origin_allowed(req_origin):
        raise HTTPException(status_code=403, detail="Untrusted origin for Bearer fallback")

    creds = runtime.security.resolve_request_credentials(request)
    if creds["status"] == "conflict":
        raise HTTPException(status_code=401, detail="Conflicting authentication credentials")
    if request.cookies.get("access_token") or (request.headers.get("authorization") or request.headers.get("Authorization")):
        if creds["status"] == "authenticated":
            raise HTTPException(status_code=403, detail="Bearer fallback is unnecessary when session credentials are already present")
        raise HTTPException(status_code=401, detail="Cannot redeem Bearer bootstrap proof alongside invalid or stale credentials")

    proof_hash = hashlib.sha256(f"bearer_bootstrap:{body_req.bootstrap_proof.strip()}".encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    proof_doc = await runtime.mongo.oauth_exchanges_collection.find_one_and_update(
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
    runtime.identity.require_approved_account(user_id)
    session_id = str(proof_doc["sid"])
    if not await runtime.identity._is_session_active(session_id, user_id):
        raise HTTPException(status_code=401, detail="Session expired or revoked")

    user = await runtime.mongo.users_collection.find_one({"user_id": user_id})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if _is_ambiguous_mixed_auth(user):
        raise HTTPException(status_code=403, detail="Account requires ownership verification before access.")

    bearer_fallback = runtime.security.create_access_token(
        data={"sub": user_id, "sid": session_id},
        expires_delta=timedelta(minutes=15),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "access_token": bearer_fallback,
        "token_type": "bearer",
    }


async def logout(request: Request, response: Response):
    runtime = get_runtime(request)
    creds = runtime.security.resolve_request_credentials(request)
    if creds.get("session_id"):
        await runtime.identity._revoke_session(creds["session_id"])
    samesite = runtime.security.get_cookie_samesite(request)
    secure_flag = runtime.settings.is_production or (samesite == "none")
    delete_secure_cookie(
        response,
        key="access_token",
        httponly=True,
        samesite=samesite,
        secure=secure_flag,
    )
    req_origin = _extract_request_origin(request) or runtime.settings.frontend_url
    new_csrf = runtime.security._issue_csrf_cookie(response, request, subject="anon", session_id="", origin=req_origin)
    set_no_store_headers(response)
    return {"message": "Logged out successfully", "csrf_token": new_csrf}


async def get_me(request: Request, response: Response, user_and_sid: tuple[dict, str] = Depends(get_current_user_with_session)):
    runtime = get_runtime(request)
    set_no_store_headers(response)
    current_user, session_id = user_and_sid
    default_kb = await ensure_default_kb(current_user["user_id"], kbs_col=runtime.mongo.knowledge_bases_collection)
    return {
        "user": current_user,
        "default_kb_id": default_kb["kb_id"],
        "session_binding": runtime.security._session_binding_digest(current_user["user_id"], session_id),
    }


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.post("/api/register")(limit("register")(register))
    router.post("/api/login")(limit("login")(login))
    router.get("/api/auth/policy")(limit("general")(auth_policy))
    router.get("/api/auth/google/login")(google_login)
    router.get("/api/auth/google/callback")(google_callback)
    router.get("/api/auth/github/login")(github_login)
    router.get("/api/auth/github/callback")(github_callback)
    router.post("/api/auth/oauth/exchange")(limit("login")(exchange_oauth_code))
    router.post("/api/auth/bearer-fallback")(limit("login")(issue_bearer_fallback))
    router.post("/api/logout")(limit("general")(logout))
    router.get("/api/me")(limit("general")(get_me))
    return router
