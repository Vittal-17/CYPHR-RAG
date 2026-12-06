# 10 — Infrastructure, Deployment, CI/CD, Observability, and Disaster Recovery (`DEVOPS-01`, `CICD-01`, `OBS-01`, `DR-01`)

## 1. Docker & Compose Review (`DEVOPS-01`, `SEC-004`, `OPS-001`)

| Component | Current Configuration | Verified Deficiencies |
|---|---|---|
| [backend/Dockerfile](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/Dockerfile) | `python:3.12-slim`, single stage, `pip install -r requirements.txt`, root user, `CMD [..., "--forwarded-allow-ips", "*"]` | Hardcodes wildcard `--forwarded-allow-ips *` (`SEC-004`); runs as `root`; no `HEALTHCHECK`; unpinned `requirements.txt` installs `pytest` in prod (`OPS-001`) |
| [frontend/Dockerfile](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/frontend/Dockerfile) | Multi-stage `node:22-alpine` -> `caddy:2-alpine` | Runs Caddy as `root` (or default image user without drop); no `HEALTHCHECK`; build-time `VITE_GOOGLE_CLIENT_ID` unused |
| [docker-compose.yml](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/docker-compose.yml) | `backend` + `frontend` (`80:80`), `depends_on: [backend]` | Exposes plaintext `:80`; no `condition: service_healthy`; no `mem_limit`/`cpus`; no `cap_drop: [ALL]` / `no-new-privileges`; no local Atlas profile |
| [backend/Procfile](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/Procfile) | `uvicorn main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}"` | Safe default proxy allowlist, unlike `Dockerfile` |

---

## 2. Reverse Proxy & Header Parity (`Caddyfile` vs. `vercel.json`) (`SEC-008`, `OPS-001`)

- **[frontend/Caddyfile](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/frontend/Caddyfile):**
  - Proxies `/api/*`, `/chat`, `/upload`, `/health` to `backend:8000` and serves SPA via `try_files {path} /index.html`.
  - **Missing `/privacy` and `/privacy-policy` rewrites:** Navigating to `/privacy` on Docker/Caddy serves `index.html` instead of `/privacy.html`.
  - **Missing all security headers:** No `Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`, or `Referrer-Policy` on static responses (enabling Markdown external image data exfiltration under `SEC-008`).
  - **Missing `request_body` size ceiling** and streaming proxy settings (`flush_interval -1` needed once SSE streaming is introduced).
- **[frontend/vercel.json](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/frontend/vercel.json):**
  - Includes `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, and `/privacy` rewrites, **but** allows `script-src 'unsafe-inline'` (due to inline theme script in `index.html:17-35`) and `connect-src https://*.onrender.com` wildcard.

---

## 3. CI/CD & Supply Chain Security (`CICD-01`, `OPS-001`)

Verified against [.github/workflows/ci.yml](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/.github/workflows/ci.yml) and advisory checks on **2026-11-25**:
- **CI Strengths:** `permissions: contents: read`, `concurrency` cancellation on PRs, strict ESLint (`--max-warnings 0`), Vitest coverage, Vite build, Python unittest, and Docker build validation (`push: false`).
- **CI & Supply Chain Gaps:**
  1. Actions use mutable version tags (`actions/checkout@v4`, `setup-node@v4`, `setup-python@v5`, `upload-artifact@v4`, `setup-buildx-action@v3`, `build-push-action@v5`) rather than immutable commit SHAs.
  2. No Python linting (`ruff`), static typing (`mypy`/`pyright`), or SCA (`pip-audit`, `npm audit --omit=dev`).
  3. `backend/requirements.txt` lacks pinned versions/hashes (`pypdf 6.16.2` behind CVE-2026-119206 fix `>=6.21.3`; `PyJWT 2.13.0` behind CVE-2026-102268 fix `>=2.14.0`; `passlib` unmaintained/unused).
  4. `npm audit --omit=dev` (2026-11-25) reports 1 High vulnerability (`follow-redirects` 1.16.0–1.16.1 via `axios`, `GHSA-q3jh-wrc6-jgq8`, `GHSA-8r9p-f939-6h3c`, `GHSA-mrwp-f3q8-3g9p`); full `npm audit` reports 13 vulnerabilities (3 Critical in dev tooling `vitest`/`@vitest/coverage-v8`/`tinypool`).
  5. No SBOM generation, commit-SHA image tagging, digest pinning, or rollback verification workflow.

---

## 4. Observability (`OBS-01`)

- **Current Gaps (`OBS-001`):**
  - Plain-text logging (`main.py:26`) with zero `request_id` correlation across `Query -> Retrieval -> Context -> LLM -> Citation -> Response`.
  - Raw user query text logged at `INFO` (`services.py:284`).
  - Zero retrieval score distribution logging, stage latencies (`extract_ms`, `embed_ms`, `search_ms`, `llm_ms`), or `response.usage` token/cost accounting.
  - `/health` (`main.py:125`) returns static `{"status": "ok"}` without checking MongoDB readiness (`/ready`).
- **Lightweight Personal-Scale Solution:** Python `contextvars` correlation middleware + JSON logger + per-turn non-PII metrics logged & optionally stored on chat message metadata (no Prometheus/Grafana/Datadog required).

---

## 5. Disaster Recovery & Portability (`DR-01`)

- **Unverified / Missing:**
  - Zero MongoDB backup or restore scripts (`mongodump` / Atlas snapshot verification).
  - Zero `vector_index` JSON schema or bootstrap/re-index script (`DATA-002`).
  - No re-embedding CLI when changing `JINA_EMBEDDING_MODEL` or `EMBEDDING_DIMENSIONS` (`EMB-001`), and raw PDFs are discarded after ingestion.
  - No user data export (`GET /api/export`) or self-service account erasure (`DELETE /api/account`), despite `privacy.html:188` promising 48-hour erasure upon email request.
- **Target RTO / RPO (Personal VPS + Atlas):** With daily automated compressed `mongodump` to encrypted off-host storage + reproducible Docker images + `vector_index.json` + chunk re-embedding script, CYPHR can achieve **RPO <= 24h, RTO <= 30m** on a fresh 2 vCPU / 4 GB VPS.
