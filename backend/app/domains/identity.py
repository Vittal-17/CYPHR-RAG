"""Persisted sessions, immutable account ownership and OAuth exchange operations."""

import hashlib
import hmac
import logging
import secrets
import time
import uuid
from app.core.security import RequestSecurity, _extract_hostname, set_secure_cookie
from collections import OrderedDict
from config import is_maintenance_mode
from database import MongoStore, ensure_default_kb
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from pymongo.errors import DuplicateKeyError
from urllib.parse import urlencode


logger = logging.getLogger(__name__)


def _is_ambiguous_mixed_auth(user: dict) -> bool:
    """Return True if a legacy account has both password and OAuth auth without verified ownership."""
    has_password = bool(user.get("hashed_password"))
    has_oauth = user.get("auth_provider") in ("google", "github") or bool(user.get("oauth_providers"))
    return has_password and has_oauth and user.get("ownership_verified") is not True


class IdentityService:
    """Own the per-worker OAuth transaction store and persisted identity operations."""

    def __init__(self, mongo: MongoStore, security: RequestSecurity):
        self.mongo = mongo
        self.security = security
        self._oauth_state_store: OrderedDict[str, dict] = OrderedDict()

    def _require_indexes_ready(self) -> None:
        if is_maintenance_mode():
            raise HTTPException(
                status_code=503,
                detail="Service unavailable during maintenance mode.",
            )
        if self.mongo.readiness.m01 != "ready" or self.mongo.readiness.m03 != "ready":
            raise HTTPException(
                status_code=503,
                detail="Authentication unavailable: mandatory identity and schema index verification not ready.",
            )

    def require_approved_account(self, user_id):
        if not self.security.settings.beta.permits_account(user_id):
            raise HTTPException(403, "This beta workspace requires an approved account.")

    async def _create_persisted_session(self, user_id: str, sid: str, expires_delta: timedelta | None = None) -> None:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id is required for session creation")
        from auth import ACCESS_TOKEN_EXPIRE_MINUTES
        now = datetime.now(timezone.utc)
        delta = expires_delta if expires_delta is not None else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        await self.mongo.sessions_collection.insert_one(
            {
                "sid": sid,
                "user_id": user_id.strip(),
                "created_at": now,
                "expires_at": now + delta,
                "revoked_at": None,
            }
        )

    async def _is_session_active(self, sid: str | None, user_id: str) -> bool:
        if not sid or not isinstance(user_id, str) or not user_id.strip():
            return False
        session_doc = await self.mongo.sessions_collection.find_one(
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

    async def _revoke_session(self, sid: str | None) -> None:
        if not sid:
            return
        await self.mongo.sessions_collection.update_one(
            {"sid": sid, "revoked_at": None},
            {"$set": {"revoked_at": datetime.now(timezone.utc)}},
        )

    async def get_current_user_with_session(self, request: Request) -> tuple[dict, str]:
        self._require_indexes_ready()
        creds = self.security.resolve_request_credentials(request)
        if creds["status"] == "conflict":
            raise HTTPException(status_code=401, detail="Conflicting authentication credentials")
        if creds["status"] != "authenticated" or not creds["sub"]:
            if not creds["has_any_token"]:
                raise HTTPException(status_code=401, detail="Not authenticated")
            raise HTTPException(status_code=401, detail="Invalid token")

        user_id = creds["sub"]
        self.require_approved_account(user_id)
        session_id = str(creds.get("session_id") or "")
        if not await self._is_session_active(session_id, user_id):
            raise HTTPException(status_code=401, detail="Session expired or revoked")

        user = await self.mongo.users_collection.find_one({"user_id": user_id})
        if not user or not isinstance(user.get("user_id"), str) or user["user_id"] != user_id:
            raise HTTPException(status_code=401, detail="User not found")
        if _is_ambiguous_mixed_auth(user):
            raise HTTPException(status_code=403, detail="Account requires ownership verification before access.")
        return {"user_id": user["user_id"], "email": user["email"], "fullname": user["fullname"]}, session_id

    def create_oauth_state(
        self,
        provider: str,
        *,
        return_origin: str = "",
        redirect_uri: str = "",
        tx_challenge: str = "",
        ttl_seconds: int = 300,
    ) -> tuple[str, str]:
        """Create a bounded, single-use OAuth state bound to browser tx, provider, return origin, and callback URI."""
        now = time.time()
        expired = [k for k, v in self._oauth_state_store.items() if v["expires_at"] < now]
        for k in expired:
            self._oauth_state_store.pop(k, None)
        while len(self._oauth_state_store) >= self.security.settings.oauth_state_max_entries:
            self._oauth_state_store.popitem(last=False)

        state = secrets.token_urlsafe(24)
        tx_nonce = secrets.token_urlsafe(24)
        self._oauth_state_store[state] = {
            "provider": provider,
            "tx_hash": hashlib.sha256(tx_nonce.encode("utf-8")).hexdigest(),
            "tx_challenge": tx_challenge.strip() if tx_challenge else "",
            "return_origin": return_origin,
            "redirect_uri": redirect_uri,
            "expires_at": now + ttl_seconds,
        }
        return state, tx_nonce

    def consume_oauth_state(
        self,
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
        entry = self._oauth_state_store.pop(state, None)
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

    async def _find_or_create_oauth_user(self, *, provider: str, provider_id: str, email: str, name: str) -> tuple[dict | None, str | None]:
        """
        Resolve an OAuth user strictly by stable provider identity.
        Never performs email-only linking, provider-subject reassignment, or ambiguous mixed-auth login.
        """
        if self.security.settings.beta.enabled:
            return None, "Use an approved beta account to sign in."
        canonical_email = email.strip().lower()
        user = await self.mongo.users_collection.find_one({f"oauth_providers.{provider}": provider_id})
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
            await ensure_default_kb(user["user_id"], kbs_col=self.mongo.knowledge_bases_collection)
            return user, None

        user = await self.mongo.users_collection.find_one({"auth_provider": provider, "provider_id": provider_id})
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
                await self.mongo.users_collection.update_one(
                    {"_id": user["_id"]},
                    {"$set": {f"oauth_providers.{provider}": provider_id}},
                )
            await ensure_default_kb(user["user_id"], kbs_col=self.mongo.knowledge_bases_collection)
            return user, None

        existing = await self.mongo.users_collection.find_one({"email": canonical_email})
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
            await self.mongo.users_collection.insert_one(user_doc)
            await ensure_default_kb(user_doc["user_id"], kbs_col=self.mongo.knowledge_bases_collection)
            return user_doc, None
        except DuplicateKeyError:
            existing = await self.mongo.users_collection.find_one({f"oauth_providers.{provider}": provider_id})
            if (
                existing
                and not _is_ambiguous_mixed_auth(existing)
                and existing.get("email_verified") is True
                and isinstance(existing.get("user_id"), str)
                and existing["user_id"].strip()
            ):
                await ensure_default_kb(existing["user_id"], kbs_col=self.mongo.knowledge_bases_collection)
                return existing, None
            return None, "An account with this email already exists. Please sign in with your existing method."

    async def _create_bearer_bootstrap_proof(
        self,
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
        await self.mongo.oauth_exchanges_collection.insert_one(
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
        self,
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
        await self.mongo.oauth_exchanges_collection.insert_one(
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
        elif return_host in ("localhost", "127.0.0.1") or not self.security.settings.is_production:
            samesite = self.security.settings.cookie_samesite
        else:
            samesite = "none"
        secure_flag = self.security.settings.is_production or (samesite == "none")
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
