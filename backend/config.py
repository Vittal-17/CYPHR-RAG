"""Environment parsing for the web app and standalone backend entry points."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlparse

import dotenv


BETA_FRONTEND_ORIGIN = "https://beta.cyphr.cfd"
BETA_API_HOST = "api.beta.cyphr.cfd"
BETA_BACKEND_ORIGIN = f"https://{BETA_API_HOST}"


def load_environment() -> None:
    dotenv.load_dotenv()


def validate_production_origin_url(url: str | None, name: str = "URL") -> str:
    """Validate that a configured production origin URL is a clean HTTPS origin."""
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
    return validate_production_origin_url(url, "BACKEND_URL")


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"FATAL: {name} must be a positive integer") from exc
    if value <= 0:
        raise ValueError(f"FATAL: {name} must be greater than zero")
    return value


def get_motor_client_options() -> dict:
    return {
        "serverSelectionTimeoutMS": _positive_int("MONGO_SERVER_SELECTION_TIMEOUT_MS", 5000),
        "connectTimeoutMS": _positive_int("MONGO_CONNECT_TIMEOUT_MS", 10000),
        "socketTimeoutMS": _positive_int("MONGO_SOCKET_TIMEOUT_MS", 15000),
        "maxPoolSize": _positive_int("MONGO_MAX_POOL_SIZE", 50),
    }


@dataclass(frozen=True)
class MongoSettings:
    uri: str = field(repr=False)
    db_name: str
    collection_name: str
    options: dict

    @classmethod
    def from_env(cls):
        uri = os.getenv("MONGODB_URI")
        if not uri:
            raise ValueError("FATAL: MONGODB_URI environment variable is not set!")
        return cls(uri, os.getenv("MONGODB_DB_NAME", "vault_ai"),
                   os.getenv("MONGODB_COLLECTION_NAME", "documents"), get_motor_client_options())


@dataclass(frozen=True)
class TokenSettings:
    secret_key: str = field(repr=False)
    algorithm: str

    @classmethod
    def from_env(cls):
        secret = os.getenv("JWT_SECRET_KEY")
        if not secret:
            raise ValueError("FATAL: JWT_SECRET_KEY environment variable is not set!")
        if os.getenv("ENVIRONMENT") == "production" and len(secret) < 32:
            raise ValueError("FATAL: JWT_SECRET_KEY must be at least 32 characters long in production")
        return cls(secret, os.getenv("JWT_ALGORITHM", "HS256"))


@dataclass
class Settings:
    mongo: MongoSettings
    tokens: TokenSettings
    is_production: bool
    frontend_url: str
    backend_url: str | None
    cookie_samesite: str
    vercel_project_name: str
    google_client_id: str | None
    google_client_secret: str | None = field(repr=False)
    github_client_id: str | None
    github_client_secret: str | None = field(repr=False)
    csrf_token_max_age_seconds: int
    oauth_state_max_entries: int
    max_pdf_size_mb: int
    rate_limits: dict[str, str]
    llm: LLMSettings
    embedding: EmbeddingSettings
    ingestion: IngestionSettings
    retrieval_min_score: float = 0.5
    beta: BetaSettings = field(default_factory=lambda: BetaSettings())

    @property
    def max_pdf_size_bytes(self) -> int:
        return self.max_pdf_size_mb * 1024 * 1024

    @classmethod
    def from_env(cls):
        load_environment()
        production = os.getenv("ENVIRONMENT") == "production"
        samesite = os.getenv("COOKIE_SAMESITE", "none" if production else "lax").lower()
        if samesite not in ("lax", "strict", "none"):
            raise ValueError("COOKIE_SAMESITE must be 'lax', 'strict', or 'none'")
        if samesite == "none" and not production:
            samesite = "lax"
        frontend_url = os.getenv("FRONTEND_URL")
        if not frontend_url and production:
            raise ValueError("FATAL: FRONTEND_URL environment variable must be set in production")
        backend_url = os.getenv("BACKEND_URL")
        return cls(
            mongo=MongoSettings.from_env(),
            tokens=TokenSettings.from_env(),
            is_production=production,
            frontend_url=(frontend_url or "http://localhost:5173").rstrip("/"),
            backend_url=backend_url.rstrip("/") if backend_url else backend_url,
            cookie_samesite=samesite,
            vercel_project_name=os.getenv("VERCEL_PROJECT_NAME", "cyphr-rag").strip(),
            google_client_id=os.getenv("GOOGLE_CLIENT_ID"),
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
            github_client_id=os.getenv("GITHUB_CLIENT_ID"),
            github_client_secret=os.getenv("GITHUB_CLIENT_SECRET"),
            csrf_token_max_age_seconds=int(os.getenv("CSRF_TOKEN_MAX_AGE_SECONDS", "3600")),
            oauth_state_max_entries=int(os.getenv("OAUTH_STATE_MAX_ENTRIES", "10000")),
            max_pdf_size_mb=_positive_int("MAX_PDF_SIZE_MB", 25),
            llm=LLMSettings.from_env(),
            embedding=EmbeddingSettings.from_env(),
            ingestion=IngestionSettings.from_env(),
            retrieval_min_score=retrieval_min_score(),
            beta=BetaSettings.from_env(),
            rate_limits={
                "login": os.getenv("RATE_LIMIT_LOGIN", "10/minute"),
                "register": os.getenv("RATE_LIMIT_REGISTER", "5/hour"),
                "upload": os.getenv("RATE_LIMIT_UPLOAD", "10/hour"),
                "chat": os.getenv("RATE_LIMIT_CHAT", "20/minute"),
                "general": os.getenv("RATE_LIMIT_GENERAL", "100/minute"),
            },
        )

    def validate_startup(self) -> None:
        workers = int(os.getenv("WEB_CONCURRENCY", "1") or "1")
        if workers > 1:
            raise RuntimeError(
                "FATAL: WEB_CONCURRENCY > 1 is not supported with process-local OAuth state store. "
                "Run single-worker uvicorn."
            )
        if self.llm.freellm_enabled and not self.beta.enabled:
            raise ValueError("FreeLLM requires invite-only beta mode.")
        beta_origins = self.frontend_url == BETA_FRONTEND_ORIGIN or self.backend_url == BETA_BACKEND_ORIGIN
        beta_database = self.mongo.db_name.startswith("cyphr_beta_")
        if (beta_origins or beta_database) and not self.is_production:
            raise ValueError("Beta origins and databases require production HTTPS settings.")
        if self.is_production:
            if not self.beta.enabled and (beta_origins or beta_database):
                raise ValueError("Beta origins and databases require invite-only beta mode.")
            if self.beta.enabled:
                if self.frontend_url != BETA_FRONTEND_ORIGIN or self.backend_url != BETA_BACKEND_ORIGIN:
                    raise ValueError("Beta mode requires the dedicated frontend and API origins.")
                if not beta_database or self.mongo.db_name == "cyphr_beta_":
                    raise ValueError("Beta mode requires a dedicated cyphr_beta_ MongoDB database.")
                if self.mongo.collection_name != "documents":
                    raise ValueError("Beta mode requires the isolated documents collection.")
                if workers != 1 or self.cookie_samesite != "lax":
                    raise ValueError("Beta mode requires one worker and SameSite=lax.")
                if not self.beta.users or not self.beta.manifest_path:
                    raise ValueError("Beta mode requires invited accounts and a matching manifest.")
                if (self.embedding.provider, self.embedding.dimensions, jina_embedding_model()) != (
                    "jina", 768, "jina-embeddings-v3",
                ):
                    raise ValueError("Beta mode requires the approved Jina model and dimensions.")
            validate_production_backend_url(self.backend_url)
            validate_production_origin_url(self.frontend_url, "FRONTEND_URL")
            if self.google_client_id and not self.google_client_secret:
                raise ValueError("FATAL: GOOGLE_CLIENT_SECRET must be configured when GOOGLE_CLIENT_ID is set in production.")
            if self.github_client_id and not self.github_client_secret:
                raise ValueError("FATAL: GITHUB_CLIENT_SECRET must be configured when GITHUB_CLIENT_ID is set in production.")


def is_maintenance_mode() -> bool:
    return os.getenv("MAINTENANCE_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def retrieval_min_score() -> float:
    score = float(os.getenv("RETRIEVAL_MIN_SCORE", "0.5"))
    if not 0.5 <= score <= 1:
        raise ValueError("RETRIEVAL_MIN_SCORE must be between 0.5 and 1.")
    return score


def additional_allowed_origins() -> str:
    return os.getenv("ADDITIONAL_ALLOWED_ORIGINS", "")


@dataclass(frozen=True)
class BetaSettings:
    enabled: bool = False
    users: frozenset[str] = frozenset()
    manifest_path: str = ""
    user_tokens: int = 1_000_000
    user_requests: int = 1_000
    deployment_tokens: int = 8_000_000
    deployment_requests: int = 8_000

    def __post_init__(self):
        if len(self.users) > 10:
            raise ValueError("Beta mode allows at most ten approved accounts.")
        if any(not 1 <= limit <= 2**31 - 1 for limit in (
            self.user_tokens, self.user_requests, self.deployment_tokens, self.deployment_requests,
        )):
            raise ValueError("FreeLLM quota limits are out of range.")

    @classmethod
    def from_env(cls):
        mode = os.getenv("BETA_MODE", "false").lower()
        if mode not in {"true", "false"}:
            raise ValueError("BETA_MODE must be true or false.")
        return cls(
            mode == "true",
            frozenset(item.strip() for item in os.getenv("BETA_ALLOWED_USER_IDS", "").split(",") if item.strip()),
            os.getenv("BETA_TEST_MANIFEST_PATH", ""),
            _positive_int("FREELLM_USER_TOKENS_PER_DAY", 1_000_000),
            _positive_int("FREELLM_USER_REQUESTS_PER_DAY", 1_000),
            _positive_int("FREELLM_DEPLOYMENT_TOKENS_PER_DAY", 8_000_000),
            _positive_int("FREELLM_DEPLOYMENT_REQUESTS_PER_DAY", 8_000),
        )

    def permits_account(self, user_id: str) -> bool:
        return not self.enabled or user_id in self.users


@dataclass(frozen=True)
class LLMSettings:
    default_provider: str
    default_model: str
    gemini_enabled: bool
    groq_enabled: bool
    freellm_enabled: bool = False

    @classmethod
    def from_env(cls):
        return cls(
            os.getenv("LLM_DEFAULT_PROVIDER", "groq"),
            os.getenv("LLM_DEFAULT_MODEL", "openai/gpt-oss-20b"),
            os.getenv("LLM_GEMINI_ENABLED", "false").lower() == "true",
            os.getenv("LLM_GROQ_ENABLED", "false").lower() == "true",
            os.getenv("LLM_FREELLM_ENABLED", "false").lower() == "true",
        )


@dataclass(frozen=True)
class EmbeddingSettings:
    provider: str
    dimensions: int
    batch_size: int
    safe_tpm: int
    safe_rpm: int
    max_concurrency: int
    token_safety_margin: float
    max_retries: int

    @classmethod
    def from_env(cls):
        return cls(
            os.getenv("EMBEDDING_PROVIDER", "jina").lower(),
            int(os.getenv("EMBEDDING_DIMENSIONS", "768")),
            int(os.getenv("EMBEDDING_BATCH_SIZE", "50")),
            int(os.getenv("JINA_SAFE_TPM", "80000")),
            int(os.getenv("JINA_SAFE_RPM", "80")),
            int(os.getenv("JINA_MAX_CONCURRENCY", "2")),
            float(os.getenv("EMBEDDING_TOKEN_SAFETY_MARGIN", "0.15")),
            int(os.getenv("EMBEDDING_MAX_RETRIES", "3")),
        )


@dataclass(frozen=True)
class IngestionSettings:
    max_pdf_pages: int
    max_chunks_per_document: int
    max_pdf_size_bytes: int = 25 * 1024 * 1024

    @classmethod
    def from_env(cls):
        return cls(
            _positive_int("MAX_PDF_PAGES", 200),
            _positive_int("MAX_CHUNKS_PER_DOCUMENT", 5000),
            _positive_int("MAX_PDF_SIZE_MB", 25) * 1024 * 1024,
        )


def jina_embedding_model() -> str:
    return os.getenv("JINA_EMBEDDING_MODEL", "jina-embeddings-v3")


def provider_approvals() -> str:
    return os.getenv("PROVIDER_PRIVACY_APPROVALS", "")


def provider_credential(name: str) -> str:
    return os.getenv(name, "")
