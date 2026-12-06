# CYPHR RAG — Engineering Closeout and Agent Handover

**Prepared:** 6 December 2026
**Repository branch:** feat/enterprise-rag-modernization
**Code checkpoint reviewed:** 03bea108751c0cec156f372fa6d5f710d6dbd486
**Decision:** M-08 and M-09 are open. The incumbent at the code checkpoint remains the only accepted implementation. No candidate in the working tree or archive is promoted by this handover.

This is the entry point for the next coding agent. It records the product, architecture, roadmap, measured evidence, repository state, frozen artifacts, and the next safe work. Read this file first, then the linked [architecture](docs/handover/ARCHITECTURE.md), [milestone status](docs/handover/MILESTONE-STATUS.md), [scoreboard](docs/handover/PERFORMANCE-BASELINES.md), [experiment history](docs/handover/EXPERIMENT-HISTORY.md), [defects](docs/handover/OPEN-DEFECTS.md), [frozen subsystem register](docs/handover/FROZEN-SUBSYSTEMS.json), [artifact index](docs/handover/ARTIFACT-INDEX.md), [reproduction notes](docs/handover/REPRODUCTION.md), and [next mission](docs/handover/NEXT-MISSION.md).

## 1. Project identity and vision

CYPHR is a multi-tenant retrieval augmented generation product. It lets a user create a knowledge base, ingest documents, ask questions against an authorized document scope, and receive answers with server-validated source references. The modernization goal is a secure, operable product whose retrieval, answer quality, citations, privacy, and deployment behavior can be demonstrated with repeatable evidence.

The repository contains a React/Vite client, a modular FastAPI service, MongoDB-backed identity and conversation data, and Atlas Vector Search or an offline local adapter for vector retrieval. M-01 through M-14 describe the engineering program. Security, tenant isolation, reproducibility, and the written acceptance gates are product requirements, not optional cleanup.

## 2. Original modernization roadmap

The complete milestone titles and contracts are in [the roadmap](docs/audit/13-REMEDIATION-ROADMAP.md); the validation record is in [the validated roadmap](docs/audit/validation/06-VALIDATED-REMEDIATION-ROADMAP.md). The original audit is a historical snapshot from 25 November 2026 at commit 8295d4e3, not a current code assessment; see its [provenance note](docs/audit/README.md). The status distinctions are important:

- M-01 origin allowlist, CSRF, OAuth takeover prevention, and proxy hardening; explicit complete/verified record exists.
- M-02 session revocation and HttpOnly cookie-first authentication; explicit complete/verified record exists. M-02b provider privacy/quota is a separate complete/verified workstream.
- M-03 database indexes, immutable identity, multi-KB schema, and migration; M-03R4 has an explicit complete/verified record.
- M-04 hardened ingestion, M-05 atomic chat persistence, M-06 modular backend/lifespan DI, and M-07 golden evaluation/harness have implementation and evidence artifacts. A matching explicit milestone acceptance verdict was not found in the reviewed records; do not infer formal acceptance from the existence of tests or reports.
- M-08 hybrid retrieval, score gating, chunking, provenance, and scope is open.
- M-09 deterministic citation verification and prompt-injection hardening is open.
- M-10 provider resilience, streaming, utility model flexibility, and caching has no accepted completion record.
- M-11 frontend UX, session synchronization, CSP cleanup, and citation excerpts has no accepted completion record.
- M-12 supply-chain pinning, container hardening, Caddy parity, and CI upgrades has related OCI/beta work, but no M-12 acceptance verdict.
- M-13 observability, privacy alignment, and disaster-recovery tooling has no accepted completion record.
- M-14 optional formats, local models, and OCR is explicitly downstream of the foundations.

Do not let adjacent beta readiness or patch history substitute for milestone sign-off. The roadmap report explains the objective and acceptance checks for every M-01 to M-14 milestone.

## 3. Complete system architecture

