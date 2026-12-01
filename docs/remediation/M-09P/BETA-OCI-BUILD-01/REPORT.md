# BETA-OCI-BUILD-01 release build report

Base `6ce40ae7ef6d93b53ec690eaf2c78cbff404483e`. The offline inputs are ready for independent review. **The pinned dependency set has open advisories, and native ARM64 execution remains unverified.** The beta stays disabled. No package versions were upgraded. The release uses exactly the distribution versions already installed for the 800-test baseline. The 15 original requirement entries resolve to 50 distributions, including the existing `pytest` requirement. [Operator build](OPERATOR-BUILD.md) · [Exact staging paths](STAGE-PATHS.txt)

## Inputs and provenance

- **Base image.** Docker Official Python `3.12.16-slim-bookworm`, ARM64/v8 platform manifest `sha256:209c477b2d5268b578d813ae5a4668682b55252a5b32ad1148dd49e937119101`. Verified the registry index, selected manifest, image config and all layer digests. The ARM64 layer state contained Debian 12.15 and glibc 2.36. The [base record](../../../../infra/beta/oci/release/python-base.json) contains both platform manifests and their config and layer digests. [Docker Official Images](https://github.com/docker-library/official-images/blob/master/library/python)
- **Dependencies.** Every ARM64 wheel matched its public PyPI release digest and checked-in lock entry. The verifier checked the internal `WHEEL` tags, `Requires-Python`, active dependencies, extras and marker evaluation for Linux/AArch64 CPython 3.12.16. It verified eight wheels containing 64-bit AArch64 ELF objects. A separate acquisition produced the same wheel set and hashes. This establishes availability and metadata consistency. Native loading and dynamic link behavior require the ARM64 probe. [Pinned requirements](../../../../infra/beta/oci/release/requirements.lock) · [Wheel and license metadata](../../../../infra/beta/oci/release/wheels.json) · [PyPI JSON API](https://docs.pypi.org/api/json/)
- **Release export.** `runtime-6ce40ae.tar.gz` contains 38 allowlisted Git blobs and was reproduced byte for byte locally. It excludes local environment files, private manifests, tests, migration tooling, cached vectors and evaluation data. `arm64-inputs.tar` contains the verified base OCI layout, 50 wheels and the lock. Both archives were written outside the checkout in a mode-0700 local artifact directory. The build verifies their extracted contents before passing any inputs to Docker. [Per-file source provenance](../../../../infra/beta/oci/release/source.json) · [Archive checksums](ARTIFACTS.sha256)

## Dependency audit

The 30 November 2026 public package audit matched 86 advisory identifiers across seven pinned packages. The count includes aliases. OSV and the PyPI release API returned the same identifier sets. The JSON records exact versions, IDs, summaries and reported fixed versions. Advisory matches require reachability and impact review for auth, databases, PDF parsing, DNS and TLS before hosting. No replacement versions were selected. [Audit data](../../../../infra/beta/oci/release/dependency-audit.json) · [OSV version queries](https://google.github.io/osv.dev/post-v1-querybatch/)

| Package | Locked | Advisory IDs | Fixed versions reported in the matched GitHub records |
| --- | --- | ---: | --- |
| certifi | 2026.7.22 | 2 | 2026.10.18 |
| dnspython | 2.8.0 | 2 | 2.9.0, 2.9.2 |
| pyasn1 | 0.6.4 | 4 | 0.6.5 |
| PyJWT | 2.13.0 | 29 | 2.14.0, 2.15.0 |
| PyMongo | 4.17.0 | 9 | 4.18.1–4.18.3 |
| pypdf | 6.16.2 | 34 | Releases from 6.17.0 through 6.21.4, enumerated in the audit |
| urllib3 | 2.7.0 | 6 | 2.8.0 |

The wheel inventory records 32 license expressions and 18 legacy metadata records. Most entries report MIT, BSD or Apache terms. The inventory flags certifi’s MPL-2.0 terms and legacy notices such as Passlib’s generic BSD declaration. Review bundled license texts and notice obligations before distribution, including native wheel libraries and the Debian base. The Python advisory audit does not cover Debian packages or bundled native libraries. The final image still needs a full security and license scan.

## Local verification

- **CPython 3.12.16 on AMD64:** Using Docker 29.10.0 and checksum-verified Buildx v0.39.1, built the baseline Dockerfile offline from the verified AMD64 OCI layout and matching wheels. Hash-required installation, `pip check`, dry-run coverage of `backend/requirements.txt`, compiled-module imports and bcrypt passed. A private umask initially removed runtime read permissions. The final archive normalizes source modes and the verifier rejects incorrect modes before build. Retest passed as UID/GID 10001 with a read-only root, no new privileges and no capabilities. Uvicorn failed closed on absent MongoDB configuration. The local validation image digest was `sha256:757d88f53884c0952f5d20334fd626fb01599566774a2e4a29a1fd5f99c8361d`. The Dockerfile emits a build lint warning when checking its deliberately required base argument without a default.
- **Runtime health:** The built AMD64 image started with three synthetic password accounts, a synthetic manifest and a paused ledger in an internal Docker network. The read-only probe verified the static response, exact Host and Origin behavior, no health cookie and denied unauthenticated access. A deliberate stop and replacement attempt failed on the persisted worker owner. This smoke test used disposable standalone MongoDB, while restricted Atlas roles remain covered by the prior beta readiness evidence.
- **Regression and boundary checks:** 45 targeted beta and FreeLLM accounting regressions passed on CPython 3.12.16 with isolated MongoDB and mocks. Twenty historical-evidence tests passed with the project interpreter, verifying all 26 protected artifacts. The full 800-test baseline was not rerun. The restored Atlas Local and offline comparisons matched all four prior deterministic hashes and original gate diagnostics. Both retained 127 v1 diagnostics and 11 v2 blockers with zero isolation failures. Compose parsed with the same security values, network, quota and worker configuration. The verifier rejected an altered wheel, unreadable context modes, an extra dotenv file and an x86 invocation of the native wrapper. Bash and Fish syntax checks passed. [Frozen gate inventory](../../M-08-M-09-JV/acceptance-v1/FROZEN-GATES.json)
- **Caddy naming:** The local JobPilot production Compose model uses service `caddy`, with Docker network `jobpilot_frontend` and a project-assigned container name. The integration proposal now uses the service key and shows how to look up its container. No JobPilot files or services changed. [Corrected proposal](../BETA-OCI-01/CADDY-INTEGRATION.md)

## Review handoff

Review vulnerability remediation or disposition, exact wheel notices and the final-image security scan before hosting. Perform a separately approved native ARM64 build and record its image provenance, resource limits, imports, paused startup and health. The existing Caddy, managed Atlas and rollback rehearsals remain open. The patch applies to `6ce40ae` with strict whitespace and excludes binary archives and patch exports. M-08/M-09 acceptance remains open. [Patch](BETA-OCI-BUILD-01.patch)
