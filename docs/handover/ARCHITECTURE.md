# Architecture and trust boundaries

## Request and storage flow

The client is React 18 with Vite and Tailwind. FastAPI routes requests through modular API routers into domains for identity, knowledge bases, ingestion, document registry, retrieval, conversations, and chat answers. Shared lifecycle, settings, persistence, security, embeddings, and provider code supports those domains. MongoDB stores account/session, KB, document, and conversation records. Atlas Vector Search is the managed vector backend; an offline adapter is used for synthetic tests.

Ingestion extracts PDF text and page spans, chunks text, embeds each chunk, and records tenant/KB/document identity, provider/model/dimension provenance, readiness, and publication attempt. Retrieval must filter by user, KB, optional document, and published READY state before ranking. Answer generation receives bounded retrieved evidence and history. A structured response validator rejects malformed output and the citation resolver maps returned evidence handles to server-owned source records.

## Trust boundaries

- User identity and session scope come from server-validated authentication and authorization, not request text.
- The requested KB and optional document scope are checked on the server before vector search and again on retrieved rows.
- Filenames, document contents, questions, and conversation history are untrusted data. Keep them out of trusted system instructions.
- A citation is valid only if the server can resolve the reference to evidence in the current authorized request. An answer's citation validity does not itself prove semantic entailment.
- Provider identifiers and model aliases do not establish exact model revision or qualification.
- Local offline fixtures are synthetic and do not establish managed Atlas behavior or hosted provider quality.

## Provider and retrieval inventory

The committed registry includes Gemini 2.5 Flash, Gemini 3.5 Flash-Lite, Groq openai/gpt-oss-120b, Jina embeddings v3 at 768 dimensions, and a restricted FreeLLM alias. Settings control availability. The main retrieval path uses dense vector search. BM25/RRF and diversity variants have been research/evaluation lanes, not accepted production behavior. The committed checkpoint has no qualified arithmetic-computation subsystem.

For source files and SHA-256 values, see [FROZEN-SUBSYSTEMS.json](FROZEN-SUBSYSTEMS.json). The broad audit inventory and target architecture are under [docs/audit](../audit/).

## Operational constraints

Keep provider calls behind existing abstractions, preserve timeout/quota/privacy boundaries, and keep synthetic evaluation offline. Do not read or copy secret values. The user authorized this closeout and local documentation commit only; no push, deploy, external message, hosted inference, or new external data access.