The committed checkpoint uses a React 18/Vite/Tailwind frontend and FastAPI backend. The backend is split into API routers and domains for identity, knowledge bases, ingestion, document registry, retrieval, conversations, chat answers, and FreeLLM beta/quota. Shared configuration, lifecycle, persistence, security, provider, and embedding code sits in the core/root modules. MongoDB stores user, KB, document, session, and conversation state. Atlas Vector Search is the managed retrieval path; a local/offline adapter supports reproducible synthetic evaluation.

Document ingestion extracts PDF text and page spans, chunks it, computes embeddings, and records provider/model/dimension provenance plus publication status. Retrieval applies user, KB, requested document, readiness, and publication constraints before ranking. Answer validation accepts structured output and resolves citations against server-owned evidence references; a model cannot create an authorized citation merely by inventing an identifier. The committed checkpoint has no verified arithmetic/computation answer path.

For module ownership, request flow, and data boundaries see [architecture and trust boundaries](docs/handover/ARCHITECTURE.md). For the audit's broader inventory, security, quality, operations, and target design see [docs/audit](docs/audit/).

## 4. Provider strategy

The committed model registry includes Gemini 2.5 Flash and Gemini 3.5 Flash-Lite, Groq openai/gpt-oss-120b, Jina embeddings v3 at 768 dimensions, and a FreeLLM alias for the restricted beta path. Runtime enablement and quotas are configuration-controlled. Registry presence does not mean every provider is enabled, available, qualified, or approved for hosted use.

Keep model calls behind existing provider abstractions. Preserve the static trusted system instructions and pass user questions, history, filenames, and retrieved document text as untrusted data. Do not add provider calls, credentials, network access, or inference to offline evaluation. Provider artifact revisions for historical hosted studies were not independently verified; the archived scores are diagnostics, not proof that a current alias returns the same model.

## 5. Development environment

The expected project qualification baseline is Python 3.12 (the cited historical qualification used 3.12.16), Node 26.14.0/npm 12.2.3, and a local Atlas-compatible fixture when running Atlas-mode evaluations. In the current shell, the available environment reported Python 3.14.10 and pypdf 6.16.2; this does not match the stated qualification baseline or required pypdf >=6.21.4. Do not call a run on this shell equivalent to the pinned qualification environment.

Backend settings are listed in backend/.env.example. Names include MongoDB connection/database/collection and timeout/pool settings, JWT settings, Jina key/model, Gemini and Groq keys/enabled flags, and FreeLLM enabled/quota settings. Values are deliberately not copied into handover documentation. Use synthetic local data and the repository's documented dotenv-disabled test setup for qualification.

Local Mongo-compatible ports documented by the project are 27028, 27029, and 27031. The compose file is for the app; no tracked start/stop script for all local services was identified. See [reproduction and environment notes](docs/handover/REPRODUCTION.md).

## 6. Git and repository state

The reviewed code checkpoint is 03bea108751c0cec156f372fa6d5f710d6dbd486 on feat/enterprise-rag-modernization, tagged checkpoint/beta-depsec-v1, with parent 6ce40ae. The branch has no configured upstream. The current task adds only handover and reviewed closeout documentation in a local commit; no push, deployment, or hosted inference is authorized.

The initial checkout already contained owner changes: 13 modified tracked files and 64 untracked paths. They include retrieval/answer-generation candidate code, evaluation scripts and fixtures, historical patches, audit documents, and evidence. These changes are not part of the incumbent commit. In particular, the dirty lifecycle.py imports EvidenceFirstAnswers unconditionally and passes an instance into RetrievalService. This is an uncommitted behavior change without a verified default-off flag. Preserve it as owner work, but do not treat the dirty worktree as an incumbent runtime or stage it into the documentation commit. The archived rehearsal profile reports its experimental flags off; that does not establish the current dirty runtime's flag state.

