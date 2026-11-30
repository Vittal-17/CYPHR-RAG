"""Server-side approval and transport policy for inference and embeddings."""

from config import provider_approvals, provider_credential

import logging
from dataclasses import dataclass
from types import MappingProxyType

import httpx

logger = logging.getLogger(__name__)
_TRANSPORT_LOGGERS = frozenset({"openai", "httpx", "httpcore", "httpx2", "httpcore2"})


def _protect_dependency_diagnostics():
    # Parent logger filters do not cover child loggers that emit their own
    # records. Strip opaque diagnostics before any handler sees them.
    previous_factory = logging.getLogRecordFactory()
    if getattr(previous_factory, "_cyphr_provider_log_guard", False):
        return

    def private_record(name, level, pathname, lineno, msg, args, exc_info, func=None, sinfo=None, **kwargs):
        if name.partition(".")[0] in _TRANSPORT_LOGGERS:
            msg = "Provider dependency diagnostic details withheld."
            args = ()
            exc_info = sinfo = None
        return previous_factory(name, level, pathname, lineno, msg, args, exc_info, func, sinfo, **kwargs)

    private_record._cyphr_provider_log_guard = True
    logging.setLogRecordFactory(private_record)


_protect_dependency_diagnostics()


@dataclass(frozen=True)
class ProviderDestination:
    kind: str
    api_key_env: str | None
    endpoint: str


# Eligibility requires a code review of the provider, operation, endpoint and credential.
# A deployment must also explicitly approve each eligible provider.
DESTINATIONS = MappingProxyType({
    "gemini": ProviderDestination(
        "llm", "GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ),
    "groq": ProviderDestination(
        "llm", "GROQ_API_KEY", "https://api.groq.com/openai/v1/chat/completions"
    ),
    "freellm": ProviderDestination("llm", None, "https://api.apisfreellm.com/v1/chat/completions"),
    "jina": ProviderDestination("embedding", "JINA_API_KEY", "https://api.jina.ai/v1/embeddings"),
})
QUARANTINED_PROVIDERS = frozenset({"tokenforge", "conduit", "justworker", "tabitoken"})


class ProviderPolicyError(ValueError):
    """A safe error for a blocked or unavailable provider."""


class ProviderSelectionError(ProviderPolicyError):
    """The client can correct its selection using the approved catalog."""


class ProviderRequestError(Exception):
    """An upstream failure whose details should not leave the integration."""


def require_provider(kind: str, provider_id: str) -> tuple[ProviderDestination, str]:
    if provider_id in QUARANTINED_PROVIDERS:
        raise ProviderSelectionError("This provider is currently disabled by the privacy policy. Select an available model.")
    destination = DESTINATIONS.get(provider_id)
    if destination is None or destination.kind != kind:
        raise ProviderSelectionError("This provider is not supported. Select an available provider.")

    configured = provider_approvals()
    approvals = {item.strip() for item in configured.split(",")} if configured.strip() else set()
    if not approvals.issubset(DESTINATIONS):
        raise ProviderPolicyError("Provider approvals are invalid. Contact your administrator.")
    if provider_id not in approvals:
        raise ProviderPolicyError("This provider requires privacy approval. Contact your administrator or select an available model.")

    api_key = "free" if provider_id == "freellm" else provider_credential(destination.api_key_env)
    if not api_key or any(not 33 <= ord(char) <= 126 for char in api_key):
        raise ProviderPolicyError("Provider credentials are missing or invalid. Contact your administrator.")
    return destination, api_key


class _AdmittedTransport(httpx.AsyncBaseTransport):
    """Check a ticket after HTTPX request hooks, at transport handoff."""

    def __init__(self, before_send, on_response):
        self.transport = httpx.AsyncHTTPTransport(trust_env=False)
        self.before_send = before_send
        self.on_response = on_response

    async def handle_async_request(self, request):
        self.before_send()
        response = await self.transport.handle_async_request(request)
        if self.on_response is not None:
            self.on_response(response)
        return response

    async def aclose(self):
        await self.transport.aclose()


def provider_http_client(
    kind: str, provider_id: str, *, timeout: float | httpx.Timeout, before_send=None, on_response=None,
) -> httpx.AsyncClient:
    if provider_id == "freellm" and before_send is None:
        raise ProviderPolicyError("FreeLLM requires beta quota admission.")
    # Check the final SDK request on every attempt, including requests for streamed responses.
    # Project only the headers our integrations need. The SDK can inherit OpenAI headers
    # from the environment, and HTTPX can carry response cookies on later requests.
    async def authorize(request: httpx.Request):
        destination, api_key = require_provider(kind, provider_id)
        if request.method != "POST" or str(request.url) != destination.endpoint:
            logger.warning("Blocked outbound provider request by privacy policy.")
            raise ProviderPolicyError("Provider destination is blocked. Contact your administrator.")
        # HTTPCore trace callbacks receive raw request objects and response headers.
        request.extensions.pop("trace", None)
        request.headers = httpx.Headers({
            "Host": request.url.host,
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Content-Length": str(len(request.content)),
            "Accept": "application/json, text/event-stream" if kind == "llm" else "application/json",
        })

    async def reject_redirect(response: httpx.Response):
        logger.info("Provider response provider=%s operation=%s status=%d", provider_id, kind, response.status_code)
        if 300 <= response.status_code < 400:
            await response.aclose()
            raise ProviderRequestError("The provider returned an unexpected redirect.")

    return httpx.AsyncClient(
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
        transport=_AdmittedTransport(before_send, on_response) if before_send is not None else None,
        event_hooks={"request": [authorize], "response": [reject_redirect]},
    )
