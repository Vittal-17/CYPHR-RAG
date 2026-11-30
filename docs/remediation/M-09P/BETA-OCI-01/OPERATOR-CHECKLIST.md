# BETA-OCI-01 operator checklist

Leave these checks open until the owner approves the respective work and an operator records evidence. Preserve approved release IDs, checksums, sanitized verification receipts and owner decisions. Keep all inference flags disabled, approvals empty and provider credentials absent.

## Before an approved infrastructure rehearsal

- [ ] Independently review the OCI package, unchanged R1 roles and startup lock, the synthetic corpus and privacy requirements. Approve only the isolated target and specific changes in this rehearsal.
- [ ] Supply the reviewed ARM64 Python digest, hash-locked wheels, package audit and loaded API image. Prove native build, imports, restricted-runtime startup, read-only operation and resource behavior on ARM64 with OCI's cgroups and SELinux. Establish JobPilot resource headroom.
- [ ] Obtain JobPilot owner approval for the durable Caddy override. Validate it against the exact 2.8.4 image and installed config. Check proxy header rewriting with injected headers, default route, TLS volume, admin isolation, network membership, config mount and preservation of existing sites. Test edge replacement and rollback.
- [ ] Confirm host and VCN subnet and firewall compatibility, OCI public address and egress identity, direct DNS and exact TLS certificates. Confirm no exposed API/admin ports and no other peers on either beta Docker bridge. Verify host/NAT egress restrictions and Atlas access list.
- [ ] Approve the isolated Atlas target and four namespace-scoped identities. Verify ordinary/TTL and vector indexes, scoped queries, authorization denials and role custody. Confirm three invited password-only accounts, exact Default KBs, six READY publications and approved manifest. Verify private file ownership, digest, container-readable mount and no credential leakage.
- [ ] Approve the Vercel beta-only project and release build. Verify beta origin, API hostname, CSP, noindex, privacy copy, secure host-only cookies, CORS and CSRF. Test three invited accounts, disabled provider catalog and quota status, forbidden actions and cross-scope denial without live inference.
- [ ] Rehearse pause and complete stop, a failed early replacement, acknowledged CAS recovery with unchanged ledger, a paused replacement and rollback. Confirm automatic start paths cannot run the API and that unconfirmed cooldown keeps the service paused. Verify monitoring has sanitized events and restricted logs. Agree on the shared outage window and emergency contact.

## Before any later inference enablement

- [ ] Obtain separate owner approval, independent privacy review and tester consent. Verify current conditions on retention, training and subprocessors for both FreeLLM and Jina, independent rate-limit and shared-egress evidence, confirmed zero-cost allowance and no top-ups. Use dedicated beta credentials only where required.
- [ ] Reconcile provider ceilings with 1M tokens/1000 attempts per tester and 3M/3000 globally. Retain the existing pacing, admission and cooldown rules. Keep disabled if provider allowance, a cooldown or process ownership is uncertain.
- [ ] Review a separate enablement configuration and rollback procedure. Start it paused. Require a separate authorized operator action before unpause. No live verification or enablement is covered by this checklist.

M-08 and M-09 acceptance still require the independent semantic review, unseen fixture evidence and owner decision on frozen gate resolution.