Review and verify the exact final git status and documentation commit reported alongside this file. The incoming agent must begin from a clean, explicitly selected snapshot or isolate the existing owner work before changing runtime code. See [repository and artifact inventory](docs/handover/ARTIFACT-INDEX.md).

## 7. Complete M-08 history

Original dense retrieval on the synthetic frozen fixture reported Recall@6/@12 .9896, MRR .9688, nDCG .9449, and multi-document coverage 1.0. Those results do not close M-08: the frozen acceptance comparison still has retrieval/routing issues and two absolute runner misses. BM25/RRF and diversity work were evaluation-only; results from different M-08 revisions are not interchangeable.

The .53 abstention cutoff came from one development abstention and zero held-out abstentions. It is not evidence of production-quality answerability. The feasible parent compiler achieved 1,200/1,200 oracle allocations versus 639/1,200 equal-share allocations, but it rejected 13/13 independent nonblank PDFs. Parent continuation fails Q11. Keep that compiler and continuation path off.

The latest component packet separately reports source-scope and citation-intent gains, optional child fallback behavior, an introductory source restriction fix for Q28, and several remaining counterexamples. Candidate results are isolated experiments and do not replace the binding offline/Atlas comparator. The exact evidence and disposition are in [open defects](docs/handover/OPEN-DEFECTS.md) and the private rehearsal packet identified there.

## 8. Complete M-09 history

The frozen v2 comparison remains red. The later M-09 shadow semantic study reported strict correctness 20/24 in both arms, state 23/24, faithfulness 31/33 stock and 30/30 sealed, citation precision 23/27 versus 25/26, citation recall 21/24 versus 23/24, and unsupported/unresponsive citations 4/27 versus 1/26. Clean abstention was 3/3 in the sealed arm. These are exposed research diagnostics, not acceptance: the corpus is small, independent semantic grades are absent, and the sealed instruction is not to be installed.

The computation candidate reports 14,779/14,779 engine checks, 22/28 fresh answerable bound-computation cases correct, 15/15 withholding cases, and 40/40 adversarial boundary probes withheld, with six unsupported-phrasing misses. This code is not in the committed checkpoint. M-09R2B reported provisional paired FreeLLM results of 12/16 correctness in each arm and candidate state 14/16; alias revision is unknown and no independent semantic grades exist.

No historical study approves a new gate, runtime promotion, beta activation, or milestone completion. See the separate [scoreboard](docs/handover/PERFORMANCE-BASELINES.md).

## 9. Current performance scoreboard

The latest binding receipts report 42 relative diagnostics and two absolute failures, with zero isolation violations; citation precision 51/59, recall 51/64, unsupported 8/59, clean abstention recall 3/6 and precision 3/10. This is the current stock result under the later comparator inventory. The latest component packet also reports literal correctness 34/54 stock to 35/54 on one isolated component study. Parent modes retain 16/24 evidence groups and 15/20 full cases; computation-only and combined controls retain 11/11 positives plus 6/6 negatives.

An earlier closure matrix at the same code checkpoint records v2 citation precision 51/60 (.85), citation recall 51/64 (.7969), unsupported citations 9/60 (.15), and clean evidence abstention recall 3/6 (.50) and precision 3/10 (.30), with 11 diagnostic keys and two absolute misses per engine. Later evaluator inventory added diagnostic classes and changed the citation denominator; preserve both versions with their own manifests and do not present them as the same report.

Full metrics, denominators, historical baselines, and their permitted interpretation are in [performance baselines](docs/handover/PERFORMANCE-BASELINES.md).

## 10. Exact acceptance requirements

M-08/M-09 remain bound to the frozen comparator and the original published targets. Key floors include Recall@6 and @12 >= .85, MRR >= .70, nDCG@6 and @12 >= .75, multi-document coverage >= .90, clean evidence abstention precision >= .90 and recall >= .95, zero citations on abstentions, citation precision >= .92, citation recall >= .85, unsupported citation rate <= .05, claim faithfulness >= .95, unsupported atomic claims <= .05, and semantic correctness/completeness >= .88. The frozen runner explicitly checks selected absolute targets; all documented floors and security/invariant checks still apply.

