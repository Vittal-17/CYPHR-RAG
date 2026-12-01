# BETA-OCI-BUILD-01 operator build

This procedure builds a reproducible candidate for independent review. The pinned set preserves the tested package versions and carries open advisories. The build, archive and probes do not approve the image for hosting. See the [audit and release blockers](REPORT.md).

## 1. Verify and unpack the local artifacts

Use the checked-out release tooling, the supplied archives and the pinned SHA-256 list. Prepare inputs and outputs outside the checkout. These commands run in Fish. Replace the two example absolute paths with your local paths. The tooling uses Python 3.9 or newer and an already installed Docker Buildx. The only Python package used for verification is loaded from its verified wheel.

```fish
set cyphr_checkout /absolute/path/to/CYPHR-RAG
set cyphr_artifacts /absolute/path/to/.beta-oci-build-01
set cyphr_tools "$cyphr_checkout/infra/beta/oci/release"
set cyphr_docs "$cyphr_checkout/docs/remediation/M-09P/BETA-OCI-BUILD-01"
set cyphr_inputs (mktemp -d)
set cyphr_output "$cyphr_inputs/result"
umask 077

begin
    cd "$cyphr_artifacts"
    and sha256sum -c "$cyphr_docs/ARTIFACTS.sha256"
    and mkdir "$cyphr_inputs/context"
    and tar --no-same-owner --same-permissions -xzf runtime-6ce40ae.tar.gz -C "$cyphr_inputs/context"
    and tar -xf arm64-inputs.tar -C "$cyphr_inputs"
end
```

The runtime archive contains exactly 38 Git-derived files. Preserve its 0644 file and 0755 directory modes inside the private extraction directory so UID 10001 can import the application in the built image. [Source manifest](../../../../infra/beta/oci/release/source.json) lists their byte hashes. It contains neither credentials nor private manifests. The ARM64 archive contains only `wheels/` and `base-arm64/`. Keep `runtime.env` and any approved runtime manifest strictly outside every build input.

If an archive is unavailable, reacquire the inputs in a separate, approved download phase. The script exports from the exact Git commit, downloads only the manifest-listed public wheels with hash/size checks, and works without ambient proxies. An incomplete acquisition has no completed lock. Reacquire into a fresh directory. The base-copy example uses an already approved Skopeo binary, a temporary empty registry auth file, the exact public manifest digest and `--preserve-digests`. Treat conversion or digest mismatch as failure.

```fish
set cyphr_commit 6ce40ae7ef6d93b53ec690eaf2c78cbff404483e
set cyphr_base sha256:209c477b2d5268b578d813ae5a4668682b55252a5b32ad1148dd49e937119101
python3 "$cyphr_tools/release.py" export "$cyphr_checkout" "$cyphr_commit" "$cyphr_inputs/runtime.tar.gz"
and mkdir "$cyphr_inputs/context"
and tar --no-same-owner --same-permissions -xzf "$cyphr_inputs/runtime.tar.gz" -C "$cyphr_inputs/context"
and timeout 180 python3 "$cyphr_tools/release.py" download-wheels "$cyphr_inputs/wheels"
and printf '{}\n' > "$cyphr_inputs/public-registry.json"
and timeout 180 skopeo copy --authfile "$cyphr_inputs/public-registry.json" --preserve-digests \
    "docker://docker.io/library/python@$cyphr_base" "oci:$cyphr_inputs/base-arm64:python"
```

The build helper verifies the extracted file set, wheel dependency closure and base config/layers before invoking Docker. This supports choosing either acquisition path. [Docker Buildx local OCI contexts](https://docs.docker.com/reference/cli/docker/buildx/build/#use-an-oci-layout-directory-as-build-context) · [Skopeo digest preservation](https://github.com/containers/skopeo/blob/main/docs/skopeo-copy.1.md)

## 2. Native build and offline probes

Use the native ARM64 host and existing local default Docker builder with OCI-layout context support and per-step resource limits. The helper refuses an x86 host, a nonlocal builder configuration or missing `--resource` support. If the installed BuildKit daemon rejects limits or offline named contexts, stop and record the prerequisite. Keep available disk and memory under review alongside JobPilot.

```fish
bash "$cyphr_tools/build-native.sh" "$cyphr_inputs" "$cyphr_output" beta-build01-review
```

The build uses the supplied base OCI layout by digest, a separately mounted verified wheelhouse and a network-disabled install. Its single install step is capped at one CPU and 1 GiB including swap. The build client has a ten-minute timeout. BuildKit image transfer and export are separate from the install-step limits. Check builder state before any retry after a timeout. The wrapper records Docker/Buildx versions, input metadata hashes, the build metadata JSON, the immutable local image ID and an image tar SHA-256. Retain those together with the reviewed source and image archive. Compare the recorded loaded architecture and ID before using any artifact.

The import probe runs as UID/GID 10001 in a read-only container with zero capabilities, no new privileges and no network. It checks CPython 3.12.16, native modules and bcrypt, and the app import. The blank-config startup probe expects Uvicorn to exit on missing MongoDB configuration. Neither probe claims that the beta can start successfully against the real runtime database.

## 3. Deferred positive startup and health probe

For a separately approved disposable native rehearsal, follow the [OCI runbook](../BETA-OCI-01/RUNBOOK.md) for the internal bridge, sealed runtime configuration, exact MongoDB roles and operator-managed paused ledger. Use the isolated beta artifact. Verify boot and then run this inside the Compose service using the existing project invocation.

```fish
docker compose --env-file "$cyphr_release_env" --project-name cyphr-beta \
    -f "$cyphr_inputs/context/infra/beta/oci/compose.yaml" \
    exec -T api python - health < "$cyphr_tools/probe.py"
```

Set `cyphr_release_env` to the approved rehearsal metadata file first. The probe confirms disabled inference settings, read-only/non-root operation, exact Host and Origin behavior, cookie-free health and denial of unauthenticated account access. Record positive startup and a clean shutdown. Test the persistent worker lock and paused replacement with the separate operator identity. The probe sends only requests to the container’s private listener. The shared Caddy, hostname/TLS and full native rollback rehearsal remain separate checks.
