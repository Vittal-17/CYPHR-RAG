# Reproduce the dependency-security candidate offline

Build inputs use a 38-file source allowlist, fixed Python 3.12.16 platform digests and separately verified runtime and test locks. The Debian and bundled-native findings in the [report](REPORT.md) block hosting. Run these commands on an approved local build host only. OCI startup and lock recovery continue to use the original operational procedure. [OCI runbook](../BETA-OCI-01/RUNBOOK.md)

## Verify and unpack on Linux ARM64

The examples use Fish and a new, private working directory. Set both absolute paths first. The code checkout must contain the reviewed cumulative patch. The artifact directory contains the files in [ARTIFACTS.sha256](ARTIFACTS.sha256). Keep Docker pointed at the local Unix socket and review its Buildx plugin before running the build. Use Python 3.12 or later for the source export. Use the Docker default driver with support for Buildx `--resource`.

```fish
set -l repo /absolute/path/to/CYPHR-RAG
set -l artifacts /absolute/path/to/.beta-oci-depsec-01
set -l work (mktemp -d)
chmod 700 "$work"
set -l tools "$repo/infra/beta/oci/release"
cd "$artifacts"; and sha256sum -c "$repo/docs/remediation/M-09P/BETA-OCI-DEPSEC-01/ARTIFACTS.sha256"; or exit 1
mkdir -m 700 "$work/context"; or exit 1
tar -xf "$artifacts/arm64-runtime-inputs.tar" --no-same-owner -C "$work"; or exit 1
tar -xzf "$artifacts/runtime-6ce40ae-depsec01.tar.gz" --no-same-owner --same-permissions -C "$work/context"; or exit 1
bash "$tools/build-native.sh" "$work" "$work/output" depsec01-arm64 --security-arm64; or exit 1
cd "$work/output"; and sha256sum -c image.tar.sha256; or exit 1
```

The build script verifies package and context integrity before running Docker. It rejects an architecture mismatch, uses the pinned offline OCI build context and caps the single install step at one CPU and 1 GiB. Its constrained import probe checks app and native modules, read-only filesystem, user/group and privilege restrictions. An unconfigured Uvicorn worker must exit 3. Save the immutable image ID, the archive hash, the build metadata and the metadata SHA-256 receipt. Use the equivalent `amd64-runtime-inputs.tar` and `--security-amd64` only on a local native AMD64 verification host.

## Reacquire a wheelhouse and reconstruct the source

On an acquisition host with public package access, use the fixed manifest to download the exact runtime wheels. For a test wheelhouse select the `test` profile and pass `--test-requirements "$repo/backend/requirements.txt"` when verifying. The test wheelhouse is separate from the runtime build.

```fish
set -l profile "$tools/security/arm64/runtime"
python3 "$tools/release.py" download-wheels "$work/reacquired-wheels" --architecture arm64 --metadata-dir "$profile"; or exit 1
python3 "$tools/release.py" verify-wheels "$work/reacquired-wheels" "$repo/backend/requirements-runtime.txt" --architecture arm64 --metadata-dir "$profile"; or exit 1
python3 "$tools/security/source.py" "$repo" "$work/reproduced-runtime.tar.gz"; or exit 1
cmp "$artifacts/runtime-6ce40ae-depsec01.tar.gz" "$work/reproduced-runtime.tar.gz"; or exit 1
```

Reuse the preserved base layout when possible. If reacquisition is necessary, use the original digest-preserving public OCI acquisition procedure and verify the platform layout with `release.py verify-base`. Use pinned [base digests](../../../../infra/beta/oci/release/python-base.json) for both architectures. Use the extracted wheel and OCI content checks when comparing independent archive packaging. [Original base acquisition](../BETA-OCI-BUILD-01/OPERATOR-BUILD.md)

## Verify the built image

Use a disabled-provider synthetic local startup fixture, single worker and unpublished port before running the health probe. Follow the OCI runbook for persistent lock controls. Startup can acquire the sticky lock, so retain the existing stop-before-start and operator reconciliation procedure. Exercise ASGI with the exact beta role separately. Keep application keys and private mounts out of image provenance, scan input and logs.

```fish
set -l local_api exact-synthetic-local-api-container
docker --host unix:///var/run/docker.sock exec -i "$local_api" python - health --architecture aarch64 < "$tools/probe.py"; or exit 1
```

Catalog and scan the actual saved image. Disable app and database update checks during the offline scan and use an independently verified local vulnerability database. Export the raw findings and database date with the scan. This scanner mode inspects the final filesystem and reports no assurance for statically linked libraries or bytes hidden by later layers.

```fish
set -l dbcache /absolute/path/to/verified-grype-db
env SYFT_CHECK_FOR_APP_UPDATE=false syft scan "docker-archive:$work/output/image.tar" -o "syft-json=$work/sbom.syft.json" -o "spdx-json=$work/sbom.spdx.json"; or exit 1
env GRYPE_DB_AUTO_UPDATE=false GRYPE_CHECK_FOR_APP_UPDATE=false GRYPE_DB_CACHE_DIR="$dbcache" grype "sbom:$work/sbom.syft.json" -o json > "$work/grype.json"; or exit 1
sha256sum "$work/output/image.tar" "$work/sbom.syft.json" "$work/sbom.spdx.json" "$work/grype.json"
```

For scan reproduction the original Grype snapshot is recorded in [SCAN-SUMMARY.json](SCAN-SUMMARY.json). Refresh public advisory evidence before making any deployment decision. Review ABI compatibility and the SBOM, native inventory, source obligations and findings for the actual ARM64 image. Keep inference disabled for these checks.
