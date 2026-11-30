from functools import lru_cache

from config import LLMSettings, load_environment
from pydantic import BaseModel

from provider_privacy import (
    DESTINATIONS, ProviderPolicyError, ProviderRequestError, ProviderSelectionError,
    provider_http_client, require_provider,
)
from openai import AsyncOpenAI, AsyncStream, DEFAULT_TIMEOUT

FREELLM_PROVIDER = "freellm"
FREELLM_MODEL = "free-ai"


class ModelDefinition(BaseModel):
    id: str
    name: str

class ProviderDefinition(BaseModel):
    id: str
    name: str
    enabled: bool
    base_url: str
    models: list[ModelDefinition]
    default_model: str | None = None

def _build_registry(settings: LLMSettings) -> dict[str, ProviderDefinition]:
    return {
        "gemini": ProviderDefinition(
            id="gemini",
            name="Gemini",
            enabled=settings.gemini_enabled,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            default_model="gemini-2.5-flash",
            models=[
                ModelDefinition(id="gemini-2.5-flash", name="Gemini 2.5 Flash"),
                ModelDefinition(id="gemini-3.5-flash-lite", name="Gemini 3.5 Flash-Lite"),
            ]
        ),
        FREELLM_PROVIDER: ProviderDefinition(
            id=FREELLM_PROVIDER,
            name="FreeLLM",
            enabled=settings.freellm_enabled,
            base_url=DESTINATIONS[FREELLM_PROVIDER].endpoint.removesuffix("chat/completions"),
            default_model=FREELLM_MODEL,
            models=[ModelDefinition(id=FREELLM_MODEL, name="Free AI")],
        ),
        "groq": ProviderDefinition(
            id="groq",
            name="Groq",
            enabled=settings.groq_enabled,
            base_url="https://api.groq.com/openai/v1/",
            default_model="openai/gpt-oss-120b",
            models=[
                ModelDefinition(id="openai/gpt-oss-120b", name="GPT-OSS 120B"),
                ModelDefinition(id="openai/gpt-oss-20b", name="GPT-OSS 20B"),
            ]
        ),
    }

TITLE_PROVIDER = "groq"
TITLE_MODEL = "openai/gpt-oss-20b"






_COMPLETION_ERROR = "The model provider request failed. Try again or choose another available model."


class _PrivateCompletionStream:
    """Keep stream errors safe after the SDK returns the response headers."""

    def __init__(self, stream: AsyncStream):
        self._stream = stream

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await anext(self._stream)
        except StopAsyncIteration:
            raise
        except Exception:
            raise ProviderRequestError(_COMPLETION_ERROR) from None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        try:
            await self._stream.close()
        except Exception:
            raise ProviderRequestError(_COMPLETION_ERROR) from None


async def create_completion(client: AsyncOpenAI, **kwargs):
    try:
        response = await client.chat.completions.create(**kwargs)
    except Exception:
        # SDK exceptions can contain upstream bodies, headers and request URLs.
        raise ProviderRequestError(_COMPLETION_ERROR) from None
    return _PrivateCompletionStream(response) if kwargs.get("stream") is True else response


class ProviderClients:
    """Validate model selection and own the cached OpenAI-compatible clients."""

    def __init__(self, settings: LLMSettings):
        self.registry = _build_registry(settings)
        self.default_provider = settings.default_provider
        self.default_model = settings.default_model
        self.client_cache = {}

    def resolve_provider(self, provider_id: str | None = None, model_id: str | None = None, *, beta=False) -> tuple[str, str]:
        if provider_id is None and model_id is not None:
            raise ProviderSelectionError("Select a provider together with the model.")

        use_defaults = provider_id is None
        if use_defaults:
            provider_id, model_id = self.default_provider, self.default_model

        if (provider_id == FREELLM_PROVIDER) != beta:
            raise ProviderPolicyError("This provider is unavailable in this workspace.")

        try:
            destination, _ = require_provider("llm", provider_id)
        except ProviderSelectionError:
            if use_defaults:
                raise ProviderPolicyError("The default provider is unavailable. Select an available model or contact your administrator.") from None
            raise
        provider = self.registry.get(provider_id)
        if provider is None or destination.endpoint != f"{provider.base_url}chat/completions":
            raise ProviderPolicyError("Provider destination is blocked. Contact your administrator.")
        if not provider.enabled:
            raise ProviderPolicyError("This provider is currently disabled. Select an available model.")

        if model_id is None:
            model_id = provider.default_model
        if not any(model.id == model_id for model in provider.models):
            if use_defaults:
                raise ProviderPolicyError("The default model is unavailable. Select an available model or contact your administrator.")
            raise ProviderSelectionError("This model is not supported by the selected provider. Select an available model.")
        return provider_id, model_id

    def get_provider_client(self, provider_id: str | None = None, model_id: str | None = None) -> tuple[AsyncOpenAI, str, str]:
        """Resolve the selection before creating or returning a cached client."""
        provider_id, model_id = self.resolve_provider(provider_id, model_id)
        if provider_id not in self.client_cache:
            self.client_cache[provider_id] = AsyncOpenAI(
                api_key="set-by-provider-transport",
                base_url=DESTINATIONS[provider_id].endpoint.removesuffix("chat/completions"),
                http_client=provider_http_client("llm", provider_id, timeout=DEFAULT_TIMEOUT),
                max_retries=0,
            )
        return self.client_cache[provider_id], provider_id, model_id

    def get_public_provider_catalog(self, *, beta=False) -> dict:
        providers = []
        for provider_id, provider in self.registry.items():
            try:
                self.resolve_provider(provider_id, beta=beta)
            except ProviderPolicyError:
                continue
            providers.append({
                "id": provider_id,
                "name": provider.name,
                "models": [{"id": model.id, "name": model.name} for model in provider.models],
            })
        try:
            default_provider, default_model = self.resolve_provider(FREELLM_PROVIDER if beta else None, beta=beta)
        except ProviderPolicyError:
            default_provider = default_model = None
        return {"providers": providers, "default_provider": default_provider, "default_model": default_model}

    async def close_provider_clients(self):
        for client in self.client_cache.values():
            await client.close()
        self.client_cache.clear()

    def get_default_provider_and_model(self):
        return self.default_provider, self.default_model



@lru_cache(maxsize=1)
def standalone_clients() -> ProviderClients:
    load_environment()
    return ProviderClients(LLMSettings.from_env())


def resolve_provider(provider_id: str | None = None, model_id: str | None = None) -> tuple[str, str]:
    return standalone_clients().resolve_provider(provider_id, model_id)


def get_provider_client(provider_id: str | None = None, model_id: str | None = None) -> tuple[AsyncOpenAI, str, str]:
    return standalone_clients().get_provider_client(provider_id, model_id)


def get_public_provider_catalog() -> dict:
    return standalone_clients().get_public_provider_catalog()


async def close_provider_clients():
    await standalone_clients().close_provider_clients()


def get_default_provider_and_model():
    return standalone_clients().get_default_provider_and_model()