M-07's 54-case, 13-category, two-split fixture and isolation probes remain binding. M-08 must close before M-09. M-09 closure also requires independent unseen evaluation and semantic review; passing substring/reference validation alone does not demonstrate entailment or completeness.

The owner-approved v1.1 supplement approves the independent-review method and unseen-fixture specification only. It requires at least 100 unseen questions, including at least 20 balanced unanswerable questions, at least 10 same-document and 10 cross-document comparison/conflict questions, and the original category minima. Two reviewers and a third adjudicator are required; raw agreement must be at least 80% and Gwet AC1 at least .67. No such grades, reviewers, or adjudications were found. D1 remains approved and D4 is proposal-only; do not infer any additional approval.

Actual Gemini/Groq target qualification remains pending. For each intended model/configuration, pin the served artifact or record acceptable identity evidence; run two complete independent end-to-end evaluations with the unchanged scope, prompt, validator, and answer state; report every case, metric denominator, latency, usage, provider/protocol failures, and exact prompts; and complete independent semantic review. A provider alias by itself is not model identity.

See [acceptance matrix](docs/remediation/M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md) and the approved [v1.1 amendment](docs/remediation/M-08-M-09-JV/acceptance-v1.1/AMENDMENT.md).

## 11. Outstanding product defects

The immediate defects include unresolved file-scope follow-up routing, ambiguous/multi-source retrieval, ranking and context-selection misses, clean abstention failures, unsupported or incomplete responses, and citation omission/overcitation. The latest component packet adds Q11 unsupported parent continuation, Q12 repeated evidence ID rejection, Q14 missing-pressure candidate surfaced as answer, Q18 line-joined quote rejected by literal validation, Q28 fixed only under an introductory source restriction, Q34 correct withholding scored as failure by the frozen legacy rubric, and Q35 “reading room” ambiguity still selecting the wrong content source.

One historical report's improved or protected subset is not proof of end-to-end closure. Route, evidence selection, answer state, reference validity, citation relevance, entailment, persistence, and browser replay need separate checks. See [the defect register](docs/handover/OPEN-DEFECTS.md) for the case-level dispositions and safe next work.

## 12. Frozen subsystem register

Protected artifacts include the M-07/M-08/M-09 frozen evaluator and fixture, published gate definitions, accepted v1 and v1.1 review materials, original baseline receipts, privacy/credential boundaries, custody manifests, and source/prompt/retrieval contracts. The latest packet reports 29 whole-file locks, 14 retrieval functions, 22 unchanged service functions, 209 custody entries, 26 protected hashes, and 16 held numeric slots. Keep the numeric slots and blinded materials sealed; do not print, commit, relabel, or modify them.

The precise paths and hashes verified for frozen committed sources and the private shadow evaluator are listed in [FROZEN-SUBSYSTEMS.json](docs/handover/FROZEN-SUBSYSTEMS.json). Re-run the matching manifest verifier before any authorized change. Do not use a broad patch or formatter across protected files.

## 13. Rejected approaches and lessons

