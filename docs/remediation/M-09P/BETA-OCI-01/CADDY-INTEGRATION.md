# JobPilot Caddy integration proposal

The existing JobPilot Compose service `caddy` runs Caddy 2.8.4 and owns host ports 80/443. `jobpilot_frontend` is its existing Docker network. The Compose project assigns the container name. Use the owner’s release invocation with `ps -q caddy` to identify the container. On the owner’s next approved release, opt the service into the external, internal Docker bridge `cyphr_beta_ingress` using **only** address `172.30.241.2`. The beta API binds `172.30.241.3:8000` and Uvicorn trusts forwarding headers only from `172.30.241.2`. Caddy keeps its existing networks and Internet-facing default route. Beta joins none of the JobPilot networks for DB or application traffic.

## Durable release integration

The JobPilot release owner should install a stopped-by-default, operator-maintained integration outside both versioned release directories, for example `/srv/jobpilot-ops/cyphr-beta/`. Keep a reviewed copy of the [API site](../../../../infra/beta/oci/api.Caddyfile), a Compose override and an immutable directory of generated configurations keyed by JobPilot release ID. No file inside an original JobPilot release is edited.

For each release or rollback, obtain the exact service key, config mount target and project invocation from that JobPilot release’s resolved Compose model. Generate a new complete Caddyfile **from that release’s** Caddyfile with a trailing newline and the API site appended once. Pin hashes of the originals, site and generated file. Retain any imports, their source paths and existing volume mappings. If the upstream config uses relative imports, verify that their container paths still resolve when the generated file replaces the original at the same in-container path. Validate on the installed Caddy version. Stop if the base already claims the beta hostname, the admin endpoint is publicly accessible, the existing catch-all would accept unintended beta traffic, or config/TLS/default route behavior changes outside the approved plan.

Render an override for the `caddy` service and confirm the key in the owner’s exact release. The example assumes the current Caddyfile target is `/etc/caddy/Caddyfile`. Check the merged model for exactly one mount at that target and retention of all other existing mounts, networks and ports. The source is a stable release-specific path that stays available for the lifetime of the container.

```yaml
services:
  caddy:
    volumes:
      - type: bind
        source: /srv/jobpilot-ops/cyphr-beta/RELEASE_ID/Caddyfile
        target: /etc/caddy/Caddyfile
        read_only: true
        bind:
          create_host_path: false
          selinux: Z
    networks:
      cyphr_beta_ingress:
        ipv4_address: 172.30.241.2
networks:
  cyphr_beta_ingress:
    external: true
    name: cyphr_beta_ingress
```

If the base service used only the implicit default network, explicitly retain `default` in the override. If it used a list, verify that Compose renders the union with the mapping above or adapt the override to the existing model. Keep Caddy’s approved public egress network as its default gateway. The internal beta bridge has no external route. Keep Caddy’s existing TLS data volume. Leave Caddy’s admin endpoint on its container-local loopback or disabled, with no host port or ingress-network listener on 2019. Validate and inspect the **resulting** configuration. Run admin commands only from inside the Caddy container under operator custody, and never enable the API externally to facilitate a reload.

The JobPilot owner must add this override and generator to the authoritative JobPilot release invocation with the original Compose project name. A one-time `docker network connect`, a write to a read-only in-container mount or an in-memory Caddy reload would disappear on replacement. Block an automated JobPilot release whose reviewed override is missing or differs. Include a shared change window if the release recreates Caddy, since it owns the public ports and address `.2`. Any change of the stable mount inode used for a release or rollback is applied by recreating that Caddy container through the reviewed release recipe. Do not run duplicate edge proxies.

## Header contract and verification

Caddy routes only the exact API site to the private upstream, forwarding the original Host. It overwrites `X-Forwarded-For` with the actual connected peer address, sets `X-Forwarded-Proto: https` and `X-Forwarded-Host: api.beta.cyphr.cfd`, and removes `Forwarded` and `X-Real-IP`. It leaves `Origin`, cookies and the application's CSRF header untouched. This assumes direct Internet clients to OCI Caddy. If a CDN or load balancer is inserted, the peer becomes that hop. Keep DNS direct and review any future change before adding trust. The route disables request access logging for this virtual host and sets `Cache-Control: no-store`. Only `/health`, `/api/*`, `/chat` and `/upload` are forwarded. App-level beta prohibitions still apply.

| Probe | Required result |
| --- | --- |
| Valid API SNI and exact Host | Public TLS for `api.beta.cyphr.cfd`, health 200 with the static body, no cookies and no cache. HTTP redirects to HTTPS. |
| Wrong Host, API alias, or invalid SNI | No beta API or cookies. Check the existing Caddy catch-all, and use a separate direct probe inside the API container to confirm ASGI rejects alternate Host on non-health paths. |
| Injected forwarding headers | An isolated synthetic backend inspects the wire received from the actual Caddy container. It must see the original Host, one peer address, fixed HTTPS scheme and forwarded host, with RFC 7239 and X-Real-IP absent. Exercise duplicate inputs and existing global Caddy options. |
| Expected frontend Origin | Credentialed CORS permits only `https://beta.cyphr.cfd`. Verify invite-only password sign-in, session, secure host-only cookies and bound CSRF, then logout. |
| Foreign Origin and missing CSRF | Unapproved preflight lacks access. Disallowed write or unsigned cookie-based write returns 403. Unauthenticated account reads fail. |
| Network separation | Caddy reaches only the private listener on the new bridge. Independent containers, a peer on beta egress and a client outside the host cannot connect directly. Confirm Caddy admin is externally unreachable and JobPilot routes still pass their own smoke tests. |
| Release replacement | Replace the disposable Caddy fixture under the generated override twice, once with a rollback base. Verify correct addresses, default gateway, no shared beta/JobPilot app network and preservation of JobPilot sites. Repeat in an approved managed rehearsal. |

To validate offline with the cached 2.8.4 image if available, use `caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` inside the disposable fixture with the merged file mounted read-only. Use local certificates and a synthetic upstream for header observation. The production site relies on Caddy automatic public TLS once the owner approves DNS. Do not request public certificates in the offline fixture.
