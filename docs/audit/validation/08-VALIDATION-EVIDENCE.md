# 08 — Independent Validation Evidence Log

All checks below were executed on **2026-11-25** at commit `8295d4e3a6bb671e3664d80ae24fd9ad33214fa9` without modifying tracked source files, reading `.env` secrets, or contacting external/production services.

---

## 1. Checks Executed & Observed Results

| Check | Command | Exit | Observed Output |
|---|---|---:|---|
| Git state & commit | `git status -sb && git rev-parse HEAD` | 0 | Branch `feat/enterprise-security-dual-auth`; SHA `8295d4e3a6bb671e3664d80ae24fd9ad33214fa9`; 0 modified tracked files |
| Tracked file count | `git ls-files \| wc -l` | 0 | **70** tracked files (vs 72 claimed in `coverage.json`) |
| Frontend ESLint | `cd frontend && npm run lint` | 0 | `0 errors, 0 warnings` (`--max-warnings 0`) |
| Frontend Vitest | `cd frontend && npx vitest run` | 0 | `8` test files passed, **86 tests passed** in `2.99s` |
| Frontend Vite Build | `cd frontend && npx vite build --outDir /tmp/cyphr-verify-dist` | 0 | `1695 modules transformed`; JS `453.47 kB` (`143.08 kB` gz), CSS `57.34 kB` (`10.27 kB` gz); temp dir cleaned |
| Backend Python syntax | `python3 -m py_compile backend/*.py` | 0 | `PY_COMPILE_OK` |
| Scorecard & JSON math | Python verification against `findings.json` & `12-ENTERPRISE-READINESS-SCORECARD.md` | 0 | Weights sum `1.0`; weighted score `3.83`; 34 unique IDs; 25 unique domains; 67 `inspected_files` in `coverage.json` |
| `VERCEL_ORIGIN_REGEX` probe | Python `re.compile` match on `https://cyphr-rag-evil.vercel.app` | 0 | Returned `True` |
| `JinaEmbeddingProvider` AST check | Python `ast.parse("backend/embeddings.py")` | 0 | `JinaEmbeddingProvider` defined twice at lines `[100, 211]` |
| `validate_embedding` bool check | `isinstance(True, (int, float))` | 0 | Returned `True` |
| `detect_section_header` probe | Python probe on `HTTP 500`, `API KEY`, `Q1 2025`, `US-CERT`, `NOTE 1` | 0 | All 5 matched as section headers |
| `splitSources` probe | `node -e` importing `frontend/src/lib/citations.js` | 0 | Stripped prose `### Sources\n- **Primary Literature**...` into `sources` chips with `page: null` |

---

## 2. Blocked / Unverified Checks & Environmental Limitations

1. **`backend/verify_security.py` (178 tests):** Not re-executed because `/home/vittal/Projects/CYPHR-RAG/ragenv` is not present inside the sandboxed workspace (`python3` in `/usr/bin/python3` lacks `fastapi`, `motor`, `pypdf`, `bcrypt`, `PyJWT`, etc.).
2. **`npm audit` & Python CVE lookups:** Not re-executed because network egress is disabled in the sandbox.
3. **Live MongoDB Atlas `$vectorSearch` & deployed index check:** Not executed (no local Atlas instance; production cluster untouched).
4. **Live Jina AI, LLM provider, and OAuth provider calls:** Not executed (forbidden without approval).
5. **Docker container builds (`Dockerfile`s):** Not executed inside the sandbox.
