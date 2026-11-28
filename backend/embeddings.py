import logging
import asyncio
import httpx
import math
import time
import random

from functools import lru_cache

from config import EmbeddingSettings, jina_embedding_model, load_environment
from abc import ABC, abstractmethod
from typing import List

from provider_privacy import ProviderPolicyError, ProviderRequestError, provider_http_client, require_provider

logger = logging.getLogger(__name__)

class EmbeddingError(Exception): pass
class EmbeddingQuotaError(EmbeddingError): pass
class EmbeddingConfigurationError(EmbeddingError): pass


def resolve_embedding(settings: EmbeddingSettings | None = None) -> tuple[str, str]:
    settings = settings or standalone_clients().settings
    try:
        destination, _ = require_provider("embedding", settings.provider)
    except ProviderPolicyError:
        raise EmbeddingConfigurationError(
            "Embeddings are unavailable. Ask your administrator to check provider approval and configuration."
        ) from None
    model = jina_embedding_model()
    if not model.strip():
        raise EmbeddingConfigurationError("The embedding model is unavailable. Contact your administrator.")
    return destination.endpoint, model

class EmbeddingProvider(ABC):
    dimensions: int = 768
    @abstractmethod
    async def embed_query(self, text: str) -> List[float]:
        pass

    @abstractmethod
    async def embed_documents(self, texts: List[str]) -> List[List[float]]:
        pass

    async def close(self):
        pass

    def validate_embedding(self, emb: List[float]):
        if not isinstance(emb, list) or not emb:
            raise EmbeddingError("Embedding must be a non-empty list.")
        if len(emb) != self.dimensions:
            raise EmbeddingError(f"Embedding dimension mismatch. Expected {self.dimensions}, got {len(emb)}")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in emb):
            raise EmbeddingError("Embedding must contain numeric values.")
        if not all(math.isfinite(x) for x in emb):
            raise EmbeddingError("Embedding contains invalid numeric values (NaN/Inf).")

class JinaQuotaGovernor:
    def __init__(self, safe_tpm: int, safe_rpm: int):
        self.safe_tpm = safe_tpm
        self.safe_rpm = safe_rpm
        self.history = []
        self.lock = asyncio.Lock()

    def _clean(self, now: float):
        cutoff = now - 60.0
        self.history = [h for h in self.history if h['time'] > cutoff]

    async def acquire(self, tokens: int):
        if tokens > self.safe_tpm:
            raise EmbeddingQuotaError(f"Request token estimation ({tokens}) exceeds safe TPM ceiling ({self.safe_tpm}).")

        while True:
            wait_time = 0.0
            async with self.lock:
                now = time.time()
                self._clean(now)
                current_tokens = sum(h['tokens'] for h in self.history)
                current_reqs = len(self.history)

                if current_reqs < self.safe_rpm and (current_tokens + tokens) <= self.safe_tpm:
                    self.history.append({'time': now, 'tokens': tokens})
                    return

                if current_reqs >= self.safe_rpm:
                    wait_time = max(0.1, self.history[0]['time'] + 60.0 - now)
                else:
                    needed = (current_tokens + tokens) - self.safe_tpm
                    freed = 0
                    wait_time = 0.1
                    for h in self.history:
                        freed += h['tokens']
                        if freed >= needed:
                            wait_time = max(0.1, h['time'] + 60.0 - now)
                            break

            if wait_time > 0:
                await asyncio.sleep(wait_time)

    async def record_actual(self, estimated: int, actual: int):
        if actual > estimated:
            async with self.lock:
                now = time.time()
                self.history.append({'time': now, 'tokens': actual - estimated})