- Do not enable the combined candidate: its latest strict result is 28/39 versus 33/39 for stock.
- Do not promote arithmetic or computation from isolated component controls; the full parent path remains unsupported and the candidate is uncommitted.
- Do not install sealed answer instructions from the shadow study.
- Do not treat BM25/RRF or diversity as production behavior; their runs were evaluation-only.
- Do not accept parent compilation or continuation: independent PDFs were rejected and Q11 remains unsupported.
- Do not diversify sources without a relevance guard. Three of three same-publication neighborhood controls introduced a misleading nearby fact; no hosted false-association rate was measured.
- Do not admit a source on one shared word alone. Cached selector tests showed a high-scoring filing note could displace the relevant supplier when topical admission used a loose cue.
- Do not reindex parent records expecting better ranking: the parent study found no added ranking or coverage gain from reindexing.
- Do not expand every child to its parent. It increases context and still does not prove semantic completeness; parent-enabled modes are 16/24 evidence groups and 15/20 full cases, and the compiled-PDF candidate rejected 13/13 independent nonblank PDFs.
- Do not use equal-share packing when evidence costs differ. The feasible allocator measured 639/1,200 under equal share versus 1,200/1,200 oracle, but the oracle result did not validate PDF compilation or continuation.
- Do not treat deterministic atom counts, exact quotes, citation overlap, or a complete-looking schema as semantic completeness. Q14 and Q18 show state/quote failures; the actual-model reviews still require human grades.
- Do not enforce a new semantic-review gate before the approved reviewer set, sealed unseen cases, and adjudication workflow exist. The v1.1 method is approved, but no grades or agreement measurements exist.
- Do not use twelve-row answer examples as proof of a six-row retrieval fix. The widened context showed that a missing station passage can change an answer; the latest admission probe changed zero of seven historical frames.
- Do not silently revise frozen denominators, scoring, or categories to improve the result. Q34 demonstrates a rubric mismatch; preserve its historical score and propose any rubric change separately.
- Do not infer model identity from a provider alias. Archived FreeLLM revision and Jina artifact provenance are not fully verified.
- Do not combine scores from different frozen revisions, protocols, hardware, providers, or fixtures.
- Do not repeat readiness-only review cycles without a bounded defect, a stage trace, a candidate hypothesis, and a named acceptance check. A readiness score or report cannot replace a repair and a reproducible gate run.
- Do not use a candidate patch just because it applies to a reconstructed lane. All four latest direct patch checks fail against the actual committed checkpoint; two need reconstructed sources and two target files absent from HEAD.

## 14. Security, privacy, and operating constraints

Preserve tenant/KB/document scope before vector search and after retrieval, server-owned session and citation identity, readiness/publication checks, static system instructions, untrusted treatment of user and document text, zero citations on abstention, provider privacy/quota controls, and the existing synthetic-only beta restrictions. Do not bypass provider quotas or enable paid/external inference. Never copy secret values into docs or commits. Keep credential values out of command output and do not inspect private key content.

This handover performs no push, deployment, hosted inference, external messaging, or changes to owner evidence. Live Atlas verification was unavailable in this session because Docker access was denied. Historical Atlas receipts are archived evidence and must not be described as a fresh run. See [security and privacy audit](docs/audit/04-SECURITY-AND-PRIVACY.md) and the [reproduction notes](docs/handover/REPRODUCTION.md).

## 15. Artifact and evidence index

- Roadmap, design audit, validation and evidence: [docs/audit](docs/audit/), with [snapshot provenance](docs/audit/README.md).
- Frozen baseline and acceptance: docs/remediation/M-08-M-09-JV/acceptance-v1 and its v1.1 supplement.
- Binding closure review and matrix: [M-08/M-09 closure packet](docs/remediation/M-08-M-09-CLOSURE-01/).
- M-08 R2-A and M-09 R2-A/R2-B study reports: docs/remediation/M-08R2-A, docs/remediation/M-09R2-A, docs/remediation/M-09R2-B.
- Historical M-08/M-09 reports and patches: docs/remediation/M-08*, docs/remediation/M-09*.
- Experiment-by-experiment chronology: [M-08/M-09 experiment history](docs/handover/EXPERIMENT-HISTORY.md).
- Latest component regression packet: private rehearsal path /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-component-regressions. Its integrity manifest was verified. The packet is intentionally not copied into this repository.
- Latest semantic shadow report: private rehearsal path /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-shadow-semantic-v2.
- Owner-held artifacts and blinded numeric slots remain in their source archive and were not changed.

