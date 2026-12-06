# Milestone status and acceptance authority

| Milestone | Scope | Evidence status | Handover disposition |
| --- | --- | --- | --- |
| M-01 | Origin allowlist, CSRF, OAuth takeover prevention, proxy hardening | Explicit completion and verification record | Complete per recorded verdict |
| M-02 | Session revocation and HttpOnly cookie-first authentication | Explicit completion and verification record | Complete per recorded verdict |
| M-02b | Provider privacy and quota | Separate explicit completion and verification record | Complete as separate workstream |
| M-03 | DB indexes, immutable identity, multi-KB schema, migration | M-03R4 explicit completion and verification record | Complete per recorded verdict |
| M-04 | Metadata registry and hardened ingestion | Code/reports/tests present; no matching explicit verdict located | Formal status unverified |
| M-05 | Atomic chat persistence and concurrency | Code/reports/tests present; no matching explicit verdict located | Formal status unverified |
| M-06 | Modular architecture and lifespan settings DI | Code/reports/tests present; no matching explicit verdict located | Formal status unverified |
| M-07 | Golden evaluation dataset and two-tier harness | Code/reports/tests present; no matching explicit verdict located | Formal status unverified |
| M-08 | Hybrid retrieval, score gate, clean chunking, provenance | Frozen gates red; latest candidate isolated | Open |
| M-09 | Citation verification and prompt-injection hardening | Frozen gates red; independent semantic review pending | Open |
| M-10 | Provider resilience, streaming, caching | No accepted completion evidence located | Not accepted |
| M-11 | Frontend UX, session sync, CSP, excerpts | No accepted completion evidence located | Not accepted |
| M-12 | Supply chain, container, Caddy, CI | Related OCI/beta evidence exists; no M-12 acceptance verdict | Formal status unverified |
| M-13 | Observability, privacy, disaster recovery | No accepted completion evidence located | Not accepted |
| M-14 | Optional formats, local models, OCR | Downstream extension milestone | Not started for acceptance |

The original milestone objectives and tests are defined in [the roadmap](../audit/13-REMEDIATION-ROADMAP.md). The validated changes to scope and evidence are in [the validation roadmap](../audit/validation/06-VALIDATED-REMEDIATION-ROADMAP.md). Evidence being present is not the same as a recorded acceptance decision.

## M-08/M-09 ordering

M-08 must close before M-09. Both remain open at code checkpoint 03bea108751c0cec156f372fa6d5f710d6dbd486. Preserve the original frozen comparator, its 54 cases, 13 categories, two splits, isolation probes, absolute targets, and documented metric floors. No new gate or scoring revision is approved by this handover.

The owner-approved M-08/M-09 acceptance v1.1 amendment approves the independent-review method and unseen-fixture specification. It changes no thresholds and grants no sign-off authority. It requires a >=100-case unseen set, >=20 balanced unanswerable questions, >=10 same-document and >=10 cross-document comparison/conflict questions, original category minima, two reviewers and a third adjudicator, raw agreement >=80%, and Gwet AC1 >=.67. The reviewers, grades, and adjudications have not been completed.

The closure report and detailed matrix are [here](../remediation/M-08-M-09-CLOSURE-01/REPORT.md) and [here](../remediation/M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md).
