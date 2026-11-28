"""Isolated HTTPS cross-site FastAPI backend for M-02V verification."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse

_ALLOWED_TEST_TARGETS = {
    ("mongodb://127.0.0.1:27028/cyphr_m02_test", "cyphr_m02_test"),
    ("mongodb://localhost:27028/cyphr_m02_test", "cyphr_m02_test"),
}


def _validate_test_db_target(uri: str, db_name: str) -> None:
    if (uri, db_name) not in _ALLOWED_TEST_TARGETS:
        raise RuntimeError("Refusing to run M-02V server against non-allowlisted MongoDB target")


MONGO_URI = os.environ.get("M02_E2E_MONGODB_URI", "mongodb://127.0.0.1:27028/cyphr_m02_test")
DB_NAME = os.environ.get("M02_E2E_DB_NAME", "cyphr_m02_test")
_validate_test_db_target(MONGO_URI, DB_NAME)

BACKEND_PORT = int(os.environ.get("E2E_BACKEND_PORT", "18443"))
FRONTEND_ORIGIN = os.environ["E2E_FRONTEND_ORIGIN"].rstrip("/")
BACKEND_ORIGIN = os.environ["E2E_BACKEND_ORIGIN"].rstrip("/")
IDP_ORIGIN = os.environ["E2E_IDP_ORIGIN"].rstrip("/")
CA_CERT_PATH = os.environ["E2E_CA_CERT"]
SSL_CERT_PATH = os.environ["E2E_SSL_CERT"]
SSL_KEY_PATH = os.environ["E2E_SSL_KEY"]
INSTANCE_TOKEN = os.environ["E2E_INSTANCE_TOKEN"]
SKIP_DB_RESET = os.environ.get("E2E_SKIP_DB_RESET", "") == "1"

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

for _var in (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "ADDITIONAL_ALLOWED_ORIGINS",
):
    os.environ.pop(_var, None)

os.environ["ENVIRONMENT"] = "production"
os.environ["COOKIE_SAMESITE"] = "none"
os.environ["MONGODB_URI"] = MONGO_URI
os.environ["MONGO_URI"] = MONGO_URI
os.environ["MONGODB_DB_NAME"] = DB_NAME
os.environ["DB_NAME"] = DB_NAME
os.environ["JWT_SECRET_KEY"] = "synthetic-m02v-https-jwt-secret-key-32bytes"
os.environ["SECRET_KEY"] = "synthetic-m02v-https-csrf-secret-key-32bytes"
os.environ["CSRF_SECRET"] = "synthetic-m02v-https-csrf-secret-key-32bytes"
os.environ["FRONTEND_URL"] = FRONTEND_ORIGIN
os.environ["ALLOWED_ORIGIN"] = FRONTEND_ORIGIN
os.environ["BACKEND_URL"] = BACKEND_ORIGIN
os.environ["GOOGLE_CLIENT_ID"] = "stub-m02v-google-client-id"
os.environ["GOOGLE_CLIENT_SECRET"] = "stub-m02v-google-client-secret"
os.environ["GITHUB_CLIENT_ID"] = "stub-m02v-github-client-id"
os.environ["GITHUB_CLIENT_SECRET"] = "stub-m02v-github-client-secret"

import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *a, **kw: False

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import Request  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402

import database  # noqa: E402
import main  # noqa: E402

client = AsyncIOMotorClient(MONGO_URI)
db = client[DB_NAME]
database.client = client
database.db = db
database.collection = db[database.COLLECTION_NAME]
database.users_collection = db["users"]
database.knowledge_bases_collection = db["knowledge_bases"]
database.chats_collection = db["chats"]
database.sessions_collection = db["sessions"]
database.oauth_exchanges_collection = db["oauth_exchanges"]
database.migration_state_collection = db["migration_state"]
database.M01_INDEX_STATUS = "ready"
database.M03_INDEX_STATUS = "ready"

main.users_collection = database.users_collection
main.knowledge_bases_collection = database.knowledge_bases_collection
main.chats_collection = database.chats_collection
main.collection = database.collection
main.sessions_collection = database.sessions_collection
main.oauth_exchanges_collection = database.oauth_exchanges_collection
main.migration_state_collection = database.migration_state_collection

_real_async_client_cls = httpx.AsyncClient


class _LocalHttpsIdpAsyncClient:
    """Route Google/GitHub token & userinfo calls exclusively over verified TLS to the owned local IdP."""

    def __init__(self, *args, **kwargs):
        self._client = _real_async_client_cls(verify=CA_CERT_PATH, timeout=10.0)

    async def __aenter__(self):
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self._client.__aexit__(*args)

    async def post(self, url, data=None, headers=None, **kwargs):
        if "oauth2.googleapis.com/token" in url:
            return await self._client.post(f"{IDP_ORIGIN}/google/token", data=data, headers=headers)
        if "github.com/login/oauth/access_token" in url:
            return await self._client.post(f"{IDP_ORIGIN}/github/token", data=data, headers=headers)
        raise RuntimeError(f"Blocked unexpected outbound POST in M-02V stub: {url}")

    async def get(self, url, headers=None, **kwargs):
        if "api.github.com/user/emails" in url:
            return await self._client.get(f"{IDP_ORIGIN}/github/user/emails", headers=headers)
        if "api.github.com/user" in url:
            return await self._client.get(f"{IDP_ORIGIN}/github/user", headers=headers)
        raise RuntimeError(f"Blocked unexpected outbound GET in M-02V stub: {url}")


main.httpx.AsyncClient = _LocalHttpsIdpAsyncClient


def _verify_stub_google_id_token(token_value, req, audience, **kwargs):
    if token_value != "m02v-stub-google-id-token":
        raise ValueError("Invalid stub Google id_token")
    return {
        "sub": "google-m02v-sub-1",
        "email": "google-m02v@example.com",
        "email_verified": True,
        "name": "Google M02V",
    }


main.id_token.verify_oauth2_token = _verify_stub_google_id_token


class _CrossSiteIdPRedirectMiddleware(BaseHTTPMiddleware):
    """Rewrite external Google/GitHub authorize redirects to our owned HTTPS local IdP origin."""

    async def dispatch(self, request: Request, call_next):
        delay_ms = request.headers.get("x-m02v-delay-ms")
        if delay_ms and delay_ms.isdigit():
            import asyncio
            await asyncio.sleep(min(int(delay_ms), 8000) / 1000.0)
        response = await call_next(request)
        loc = response.headers.get("location")
        if loc and loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?"):
            qs = parse_qs(urlparse(loc).query)
            state = qs.get("state", [""])[0]
            redirect_uri = qs.get("redirect_uri", [""])[0]
            response.headers["location"] = (
                f"{IDP_ORIGIN}/google/auth?{urlencode({'state': state, 'redirect_uri': redirect_uri})}"
            )
        elif loc and loc.startswith("https://github.com/login/oauth/authorize?"):
            qs = parse_qs(urlparse(loc).query)
            state = qs.get("state", [""])[0]
            redirect_uri = qs.get("redirect_uri", [""])[0]
            response.headers["location"] = (
                f"{IDP_ORIGIN}/github/auth?{urlencode({'state': state, 'redirect_uri': redirect_uri})}"
            )
        return response


main.app.add_middleware(_CrossSiteIdPRedirectMiddleware)


@main.app.get("/stub-idp/health")
async def stub_idp_health():
    return {"status": "ok", "pid": os.getpid(), "instance_token": INSTANCE_TOKEN}


def _prepare_e2e_db_sync() -> None:
    import asyncio

    async def _prep():
        _validate_test_db_target(MONGO_URI, DB_NAME)
        tmp_client = AsyncIOMotorClient(MONGO_URI)
        try:
            tmp_db = tmp_client[DB_NAME]
            if not SKIP_DB_RESET:
                for col_name in ("users", "knowledge_bases", "chats", database.COLLECTION_NAME, "sessions", "oauth_exchanges", "migration_state"):
                    await tmp_db[col_name].delete_many({})
            await database.ensure_m01_indexes(tmp_db["users"])
            await database.ensure_m03_indexes(
                users_col=tmp_db["users"],
                kbs_col=tmp_db["knowledge_bases"],
                sessions_col=tmp_db["sessions"],
                oauth_exchanges_col=tmp_db["oauth_exchanges"],
                chats_col=tmp_db["chats"],
                docs_col=tmp_db[database.COLLECTION_NAME],
                migration_col=tmp_db["migration_state"],
            )
        finally:
            tmp_client.close()

    asyncio.run(_prep())


if __name__ == "__main__":
    _prepare_e2e_db_sync()
    uvicorn.run(
        main.app,
        host="127.0.0.1",
        port=BACKEND_PORT,
        ssl_keyfile=SSL_KEY_PATH,
        ssl_certfile=SSL_CERT_PATH,
        log_level="warning",
    )