See the [artifact index](docs/handover/ARTIFACT-INDEX.md) for exact committed paths, hashes, and handling notes.

## 16. Next development priorities

1. Establish a clean, isolated worktree from an explicit approved base; keep the current owner work intact.
2. Resolve why the dirty lifecycle change imports candidate answer code without a default-off control. The owner must choose whether to revert, flag, or isolate that candidate before it can be considered.
3. Reproduce the frozen offline comparator in Python 3.12.16 from a clean checkpoint and record the exact command, environment, output digest, and expected red result.
4. Reconcile the candidate patches against the exact target base. Do not force-apply the four patches that fail against HEAD.
5. Prioritize retrieval scope and ranking defects, preserving all historical gates and security controls.
6. For each candidate change, run focused offline tests, exact frozen replay, isolation probes, and paired metrics. Only run Atlas when the authorized local fixture and qualified environment are available.
7. Continue owner-approved independent unseen-set custody and blinded review. Do not run hosted calls or reveal held slots.
8. Keep M-08 closure ahead of any M-09 promotion or M-10 start.

The detailed incoming-agent checklist is [NEXT-MISSION.md](docs/handover/NEXT-MISSION.md).

## 17. First session for the incoming agent

Read this handover and every linked acceptance document. Then inspect git status without changing it. Confirm the branch and code checkpoint, identify owner changes, and start an isolated worktree or ask the owner to select the intended runtime tree. Verify frozen manifests before analysis. Run only offline, synthetic, authorized commands until the environment and scope are explicit. Write down a plan with the failing case IDs, a narrowly scoped hypothesis, affected protected paths, and the exact gates to rerun.

If the dirty lifecycle candidate is present, treat it as unaccepted owner work. Do not claim the checkout reflects the committed incumbent, and do not make a release decision from that dirty runtime.

## 18. Definition of done

The closeout handover is complete when its files are committed locally, links and hashes are checked, pre-existing owner work is preserved, and the final report gives the branch, commit, file inventory, checks, dirty status, and blockers. M-08/M-09 are not done by this documentation commit.

M-08/M-09 themselves are done only when every original gate and invariant passes or has an individually approved, versioned disposition; the required unseen evaluation and independent semantic review are complete; the results are reproducible on qualified offline and Atlas Local configurations; and the owner signs M-08 before M-09. Until then, keep candidate behavior off and do not enter M-10.

## 19. Unknowns and owner decisions

- The current uncommitted lifecycle integration has no verified default-off switch. Owner disposition is needed before it can be run as a candidate safely.
- The latest packet's 16 held numeric request slots are preserved, but the exact owner-held request archive path was not independently resolved during this review.
- Live Atlas replay could not be run because Docker API access was denied. Historical Atlas runs remain archived.
- This shell does not match the Python/pypdf qualification baseline.
- No independent unseen-set grades, reviewer appointments, adjudications, or target-stack acceptance runs are available.
- Exact revisions for some hosted provider aliases remain unverified.
- Routing semantics for follow-05 and the “reading room” stem, and the frozen rubric outcome for Q34, need owner disposition without erasing original scores.
- M-04 through M-07 have evidence artifacts but no explicit matching acceptance verdict in the reviewed set.

The complete open-decision list and evidence provenance are in [the defect register](docs/handover/OPEN-DEFECTS.md) and [acceptance matrix](docs/remediation/M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md).

## 20. Handover completion summary

This document records the incumbent code checkpoint, the red M-08/M-09 gates, the accepted limits of historical research, and the safe next work. A separate final closeout message records the actual documentation commit SHA and exact files, so this file does not claim its own commit identity.

**Current milestone status:** M-08 open; M-09 open.
**Promotion status:** no candidate approved.
**Operational status:** no push, deployment, or hosted inference performed.
**Owner data:** existing working-tree and private evidence preserved.
