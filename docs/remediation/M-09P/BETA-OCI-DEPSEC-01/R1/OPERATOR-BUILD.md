# Build the R1 candidate offline

Use the reviewed cumulative checkout and the private local artifact directory. The commands below cover a local verification build. OCI activation, a real Atlas connection and any production launch remain pending. [Security report](REPORT.md) · [OCI lifecycle and rollback](../../BETA-OCI-01/RUNBOOK.md)

## Prepare and verify inputs

Run these Fish commands on a native Linux ARM64 host approved for local validation. Set the paths first. The equivalent AMD64 mode uses `amd64-r1-runtime-inputs.tar`, tag `depsec01-r1-amd64` and `--r1-amd64`. The wrapper rejects architecture mismatch before Docker. Use Python 3.12 or newer, the local Docker Unix socket, and the default Buildx Docker driver with `--resource` support.

```fish
set -l repo /absolute/path/to/CYPHR-RAG
set -l artifacts /absolute/path/to/.beta-oci-depsec-01-r1
set -l reports "$repo/docs/remediation/M-09P/BETA-OCI-DEPSEC-01/R1"
set -l tools "$repo/infra/beta/oci/release"
set -l work (mktemp -d)
chmod 700 "$work"; or exit 1
cd "$artifacts"; and sha256sum -c "$reports/ARTIFACTS.sha256"; or exit 1
mkdir -m 700 "$work/context"; or exit 1
tar --no-same-owner -xf "$artifacts/arm64-r1-runtime-inputs.tar" -C "$work"; or exit 1
tar --no-same-owner --same-permissions -xzf "$artifacts/runtime-6ce40ae-depsec01-r1.tar.gz" -C "$work/context"; or exit 1
python3 "$tools/security/source.py" "$repo" "$work/reproduced-runtime.tar.gz" --r1; or exit 1
cmp "$artifacts/runtime-6ce40ae-depsec01-r1.tar.gz" "$work/reproduced-runtime.tar.gz"; or exit 1
bash "$tools/build-native.sh" "$work" "$work/output" depsec01-r1-arm64 --r1-arm64; or exit 1
cd "$work/output"; and sha256sum -c image.tar.sha256; or exit 1
```

The wrapper checks the pinned OCI layout, all wheel digests and the build closure, the clean source context, and the exact Debian packages for the selected architecture. BuildKit mounts the wheels and Debian packages read-only, installs with the network disabled and caps the build at one CPU and 1 GiB. It saves the image and input metadata receipt, verifies the constrained imports and confirms startup fails closed with missing configuration.

## Verify separate test inputs and signed metadata

```fish
mkdir -m 700 "$work/test-wheels" "$work/debian-evidence"; or exit 1
tar --no-same-owner -xf "$artifacts/arm64-r1-test-wheels.tar" -C "$work/test-wheels"; or exit 1
python3 "$tools/release.py" verify-wheels "$work/test-wheels" "$repo/backend/requirements-runtime.txt" --test-requirements "$repo/backend/requirements.txt" --architecture arm64 --metadata-dir "$tools/security/r1/arm64/test"; or exit 1
tar --no-same-owner -xzf "$artifacts/debian-signed-inputs.tar.gz" -C "$work/debian-evidence"; or exit 1
gpgv --keyring "$work/debian-evidence/debian-keyring.gpg" --output "$work/verified-Debian-Release" "$work/debian-evidence/InRelease"; or exit 1
cmp "$work/verified-Debian-Release" "$work/debian-evidence/Release"; or exit 1
python3 "$tools/security/r1/inputs.py" "$work/debs" arm64; or exit 1
```

Keep the preserved signed Debian snapshot for reproducing this digest. Its timestamp is historical after the signed `Valid-Until` date. For a refresh, independently validate the current Debian signature, origin, codename, freshness and SHA-256 chain from InRelease through each architecture's Packages index to package bytes. The pinned binary URLs, sizes, versions and hashes are in `security/r1/debs.json`. Never resolve new versions automatically during an offline build. [Signed Debian package pins](../../../../../infra/beta/oci/release/security/r1/debs.json)

If required, reacquire the exact wheels by selecting the R1 runtime or test profile on an approved public-download host:

```fish
set -l runtime_profile "$tools/security/r1/arm64/runtime"
python3 "$tools/release.py" download-wheels "$work/reacquired-wheels" --architecture arm64 --metadata-dir "$runtime_profile"; or exit 1
python3 "$tools/release.py" verify-wheels "$work/reacquired-wheels" "$repo/backend/requirements-runtime.txt" --architecture arm64 --metadata-dir "$runtime_profile"; or exit 1
```

Keep the pinned OCI layouts. If reacquired, verify the official registry platform manifest, config and each layer against `security/r1/python-base.json`. A tag lookup alone does not select the reviewed digest. [Platform provenance](BASE-PROVENANCE.json) · [Original OCI acquisition example](../../BETA-OCI-BUILD-01/OPERATOR-BUILD.md)

## Rehearse and scan the actual image

Use the existing exact beta role fixture, approved synthetic files, providers disabled and a local database. Preserve the single worker and stop-before-start workflow. Startup can claim persisted ownership and shutdown retains it until the documented operator reconciliation. Verify fixed origins and trusted proxy routing and exercise health, cited replay and quotas with mocks. Rebuild or roll back only to an explicitly reviewed, immutable image after checking ownership state. [Worker and rollback runbook](../../BETA-OCI-01/RUNBOOK.md) · [Exact-role procedure](../../BETA-READY-01/R1/REPORT.md)

```fish
set -l local_api exact-synthetic-local-api-container
docker --host unix:///var/run/docker.sock exec -i "$local_api" python - health --architecture aarch64 < "$tools/probe.py"; or exit 1
set -l dbcache /absolute/path/to/verified-grype-cache
env SYFT_CHECK_FOR_APP_UPDATE=false syft scan "docker-archive:$work/output/image.tar" -o "syft-json=$work/sbom.syft.json" -o "spdx-json=$work/sbom.spdx.json"; or exit 1
env GRYPE_DB_AUTO_UPDATE=false GRYPE_CHECK_FOR_APP_UPDATE=false GRYPE_DB_CACHE_DIR="$dbcache" grype "sbom:$work/sbom.syft.json" -o json > "$work/grype.json"; or exit 1
sha256sum "$work/output/image.tar" "$work/sbom.syft.json" "$work/sbom.spdx.json" "$work/grype.json"
```

Keep raw matches and the scanner/database versions with the digest. The reviewed scanner database locator and required digest are recorded in the scan summary and the database itself is acquired separately. Inspect the actual ARM64 package and license inventory, both OpenSSL versions, native linkage and raw scan. The current AMD64 result remains blocked. [Scan summary](SCAN-SUMMARY.json) · [License and source obligations](LICENSE-SOURCE.md)
