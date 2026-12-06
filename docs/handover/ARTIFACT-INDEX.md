# Artifact and evidence index

This index distinguishes the handover commit, already tracked acceptance material, owner working-tree research, and restricted rehearsal evidence. The final closeout receipt lists the exact files committed. A report is not equivalent to its raw traces, candidate patch, or reviewer packet.

## Handover and audit material

| Path | Purpose / dependencies | Integrity and reproduction |
| --- | --- | --- |
| HANDOVER.md | Entry point, decisions, status, first-session instructions; depends on the linked docs below. | Code checkpoint is 03bea108751c0cec156f372fa6d5f710d6dbd486. Recheck links against the final commit. |
| docs/handover/ | Architecture, milestones, scoreboards, experiment history, case register, protected source identities, artifacts, reproduction, and next mission. | FROZEN-SUBSYSTEMS.json contains checkpoint SHA-256 values. Reproduction is in REPRODUCTION.md. |
| docs/audit/ | Original repository audit and independent validation, including findings, coverage, roadmap, and supporting evidence. | Historical snapshot from 25 November 2026 at 8295d4e3a6bb671e3664d80ae24fd9ad33214fa9. Read docs/audit/README.md before using it. |

## Frozen acceptance and closure records

| Path | Purpose / dependencies | Integrity and reproduction |
| --- | --- | --- |
| docs/remediation/M-08-M-09-JV/acceptance-v1/ | Original frozen gates, thresholds, case inventory, reviewer instructions, and CI proposal. These define the original authority. | Protected manifest Git blob c4b9ffbde171681b0f617379d689cde0a173e0c03a7095b0059cac8b7d273a2d. Verify with its documented integrity tooling. |
| docs/remediation/M-08-M-09-JV/acceptance-v1.1/ | Owner-approved independent review method and unseen-fixture specification. Depends on original v1 acceptance. | Amendment changes no thresholds and authorizes no sign-off. See AMENDMENT.md, CUSTODY.md, QUICKSTART.md. |
| docs/remediation/M-08-M-09-JV/REPORT.md and scorecards | Historical two-arm FreeLLM joint study on preserved Jina vectors and Atlas Local, not unseen acceptance. | Report records 54 cases per run and exact controls. Its raw cache and journals remain in restricted owner storage. |
| docs/remediation/M-08-M-09-CLOSURE-01/ | Current closure report, acceptance matrix, remediation plan, reproduction, qualification, and candidate review. Depends on checkpoint 03bea108 and original v1 gates. | Four frozen run digests and inputs are checked in REPORT.md; REPRODUCTION.json and other raw receipts are owner-tree artifacts. |
| backend/tests/evals/m09.py, adapters.py, scoring.py, protocol.py | Executable frozen comparator and literal response protocol. | Exact source hashes are in FROZEN-SUBSYSTEMS.json. From backend, use the Offline or Atlas command in REPRODUCTION.md. |

## M-08 and M-09 study records in the owner worktree

The following docs/remediation paths were present in the initial owner checkout. Reports provide summaries; companion patches, traces, verification JSON, source archives, scorecards, and reviewer artifacts remain separate and were not all included in the handover commit.

| Owner-tree path | Purpose and dependencies | Reproduction / handling |
| --- | --- | --- |
| docs/remediation/M-08/ | Dense baseline, PDF chunking, BM25/RRF ablations, cutoffs, and rollback notes. | Report cites the 54-case fixture and local Offline/Atlas commands. Do not promote BM25/RRF. |
| docs/remediation/M-08R2-A/ | Priority routing/follow-up work; R1 counterexample correction; R2 contextual fallback; retrieval recovery and selector review. Candidate patches build on specified prior revisions. | Read each REPORT.md before the adjacent patch. Traces and verification JSON are separate. All remain research; direct latest patches do not apply to HEAD. |
| docs/remediation/M-09/ and M-09V/ | Citation and prompt study, hosted generation verification, comparison review, and acceptance proposal. | Hosted artifacts are historical; no inference in this closeout. Compare all revisions against their recorded fixture/control. |
| docs/remediation/M-09R2-A/ and M-09R2-B/ | Paired answer-policy and evidence-first comparisons, including instructions and reviewer handoff. | Raw requests, review receipts, and provider metadata are controlled owner artifacts. Served aliases are not exact model identities. |
| docs/remediation/M-08-M-09-CLOSURE-01/current-candidate/ and focused-remediation/ | Integrated and focused candidate patches, diagnostic JSON, and reports. | Patch dependency and run outcome are in REVIEW.md/REPORT.md. Raw diagnostics are not a replacement gate. |

## Restricted rehearsal archives

| Existing path | Contents and dependency | Checksum and reproduction |
| --- | --- | --- |
| /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-component-regressions | Latest component report, four dependent/reconstructed patches, lock verification, 40-turn controls, and case traces. | 329 SHA256SUMS entries passed. SHA256SUMS file hash 6aa12f3ab9f8d4a0dc617cd5a53fc53716d34e1750556669a2c164026c5a82c7; REPORT.md hash e13c0f91b942753732810442c60c8d69e41f4f4eb78ed7c920a5b3052ccf157c. Recheck with sha256sum --quiet -c SHA256SUMS, python -B verify.py, then the report's build/local commands. |
| /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-shadow-semantic | Archived-answer stock/sealed comparison and first shadow evaluator. No new generation is in that replay. | Report records its own verifier and receipt hashes. Do not install the sealed instruction. |
| /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-shadow-semantic-v2 | Hardened archived evaluator, assignment ledger, zero-change bounded-admission probe, and frozen receipt checks. | evaluator.py SHA256 800d6ec94d2145e2e35d391e7db4688bae8c9f6ec3a00ca2c893846b1d9d1407; common.py SHA256 b95faaad762b202f1f829e3b28101732f86fce2d373862553ad7e0b479a94ee0. Report verification used 180 manifest entries. No new generation. |
| /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-parent-compiler | Parent packing, tagged-PDF compiler, allocation, authorization and operand diagnostics. | Local synthetic Offline/Atlas evidence. Keep parent continuation disabled; separate from the feasible PDF rejection study. |
| /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-publication | Publication-aware continuation, same-publication neighborhoods, and paired local/full-packet observations. | Offline neighborhood controls include 3/3 misleading same-source associations. See report before using any candidate patch. |
| /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m09-computation-candidate | Deterministic engine checks, binding challenges, signed receipts, and bounded provider diagnostic comparison. | This is local research. No production publication/receipt path, Gemini/Groq qualification, or new inference is authorized by this handover. |
| /home/vittal/Projects/CYPHR-RAG/.m08-m09-jv-private and /home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private | Owner-restricted real-vector cache, study journal, requests, receipts, and review exports. | Do not copy caches, raw provider replies, custody maps, or reviewer-facing keys into Git. Follow the existing custodian workflow only. |
| Owner-held location for 16 held numerical slots | Exact location was not independently resolved in this review. | Preserve the existing owner archive and do not read, print, copy, or index slot contents. |

## Hash and custody rules

- The Git code checkpoint and exact file hashes are in FROZEN-SUBSYSTEMS.json.
- The latest component packet's report and manifest hashes are recorded above; its verifier checks 26 protected hashes, 209 custody entries, and 16 held numerical slots.
- Do not add raw blinded packets, keys, held-slot material, private provider receipts, or raw conversational records to this documentation commit.
- Keep raw/displayed scoring records, reviewer grades, adjudications, patches, and code archives separate; do not infer an independent grade from an automated score.
- The current owner working tree has 13 modified tracked paths and 64 untracked paths from initial inventory. The handover does not stage that general experimental work.
