# BETA-OCI-01 deployment and rollback runbook

**Prepared for independent review.** This package proposes OCI for the API and retains the separate Vercel frontend and isolated Atlas database. The following commands describe a future owner-approved rollout. Both inference approvals and inference keys remain absent.

## 1. Release artifacts and custody

Target the owner-supplied Oracle Linux 9.8 ARM64 host with two CPUs, approximately 6.6 GiB free RAM and 53 GB free disk before this workload. Confirm available capacity with JobPilot running. The API has one Uvicorn worker with a half-CPU cap, 256 MiB memory reservation, 768 MiB memory cap and 128 PID cap. It runs as UID/GID 10001 with no capabilities, no new privileges, Docker’s default seccomp, a read-only root filesystem, one read-only manifest mount and capped rotating local logs. The startup path, health check and normal beta auth/read flows should require no additional writable mounts. If a read-only error occurs, diagnose the exact operation before approving a narrowly scoped writable path. Review disk usage including image layers and vendor log retention. Do not attach a Docker socket, mount the OCI host into the service or add any host port.

Build from a clean export of an approved release. The standard backend Dockerfile uses a moving Python tag and unpinned package installation, and copies the backend broadly. The [beta Dockerfile](../../../../infra/beta/oci/Dockerfile) retains the Python 3.12 slim/glibc family and installs only reviewed, hash-locked wheels. It copies the runtime source and excludes dotenv, caches, migrations, tests, docs and private inputs. See the [ARM64 audit](REPORT.md#arm64-and-reproducibility) for remaining build requirements.

For the future release, supply a reviewed, locally available Python 3.12 slim **linux/arm64 image pinned to the platform manifest digest**. Prepare a separate ARM64 wheelhouse directory containing compatible wheels and a fully resolved `requirements.lock` using only `package==version --hash=sha256:...` records for the full dependency closure. Verify the wheel hashes, package metadata and the lock against `backend/requirements.txt`, then retain their digests alongside the source commit. No package credentials, source distributions, alternate indexes or direct URLs belong in the bundle. Use BuildKit/buildx with support for local named contexts and only the reviewed base. The packaging command is intended for a separately approved ARM64-capable builder.

```bash
docker buildx build --platform linux/arm64 --pull=false --network=none --load \
  --build-context "wheels=$REVIEWED_ARM64_WHEELHOUSE" \
  --build-arg "PYTHON_IMAGE=$REVIEWED_ARM64_PYTHON_DIGEST" \
  -f infra/beta/oci/Dockerfile -t "cyphr-beta-api:$RELEASE_ID" .
docker image inspect "cyphr-beta-api:$RELEASE_ID" --format '{{.Id}} {{.Os}}/{{.Architecture}}'
docker run --rm --pull=never --platform linux/arm64 --network none --read-only \
  --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges:true \
  --entrypoint python "cyphr-beta-api:$RELEASE_ID" \
  -c 'import main, bcrypt, pymongo, pydantic_core, jiter; assert main.app'
```

Retain the approved immutable image ID or local repository digest, signed checksum of the image archive, base digest, dependency lock, source commit, platform and build/test receipts. Verify the loaded image architecture and ID before each start or rollback. The OCI host runs the prebuilt reviewed artifact with `pull_policy: never`. No build runs during deployment. Rebuilding from the same verified inputs reproduces the dependency/source selection. Deployment reproducibility uses the immutable image identifier.

Use Docker Compose v2.33.1 or newer with `env_file.format: raw` and `gw_priority` support, a Docker Engine supporting the declared limits and network controls, and a verified local CLI context. Check cgroup memory, CPU and PID controllers and SELinux behavior. Keep a mode-0700 operator-owned private directory outside the release checkout. Fill the release env file with the verified image ID/digest and absolute directory path. Supply only `MONGODB_URI`, `JWT_SECRET_KEY` and `BETA_ALLOWED_USER_IDS` in the mode-0600 raw `runtime.env`. Use a beta-only database credential, a distinct signing key and the exact three privately provisioned account IDs. In that directory install the approved `manifest.json` as root-owned/group 10001, mode 0440, or the equivalent ownership under verified user namespace mapping. The private SELinux bind label applies to that file. Keep the private directory traversable only to its trusted operator and Docker daemon. Verify that app UID 10001 reads the manifest through the bind. Never put secrets in the Dockerfile, Vite settings, image tags or command line. Docker administrators can read process environment. Limit that group and use only sanitized inspect fields. Do not export full rendered Compose or container inspection with runtime secrets.

Use an explicit project and Compose file with no implicit dotenv, alternate Docker context or extra overrides. Run from the approved release root. Set `RELEASE_ENV` to the reviewed release metadata file and use this command form for every OCI action below. Scrub shell overrides of the pinned image and private directory first.

```bash
unset BETA_API_IMAGE BETA_PRIVATE_DIR
beta() {
  docker compose --env-file "$RELEASE_ENV" --project-name cyphr-beta \
    -f infra/beta/oci/compose.yaml "$@"
}
beta config --no-env-resolution -q
```

## 2. Networking, TLS and frontend

Review host, VCN, VPN and existing Docker subnets before reserving `172.30.241.0/29`. Inspect any existing network by name and reject mismatched settings or attached peers. After approval, create this durable bridge once.

```bash
docker network create --driver bridge --internal \
  --subnet 172.30.241.0/29 --gateway 172.30.241.1 cyphr_beta_ingress
```

Caddy joins as `172.30.241.2`. The API uses `172.30.241.3`, binds only that address and joins a separate beta-only egress bridge for Atlas/DNS. Both bridges remain exclusive to their intended participants. No Caddy or JobPilot container joins the beta egress bridge and the API shares none of the existing JobPilot networks. Inspect effective network membership and routes after every replacement. Leave all JobPilot firewall/ports and mappings under its owner. Do not open 8000 or 2019 in OCI rules, firewalld or Docker. Review the actual host egress and Atlas IP access list for least necessary access, including SRV/DNS and TLS. Do not add provider egress for this disabled release. Confirm a fail-closed egress policy on the actual host, respecting Docker bridge/NAT forwarding. Do not apply generic firewall commands to the shared host.

Use the [JobPilot integration proposal](CADDY-INTEGRATION.md) with the original owner and existing Caddy 2.8.4 container. Preserve the durable TLS volume, the current JobPilot config and networks, and the release-time override. Confirm public HTTPS at `https://api.beta.cyphr.cfd` and frontend at `https://beta.cyphr.cfd`. Arrange direct API DNS to the approved OCI public address, with AAAA only if IPv6 inbound is reviewed and working. No extra API aliases or provider CDN proxy are part of the design. At the separately approved DNS change use an exact TLS certificate for the two-label API hostname. Ensure Caddy has ACME access and that CAA and existing firewall rules permit the agreed challenge. Inspect the DNS, cert and edge behavior from outside OCI during a reviewed rehearsal.

Retain a separate Vercel beta project, frontend root `frontend`, exact build setting `VITE_API_BASE_URL=https://api.beta.cyphr.cfd`, and the release-only [beta Vercel config](../../../../infra/beta/vercel.json) copied to `frontend/vercel.json` before build. Disable automatic deployments and previews. Verify CSP, pinned theme initializer hash, API URL, noindex and privacy copy. Production cookies remain host-only Secure SameSite=Lax. The access cookie is HttpOnly. Writes require the existing session-bound CSRF flow. Credentialed CORS permits exactly the beta frontend with no preview, wildcard or other origins.

## 3. Atlas and paused start

Follow the retained [R1 role, index and provisioning procedure](../BETA-READY-01/RUNBOOK.md#2-isolated-storage-and-offline-preparation). Preserve four distinct MongoDB identities and the exact role spec, including the scoped KB lease and CAS updates. Use a separate Atlas project/deployment and `cyphr_beta_pilot01` database. Verify namespace privileges, individual index commands, vector search queryability, publication scope, three invite-only accounts, six synthetic publications and the approved manifest. Check the role trade-offs and avoid unapproved live embedding/seeding. Any managed seeding requiring Jina must go through a separately approved plan. Use a restricted runtime identity only. Confirm Atlas protection and approved source address before running the app. Keep all providers disabled, approvals empty and runtime Jina key absent.

A quota operator bootstraps the ledger exactly once using the [R1 paused-start procedure](../BETA-READY-01/RUNBOOK.md#3-start-paused-and-verify). Reuse the same ledger, role, manifest and scope for each release. Ensure it is paused and has no unresolved owner/cooldown before the deliberate start. Review Docker restart policy `no` and confirm no systemd units, cron, watchtower, host automation or JobPilot pipelines can start the API. Start exactly one service instance.

```bash
beta up -d --no-build --pull never --wait --wait-timeout 150 api
beta ps -a
```

On failure, collect sanitized state and stop for reconciliation. There is no automatic retry, owner expiration or startup recovery. A failed boot can acquire the ledger even if it never becomes healthy. The internal and public static `/health` indicate completed startup if the app responds. Neither is a continuous database, quota, vector-index or provider probe. With inference disabled, verify Host, TLS, health/no cookies, frontend auth/CSRF, isolation, exact usage limits, disabled catalog and denied writes. Check all three invite accounts in approved custody. The shared outage and rollback rehearsal require measured performance of JobPilot and the capped beta API together.

## 4. Pause, stop, recover and roll back

1. **Pause.** Use the R1 majority write and reread to pause the ledger. Provider off flags in this package are fixed. If uncertain or if all work must stop, stop the service immediately. As in R1, a quota pause cannot recall an admitted request and does not stop the preceding Jina embedding path in a future enabled release.
2. **Stop before start.** Suppress all external start/restart triggers, then run `beta stop api` and confirm the container stopped before `beta rm -f api`. Confirm zero API processes, containers and pending starts and that ingress address `.3` is unused. Use the Compose 120-second SIGTERM grace, 90-second Uvicorn grace, restart policy `no` and same DB ledger. Avoid `up` over a running release, restart, force-recreate, concurrent projects or manual `docker run` as recovery. Caddy may return a gateway error while deliberately stopped. A Caddy or JobPilot replacement alone does not authorize clearing any API owner.
3. **Investigate and unlock.** Follow [R1 recovery steps 2–4](../BETA-READY-01/RUNBOOK.md#4-pause-restart-investigate-and-roll-back), with OCI stop/verify substituted for Render. For uncertain drain wait at least 120 seconds after the last possible handoff and verify no in-flight work. Resolve unconfirmed cooldown/shared-egress eligibility independently without probe traffic. Keep paused if uncertain. Preserve active leases, counters, pacing, cooldown and separate stranded KB lease handling. Unlock offline with the majority expected-owner/revision CAS only after the verified zero-worker window. On no match or uncertainty, reconcile or stay stopped.
4. **Replace.** Confirm the reviewed release ID and run the paused start on the same ledger. Verify new owner, paused state, retained counters and unchanged/preserved cooldown before allowing traffic. No unpause or provider flag change is authorized in this package.
5. **Roll back.** Repeat the full pause, stop and offline CAS sequence, using the previously reviewed local image and manifest/config that retain all beta security and locking. Roll back Vercel only to a compatible beta artifact. Any edge rollback uses the prior generated JobPilot/Caddy config and original Compose project, or restores its unmodified Caddyfile and removes the beta edge route if withdrawing. Preserve the ledger, roles and approved evidence. If no compatible previous OCI artifact exists, leave the API stopped. Do not switch to the standard API. DNS is an explicit owner change.

## 5. Monitoring and prerequisites

Track container state, health, restart and OOM counts, resource use and disk, plus separate sanitized checks for Atlas readiness, paused/lock state and aggregate UTC counters. The app limits are 1M tokens and 1000 attempts per user, 3M and 3000 deployment-wide per UTC day. Retain R1 rules for upstream 429, shared cooldown, unknown usage and recovery. OCI public NAT/egress can be shared with other workloads even though the services use isolated bridges. Measure or confirm that topology and independently confirm any provider IP and free allowance before future authorization. No rotation, fallback or probe-based cooldown recovery. Keep Caddy access logging discarded for this site, Uvicorn access logging disabled, and restrict bounded app logs. Export only approved status categories, aggregate counts and timing. Review error log redaction, incident response and retention, including the config of the existing Caddy container.

The separate [operator checklist](OPERATOR-CHECKLIST.md) records the activation blockers. M-08 and M-09 acceptance remain open.