class JinaEmbeddingProvider(EmbeddingProvider):
    def __init__(self, settings: EmbeddingSettings | None = None):
        self.settings = settings or standalone_clients().settings
        _, self.model_id = resolve_embedding(self.settings)
        self._client = None
        self.provider_id = "jina"
        self.dimensions = self.settings.dimensions

        self.quota_governor = JinaQuotaGovernor(self.settings.safe_tpm, self.settings.safe_rpm)
        self.concurrency_semaphore = asyncio.Semaphore(self.settings.max_concurrency)

    def estimate_tokens(self, texts: List[str]) -> int:
        total_chars = sum(len(t) for t in texts)
        base_estimate = total_chars / 4.0
        return int(base_estimate * (1.0 + self.settings.token_safety_margin))

    @property
    def client(self) -> httpx.AsyncClient:
        # Lazy initialization ensures client binds to the correct running event loop
        if self._client is None or self._client.is_closed:
            self._client = provider_http_client("embedding", "jina", timeout=30.0)
        return self._client


    async def close(self):
        if self._client is not None:
            if not self._client.is_closed:
                await self._client.aclose()
            self._client = None

    async def _post_with_retry(self, payload: dict, estimated_tokens: int) -> dict:
        url, _ = resolve_embedding(self.settings)
        for attempt in range(self.settings.max_retries):
            # Quota gate on every attempt
            await self.quota_governor.acquire(estimated_tokens)

            # Concurrency acquired ONLY during the HTTP request
            try:
                async with self.concurrency_semaphore:
                    resp = await self.client.post(url, json=payload)
            except ProviderPolicyError:
                raise EmbeddingConfigurationError("Embeddings are unavailable. Contact your administrator.") from None
            except ProviderRequestError:
                raise EmbeddingError("The embedding provider returned an unexpected redirect.") from None
            except httpx.RequestError:
                if attempt < self.settings.max_retries - 1:
                    wait_time = (2 ** attempt) + random.uniform(0, 1)
                    logger.warning("Embedding provider connection failed. Retrying in %.2f seconds.", wait_time)
                    await asyncio.sleep(wait_time)
                    continue
                raise EmbeddingError("Network failure connecting to the embedding provider.") from None

            # Semaphore is now safely released

            if resp.status_code in (401, 403):
                raise EmbeddingConfigurationError(f"Jina API authentication failed: {resp.status_code}")
            if resp.status_code in (400, 422):
                raise EmbeddingError("The embedding provider rejected the request.")
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    wait_time = int(retry_after)
                else:
                    wait_time = (2 ** attempt) + random.uniform(0, 1)
                if attempt < self.settings.max_retries - 1:
                    logger.warning(f"Jina 429 Rate Limit. Retrying in {wait_time:.2f}s...")
                    await asyncio.sleep(wait_time) # Safe backoff outside semaphore
                    continue
                raise EmbeddingQuotaError("Embedding provider quota is exhausted.")
            if resp.status_code >= 500:
                if attempt < self.settings.max_retries - 1:
                    wait_time = (2 ** attempt) + random.uniform(0, 1)
                    await asyncio.sleep(wait_time) # Safe backoff outside semaphore
                    continue
                raise EmbeddingError(f"Jina API server error: {resp.status_code}")

            if resp.status_code != 200:
                raise EmbeddingError("The embedding provider returned an unexpected status.")
            try:
                data = resp.json()
            except ValueError:
                raise EmbeddingError("The embedding provider returned an invalid response.") from None
            if not isinstance(data, dict):
                raise EmbeddingError("The embedding provider returned an invalid response.")

            usage = data.get("usage", {})
            actual_tokens = usage.get("total_tokens")
            if actual_tokens and isinstance(actual_tokens, int):
                # Only add positive differences. This accurately reflects conservative tracking.
                await self.quota_governor.record_actual(estimated_tokens, actual_tokens)

            return data

        raise EmbeddingQuotaError("Jina API failed after max retries.")

    async def embed_query(self, text: str) -> List[float]:
        if not text or not text.strip():
            raise EmbeddingError("Cannot embed empty text.")

        estimated_tokens = self.estimate_tokens([text])
        if estimated_tokens > self.quota_governor.safe_tpm:
            raise EmbeddingQuotaError(f"Query exceeds the safe TPM ceiling ({estimated_tokens} > {self.quota_governor.safe_tpm}).")

        payload = {
            "model": self.model_id,
            "dimensions": self.dimensions,
            "task": "retrieval.query",
            "input": text
        }

        data = await self._post_with_retry(payload, estimated_tokens)

        embs = data.get("data", [])
        if not embs or len(embs) != 1:
            raise EmbeddingError("Expected exactly one embedding from Jina API.")

        vec = embs[0].get("embedding")
        self.validate_embedding(vec)

        # Verify valid numerics specifically for NaN/Inf

        return vec

    async def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []

        sub_batches = []
        current_batch = []
        current_tokens = 0

        for text in texts:
            est = self.estimate_tokens([text])
            if est > self.quota_governor.safe_tpm:
                raise EmbeddingQuotaError(f"A single document chunk exceeds the safe TPM ceiling ({est} > {self.quota_governor.safe_tpm}).")

            if current_tokens + est > self.quota_governor.safe_tpm or len(current_batch) >= self.settings.batch_size:
                sub_batches.append(current_batch)
                current_batch = [text]
                current_tokens = est
            else:
                current_batch.append(text)
                current_tokens += est

        if current_batch:
            sub_batches.append(current_batch)

        result = [None] * len(texts)
        global_idx_offset = 0

        for batch in sub_batches:
            estimated_tokens = self.estimate_tokens(batch)
            payload = {
                "model": self.model_id,
                "dimensions": self.dimensions,
                "task": "retrieval.passage",
                "input": batch
            }

            data = await self._post_with_retry(payload, estimated_tokens)

            embs = data.get("data", [])
            if len(embs) != len(batch):
                raise EmbeddingError(f"Batch response count mismatch. Expected {len(batch)}, got {len(embs)}")

            for item in embs:
                idx = item.get("index")
                if idx is None or not isinstance(idx, int) or idx < 0 or idx >= len(batch):
                    raise EmbeddingError("Invalid or out-of-bounds response index from Jina API.")

                global_idx = global_idx_offset + idx
                if result[global_idx] is not None:
                    raise EmbeddingError(f"Duplicate response index from Jina API: {idx}")

                vec = item.get("embedding")
                self.validate_embedding(vec)

                result[global_idx] = vec

            global_idx_offset += len(batch)

        if any(v is None for v in result):
            raise EmbeddingError("Missing embeddings in batch response.")

        return result

class EmbeddingClients:
    """Own the lazily created Jina client and its quota governor."""

    def __init__(self, settings: EmbeddingSettings):
        if (min(settings.safe_tpm, settings.safe_rpm, settings.max_concurrency, settings.max_retries) <= 0
                or settings.token_safety_margin < 0):
            raise EmbeddingConfigurationError("Invalid quota configuration for Jina.")
        self.settings = settings
        self.provider = None

    def resolve_embedding(self) -> tuple[str, str]:
        return resolve_embedding(self.settings)

    def get_embedding_provider(self) -> EmbeddingProvider:
        self.resolve_embedding()
        if self.provider is None:
            self.provider = JinaEmbeddingProvider(self.settings)
        return self.provider

    async def close(self):
        if self.provider is not None:
            await self.provider.close()
            self.provider = None


@lru_cache(maxsize=1)
def standalone_clients() -> EmbeddingClients:
    load_environment()
    return EmbeddingClients(EmbeddingSettings.from_env())


def get_embedding_provider() -> EmbeddingProvider:
    return standalone_clients().get_embedding_provider()


async def close_embedding_provider():
    await standalone_clients().close()
