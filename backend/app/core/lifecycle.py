"""Initialize and close one runtime for each application lifespan."""

from contextlib import asynccontextmanager
import logging

from config import Settings
from database import MongoStore
from embeddings import EmbeddingClients
from llm_providers import ProviderClients
from app.core.security import RequestSecurity
from app.domains.evidence_first import EvidenceFirstAnswers
from app.domains.freellm_beta import FreeLLMBeta
from app.domains.identity import IdentityService
from app.domains.knowledge_bases import KnowledgeBaseService
from app.domains.retrieval import RetrievalService
from app.domains.ingestion import IngestionService
from app.domains.conversations import ConversationService

logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, settings: Settings, mongo: MongoStore):
        self.settings = settings
        self.mongo = mongo
        self.security = RequestSecurity(settings)
        self.identity = IdentityService(mongo, self.security)
        self.kbs = KnowledgeBaseService(mongo)
        self.llm = ProviderClients(settings.llm)
        self.beta = FreeLLMBeta(mongo, self.llm, settings.beta,
                              require_worker=settings.is_production and settings.beta.enabled)
        self.embeddings = EmbeddingClients(settings.embedding)
        self.ingestion = IngestionService(mongo, self.embeddings, settings.ingestion)
        self.retrieval = RetrievalService(
            mongo, self.embeddings, self.llm, min_score=settings.retrieval_min_score,
            beta=self.beta if settings.beta.enabled else None, answer_policy=EvidenceFirstAnswers(),
        )
        self.conversations = ConversationService(mongo, self.kbs, self.retrieval)
        self.cors_origins = self.security.get_allowed_origins()

    async def close(self):
        try:
            await self.embeddings.close()
        finally:
            try:
                await self.llm.close_provider_clients()
            finally:
                try:
                    if self.beta.quota is not None:
                        await self.beta.quota.close()
                finally:
                    self.mongo.close()


@asynccontextmanager
async def lifespan(app):
    runtime = app.state.runtime
    owns_runtime = runtime is None
    if owns_runtime:
        settings = Settings.from_env()
        settings.validate_startup()
        mongo = MongoStore(settings.mongo)
        try:
            runtime = Runtime(settings, mongo)
        except BaseException:
            mongo.close()
            raise
        app.state.runtime = runtime
    try:
        settings = runtime.settings
        if not owns_runtime:
            settings.validate_startup()
        if not settings.is_production and settings.google_client_id and not settings.google_client_secret:
            logger.warning("WARNING: GOOGLE_CLIENT_SECRET is not set. Google OAuth code exchange will fail until added to .env.")
        await runtime.mongo.check_connection()
        if settings.is_production and settings.beta.enabled:
            await runtime.beta.verify_provisioned_accounts()
            await runtime.beta.quota.claim_worker()
        await runtime.mongo.ensure_indexes()
        yield
    finally:
        if owns_runtime:
            try:
                await runtime.close()
            finally:
                app.state.runtime = None
