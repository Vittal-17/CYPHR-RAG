"""Local stubbed FastAPI server for reproducible M-02 browser E2E verification."""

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
    """Enforce exact localhost MongoDB allowlist before any imports, connections, or writes."""
    if (uri, db_name) not in _ALLOWED_TEST_TARGETS:
        raise RuntimeError("Refusing to run E2E server against non-allowlisted MongoDB target")


MONGO_URI = os.environ.get("M02_E2E_MONGODB_URI", "mongodb://127.0.0.1:27028/cyphr_m02_test")
DB_NAME = os.environ.get("M02_E2E_DB_NAME", "cyphr_m02_test")
_validate_test_db_target(MONGO_URI, DB_NAME)

BACKEND_PORT = int(os.environ.get("E2E_BACKEND_PORT", "18080"))
FRONTEND_PORT = int(os.environ.get("E2E_FRONTEND_PORT", "5173"))
INSTANCE_TOKEN = os.environ.get("E2E_INSTANCE_TOKEN", "")
FRONTEND_ORIGIN = f"http://localhost:{FRONTEND_PORT}"
BACKEND_ORIGIN = f"http://localhost:{BACKEND_PORT}"

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

os.environ["ENV"] = "development"
os.environ["MONGODB_URI"] = MONGO_URI
os.environ["MONGO_URI"] = MONGO_URI
os.environ["DB_NAME"] = DB_NAME
os.environ["JWT_SECRET_KEY"] = "synthetic-browser-e2e-jwt-secret-key-32bytes"
os.environ["CSRF_SECRET"] = "synthetic-browser-e2e-csrf-secret-key-32bytes"
os.environ["FRONTEND_URL"] = FRONTEND_ORIGIN
os.environ["ALLOWED_ORIGIN"] = FRONTEND_ORIGIN
os.environ["BACKEND_URL"] = BACKEND_ORIGIN
os.environ["GOOGLE_CLIENT_ID"] = "stub-google-client-id"
os.environ["GOOGLE_CLIENT_SECRET"] = "stub-google-client-secret"
os.environ["GITHUB_CLIENT_ID"] = "stub-github-client-id"
os.environ["GITHUB_CLIENT_SECRET"] = "stub-github-client-secret"

import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *a, **kw: False

import uvicorn  # noqa: E402
from fastapi import Request  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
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


class _StubAsyncClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, data=None, headers=None, **kwargs):
        if "oauth2.googleapis.com/token" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"id_token": "stub-google-id-token"})
        if "github.com/login/oauth/access_token" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"access_token": "stub-gh-token"})
        raise RuntimeError("Unexpected outbound POST in local stub")

    async def get(self, url, headers=None, **kwargs):
        if "api.github.com/user/emails" in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: [{"email": "gh-e2e@example.com", "primary": True, "verified": True}],
            )
        if "api.github.com/user" in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"id": 99001, "login": "ghe2e", "name": "GitHub E2E"},
            )
        raise RuntimeError("Unexpected outbound GET in local stub")


main.httpx.AsyncClient = _StubAsyncClient
main.id_token.verify_oauth2_token = lambda token, req, audience, **kwargs: {
    "sub": "google-e2e-sub-1",
    "email": "google-e2e@example.com",
    "email_verified": True,
    "name": "Google E2E",
}


class _LocalOAuthStubRewriteMiddleware(BaseHTTPMiddleware):
    """Rewrite external Google/GitHub authorize redirects to local stub endpoints."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        loc = response.headers.get("location")
        if loc and loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?"):
            qs = parse_qs(urlparse(loc).query)
            state = qs.get("state", [""])[0]
            response.headers["location"] = f"{BACKEND_ORIGIN}/stub-idp/google?{urlencode({'state': state})}"
        elif loc and loc.startswith("https://github.com/login/oauth/authorize?"):
            qs = parse_qs(urlparse(loc).query)
            state = qs.get("state", [""])[0]
            response.headers["location"] = f"{BACKEND_ORIGIN}/stub-idp/github?{urlencode({'state': state})}"
        return response


main.app.add_middleware(_LocalOAuthStubRewriteMiddleware)


@main.app.get("/stub-idp/health")
async def stub_idp_health():
    return {"status": "ok", "pid": os.getpid(), "instance_token": INSTANCE_TOKEN}


@main.app.get("/stub-idp/google")
async def stub_idp_google(state: str):
    return RedirectResponse(
        url=f"/api/auth/google/callback?{urlencode({'code': 'stub-google-auth-code', 'state': state})}"
    )


@main.app.get("/stub-idp/github")
async def stub_idp_github(state: str):
    return RedirectResponse(
        url=f"/api/auth/github/callback?{urlencode({'code': 'stub-github-auth-code', 'state': state})}"
    )


@main.app.on_event("startup")
async def _init_e2e_db():
    _validate_test_db_target(MONGO_URI, DB_NAME)
    for col_name in ("users", "knowledge_bases", "chats", database.COLLECTION_NAME, "sessions", "oauth_exchanges", "migration_state"):
        await db[col_name].delete_many({})
    await database.ensure_indexes()


if __name__ == "__main__":
    uvicorn.run(main.app, host="127.0.0.1", port=BACKEND_PORT, log_level="warning")
