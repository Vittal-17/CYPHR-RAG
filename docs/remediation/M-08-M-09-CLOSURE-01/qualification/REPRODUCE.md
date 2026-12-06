# Reproduce local qualification

Use the frozen workspace, local CachyOS, the installed dependencies and disposable test databases. Use the MongoDB and Atlas Local fixtures on loopback ports 27028 and 27029, both MongoDB 7.0.48 here, and set `ttlMonitorSleepSecs=1` on the plain test instance. For port 27031, follow the documented strict-role replica-set procedure using the cached Atlas Local image and synthetic keys. Its default MongoDB runner uses transition-to-auth and is unsuitable for the role-denial checks. Start only the disposable fixtures and stop them when the checks finish. [Strict fixture procedure](../../M-09P/BETA-READY-01/R1/REPORT.md#reproduce-the-authorization-test)

Run the following from the repository root with Bash. The local wrapper reuses the previous loopback-only Python audit guard and recognizes the ASCII byte-form host used by the HTTP client. It restricts sockets to loopback.

```bash
repo=$PWD
py=/home/vittal/Projects/CYPHR-RAG/ragenv/bin/python
out=$(mktemp -d /tmp/cyphr-qualification.XXXXXXXX)
prior_guard=/tmp/cyphr-closure-r2b-2dec/run_local.py
sed '/^def allow(address):$/a\    if isinstance(address, bytes):\n        address = address.decode("ascii")' \
    "$prior_guard" > "$out/run_local.py"
guard=$out/run_local.py
local_run() {
    env -i PATH="$PATH" HOME="$HOME" LANG=C.UTF-8 PYTHON_DOTENV_DISABLED=1 \
        "$@"
}
cd "$repo/backend"
```

## Backend, migration, publication and legacy

```bash
local_run env CYPHR_TEST_BETA_AUTH_ATLAS=1 \
    M03_ATLAS_LOCAL_URI='mongodb://127.0.0.1:27029/?directConnection=true' \
    "$py" "$guard" pytest tests -q -rA > "$out/backend-full.log" 2>&1

local_run env ENVIRONMENT=development MONGODB_URI=mongodb://127.0.0.1:27028/ci_test_db \
    MONGODB_DB_NAME=ci_test_db MONGODB_COLLECTION_NAME=documents \
    JWT_SECRET_KEY=ci-test-jwt-secret-key-at-least-32-chars-long JWT_ALGORITHM=HS256 \
    FRONTEND_URL=http://localhost:5173 BACKEND_URL=http://localhost:8000 \
    GOOGLE_CLIENT_ID=mock-google-client-id GOOGLE_CLIENT_SECRET=mock-google-client-secret \
    GITHUB_CLIENT_ID=mock-github-client-id GITHUB_CLIENT_SECRET=mock-github-client-secret \
    JINA_API_KEY=mock-jina-api-key EMBEDDING_PROVIDER=jina JINA_EMBEDDING_MODEL=jina-embeddings-v3 \
    EMBEDDING_DIMENSIONS=768 GEMINI_API_KEY=mock-gemini-api-key GROQ_API_KEY=mock-groq-api-key \
    LLM_GEMINI_ENABLED=true LLM_GROQ_ENABLED=true PROVIDER_PRIVACY_APPROVALS=gemini,groq,jina \
    MAX_PDF_SIZE_MB=25 MAX_PDF_PAGES=200 MAX_CHUNKS_PER_DOCUMENT=5000 \
    "$py" "$guard" unittest verify_security.py > "$out/legacy-full.log" 2>&1

local_run "$py" "$guard" tests.evals.m08_chunking --json "$out/chunking-scorecard.json"
cmp "$out/chunking-scorecard.json" "$repo/docs/remediation/M-08/chunking-scorecard.json"
```

The unfiltered backend command includes historical fingerprint-locked research. To reproduce the archival M-08 check, apply `M-09R2-A/M-09R2-A-cumulative.patch` to a local archive of HEAD and supply the exact 26 protected files at their recorded paths. The retrieval SHA is `f4a6ebd04c83a7efdaf899799ffd1ddcb157bede9a495e0575dd628c23c2d722`. In that source run the same guarded pytest command with `M03_ATLAS_LOCAL_URI` and paths for `test_m08r2a_atlas_replay.py`, `test_m08r2a_full_study.py`, `test_m08r2a_model_dev.py`, `test_m08r2a_model_wire.py` and `test_m08r2a_preflight.py`. For R2-B, run guarded `pytest tests/test_m09r2b_paired.py -q` from the original sealed study source, recoverable via the recorded patch bridge. The local copy used for this receipt is `/tmp/cyphr-closure-r2b-2dec/started/backend`. Existing study tests use mock transport and the original manifests. [Patch chain](../current-candidate/INTEGRITY.json)

## Frozen evaluation

```bash
cd "$repo/backend"
for variant in m09 m09r2b; do
    for engine in offline atlas; do
        dir="$out/$variant-$engine"
        mkdir "$dir"
        local_run "$py" "$guard" "tests.evals.$variant" --mode "$engine" --out "$dir"
        printf '%s %s exited %s\n' "$variant" "$engine" "$?"
    done
done
```

`m09` is the binding CI fixture command. `m09r2b` is the existing evidence-first fixture adapter around the same scorer and frozen comparator. Save all four exit codes and both protocols per invocation. Compare deterministic hashes separately from full-file hashes, which include run metadata. [Prior evidence-first receipts](../focused-remediation/VERIFICATION.json)

## Frontend and Chromium

```bash
mkdir "$out/frontend-copy"
git -C "$repo" archive HEAD frontend | tar -x -C "$out/frontend-copy"
ln -s "$repo/frontend/node_modules" "$out/frontend-copy/frontend/node_modules"
cd "$out/frontend-copy/frontend"
npm --offline run lint
npm --offline run test:coverage -- --maxWorkers=4 --minWorkers=1
npm --offline run build
VITE_API_BASE_URL=https://api.beta.cyphr.cfd npm --offline run build -- --outDir beta-dist

cd "$repo/backend"
for flow in m04 m05 m08 m09p; do
    local_run "$py" "$guard" "tests.e2e_browser.run_${flow}_chromium"
    printf '%s exited %s\n' "$flow" "$?"
done
```

The beta URL is compiled into the second bundle. The builds make no API calls. The Chromium flows use the existing private origins and provider mocks. The local container smoke used `cyphr-beta-api:depsec01-r1-final-amd64` at image ID `sha256:417b7de958ba3a6c5784ad4d7da2cfe11e1fae7d8c2c7d7a55b0e4101b91ecc8` with `--pull=never --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges`. Bind-mount only current `backend/app` and the eight runtime Python files listed in the beta Dockerfile into `/app`, read-only, using a clean temporary folder. Import `main` and `EvidenceFirstAnswers`, confirm UID 10001, then require `Settings.from_env().validate_startup()` to fail with missing deployment configuration.

## Context byte boundaries

From `backend/` use the existing evidence-first fixture to measure the two message contents after the normal assembly path. The fixture supplies synthetic evidence and a mock completion. The output measures UTF-8 bytes.

```bash
local_run "$py" - <<'PY'
import asyncio
from app.api.schemas import ChatRequest
from app.domains.retrieval import byte_size
from tests.test_m09r2b_generation import generate

prefix = "How long is the purge? "
history = [{"role": "user", "content": f"Tan pressure sensor check {i} " + '雪"' * 155}
           for i in range(10)]

async def main():
    for character, length in [("a", 16000), ('"', 16000), ("雪", 12000), ("雪", 16000)]:
        question = ChatRequest(message=prefix + character * (length - len(prefix))).message
        result, calls, embedding_queries = await generate(question, ("log",), history)
        content = [sum(byte_size(message["content"]) for message in messages) for messages, _ in calls]
        print(character, length, content, result.abstention_reason, len(embedding_queries))

asyncio.run(main())
PY
```

## Review custody

```bash
cd "$repo"
local_run "$py" -m unittest discover \
    -s docs/remediation/M-08-M-09-JV/acceptance-v1.1/tools -p test_review_workflow.py -v
git diff --check
git diff --cached --quiet
```

The custody test suite exercises tooling. Any actual rating or release requires assigned reviewers and the existing V1.1 custody sequence. [Owner handoff](REVIEW-HANDOFF.md) · [Integrated verification receipt](VERIFICATION.json)
