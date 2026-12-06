# Reproduction and verification notes

## Environment

The documented qualification baseline is Python 3.12, with the historical qualification run using 3.12.16. This checkout's available environment reported Python 3.14.10 and pypdf 6.16.2, below the pypdf >=6.21.4 requirement noted by the packet. Node 26.14.0/npm 12.2.3 were present. Use the qualified project environment before treating results as equivalent.

The project documents local database ports 27028, 27029, and 27031. Atlas-mode M-09 requires the synthetic Atlas Local fixture on 127.0.0.1:27029. Current Docker access was denied by the sandbox, so this closeout did not start or inspect the live fixture. No secrets or provider credentials are required for offline replay.

## Start the local application

The repository README documents this developer setup. Create and activate a Python environment in backend, install backend/requirements.txt, then start the API:

    cd backend
    python -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
    uvicorn main:app --reload --host 127.0.0.1 --port 8000

In another terminal, install and start the frontend:

    cd frontend
    npm install
    npm run dev

The UI is documented at http://localhost:5173; the API runs at http://localhost:8000 and GET /health returns the service health response. The README's .env setup is required for local settings. Use local synthetic database settings and do not enable hosted providers for this handover. Starting the app does not start the Atlas Local fixture. The tracked root compose file builds the app services and maps the frontend to port 80; it does not provide the disposable Atlas fixture on 27029.

## Executed checks in this closeout

- Latest private component packet SHA256SUMS check: passed, 329 entries.
- Latest private packet verifier, python -B verify.py: passed. It confirmed byte-identical frames, computation-only and retained-full replays, no hosted calls, zero isolation violations, expected two absolute failures, and the reported floor checks.
- Dependency-resolved packet reconstruction, bash build.sh /tmp/cyphr-closeout.2H9olf/trees: passed.
- Direct patch applicability against a clean HEAD archive: all four latest patches failed. Do not force-apply.
- Offline comparator replay on reconstructed retained lane: both original m09 and m09r2b commands exited 1 as expected because frozen v2 reports 42 failures and two absolute misses; isolation was zero.
- Fresh live Atlas comparator: not run; Docker API access denied.
- Existing closure report records historical focused offline and Atlas test runs. Those are historical evidence, not tests run by this closeout.

No additional tests are added or run beyond the user-requested evidence verification described above.

## Reproduction commands from source reports

The closure report records the incumbent offline comparator as python -m tests.evals.m09 --mode offline --out EXISTING_DIRECTORY and Atlas mode as python -m tests.evals.m09 --mode atlas --out EXISTING_DIRECTORY, run from backend with Python 3.12.16, synthetic settings, and PYTHON_DOTENV_DISABLED=1. Output directory must exist. Atlas requires the authorized loopback fixture. Follow the referenced report's isolation safeguards; do not substitute hosted inference.

The packet-local comparator uses local.sh from the retained reconstructed lane. Its first run failed because output directories did not exist; the run was repeated with fresh output directories and produced the expected red gates.

## Evidence handling

Use immutable copies of the frozen inputs and preserve all run output hashes. Keep offline and Atlas results separate. Record exact commit, interpreter, dependency versions, mode, fixture digest, output directory, return code, and metric denominators. Never emit held slot content. See the [acceptance matrix](../remediation/M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md) for full targets.
