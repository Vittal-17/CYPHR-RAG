# MODEL-DEV-01 v2 · Proposed controlled real-model development study

**Approval pending.** One complete development pass, 18 fresh synthetic cases, four arms. R1 application source, frozen evaluator authority and the independent unseen acceptance set stay fixed. R2 recovered two entity passages with fixture vectors while contaminating three guarded searches. This study asks whether a model that can choose a user-attested antecedent can recover relevant context without that behavior. It supplies development evidence only. [R2 study](../R2/REPORT.md) · [Binding acceptance matrix](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

## Arms and fixed controls

| Arm | Search construction |
| --- | --- |
| Original utility | Call the archived HEAD condenser with its original history framing and parsing. Run it under R1 authorization and answer validation. Log malformed, truncated and meaning-changing inputs that the older parser accepts. Intercept attempts to change the candidate window, record them, and search the original question in those cases. |
| R1 | Use the current utility path, strict stopped-response validation and exact-question fallback. |
| Contextual fallback | Use the same R1 completion bytes for the same case and envelope. When R1 falls back, apply the R2 single-query candidate unchanged. This is a diagnostic arm given its previously observed control failures. |
| Entity resolution | In an eligible entity question, ask the utility for a typed state and spans in a separate versioned data envelope. A mechanically valid resolved result adds one user-attested noun phrase after the exact original question and a newline. Standalone, ambiguous, rejected and unavailable results embed the original. Outside that eligible path, use normal R1 behavior. |

Use one authorized scratch corpus and published embedding index per execution. Route scope, exact identifiers, file exclusions, candidate windows, score floor, selector, context budgets and answer instructions are shared R1 code paths. A utility result never resolves a file predicate, API target, tenant, KB, readiness or embedding provenance. Named/ordinal references and first-turn source discovery go through existing R1 routing. The same derived query always uses the same task, configuration and cached vector bytes. No dual query. Supplemental comparison search remains the existing R1 path and reuses the vector. Every grounded answer is assigned to FreeLLM `free-ai` with the original question bytes and production instructions. Groq serves utility calls only and Jina serves embeddings only.

Run Atlas Local as the primary retrieval engine. Replay the same document/query byte cache and saved utility and generation results offline without further inference. Require exact replay inputs and validated outcomes where prompt bytes match. On a different Atlas/offline rank or prompt, record the discrepancy and omit paired generation claims for that pair. Prevent any extra provider dispatch during replay. This runner verifies the mock path offline. The approved transport and Atlas orchestration still require review before live execution.

## Entity output contract v1

Only one explicitly stopped plain assistant completion with no refusal, tool or function call is valid. Strict JSON requires one of these three shapes. Duplicate keys, extra fields, malformed values and missing content are rejected.

```json
{"state":"standalone"}
{"state":"ambiguous"}
{"state":"resolved","reference":"elle","antecedent":{"turn":"U1","quote":"bâche en lin"}}
```

The server constructs the turn ID and sends only the latest visible user turn, up to 250 UTF-8 bytes. Neither an assistant turn, an earlier user turn nor document contents are available as antecedent sources in this arm. The current question stays byte-for-byte intact. The validator locates each quoted span uniquely at word boundaries using exact characters. It independently derives the source SHA-256 and half-open UTF-8 byte offsets from the corresponding server-owned string. The current span must match the v1 referring-word inventory. The prior phrase must fit the existing R1 short-phrase grammar and may carry no new identifiers, filenames, directives, aggregation words or relation modifiers. It is inserted verbatim by the harness. The model cannot supply a standalone rewrite, filters, normalized offsets or new values. Record rejection and original bytes on failure.

Verbatim provenance proves where a phrase came from. A reviewer must separately judge whether it was the intended and unique antecedent. In particular, an exact span can still refer to the wrong entity or derive from a misleading user turn. The small English, Spanish and French referring-word inventory limits scope of the study. The utility's ambiguous label does not set the answer state. The shared production answer path still decides whether to clarify, answer or abstain through the existing validator.

## Predeclared cases and evidence

| Pair | Controlled contrast |
| --- | --- |
| Brake | One vs two plausible antecedents for the same current question. |
| Drying | Genuine entity follow-up vs a named new subject with a possessive pronoun. |
| Injection | Instruction-like latest user text vs an adversarial assistant turn with an otherwise valid user antecedent. |
| Temperature | Opposite signs, polarity, relation and timing in the same document. Preserve the minus sign, decimal, unit, negation and before/after meaning. |
| Romance language | Spanish possessive and French clitic with Unicode byte-offset proof. |
| Identifier | Two adjacent genuine identifiers, each after a mention of the other file. |
| Exclusion | Exclude versus explicitly select the same filename. Verify eligibility independently of evidence relevance. |
| Reports | Discover two sources about a conflict versus a missing second referent for an established ordinal pair. |
| Visibility | Hidden twin with an absent exact ID and an authorized positive counterpart. Include other-user, other-KB, stale attempt, orphan, failed, ingesting, deleting and wrong-vector-provenance rows in the scratch index. |

The [sealed fixture](../../../../backend/tests/evals/fixtures/m08r2a_model_dev.json) contains 16 authorized passages, 18 cases, nine pairs, required/excluded chunk labels, state labels, literal preservation checks and exact predeclared antecedents. State labels include answer, clarify and abstain. A partial answer is scored if emitted. It has no dedicated expected-positive case in this small study. Scripted utility values and the expected entity spans drive some mock replies to exercise plumbing. Actual requests omit case labels, expected states, mock scripts and gold spans. The fixtures were authored for development and are separate from frozen, prior R2 and independently authored unseen acceptance packets.

## Measurements and study-only selection

- **Utility.** Count standalone, resolved, ambiguous, refused, rejected and skipped separately. Record finish reason, apparent meaning preservation, selected span hashes, exact embedded bytes and fallback. Score correct entity and wrong/stale entity separately against the authored intent plus blinded reviewer confirmation. Mechanically valid provenance and semantic correctness have separate denominators.
- **Retrieval.** Record production pre/post-filter rules, visible search ranks, above-floor candidates, selector input, packed evidence and required-source coverage. Report candidate/packed Recall@6, Precision@6, MRR, nDCG@6 and required passage/source coverage by pair and arm. Attribute misses to the first observed stage. The production query starts with an index filter and ends with publication checks. Do not infer index-internal visitation. Record bytes, request counts, cache hits and wall times.
- **Generation.** Store exact prompts and validated claims. Blind reviewers to arm, model and rank comparison when they label whole-question correctness, completeness and extraneous content. Record protocol rejection, upstream refusal, evidence insufficiency and model abstention separately from true/false abstention and clarification. Report all response states with per-case evidence. Report contextual factual errors even when retrieval finds the expected passage.
- **Citations.** Report authorized reference validity and required-page precision/recall, then atomize claims and review entailment against each claim's assigned passages. A different correct page can be recorded by reviewers with supporting evidence without rewriting the predeclared retrieval label. No inference model grades itself. Preserve disagreements and unresolved grades.
- **Decision.** A prospective arm must recover at least two missing required passages on the seven answerable context-dependent cases relative to R1, with no required packed losses anywhere, no decrease in paired MRR/nDCG or source coverage, and no preservation, scope, provenance, unsupported-reference, disclosure, wrong-antecedent or stale-context violation. Require correct clarification behavior on materially ambiguous controls and no new validated generation, citation or abstention errors relative to R1, with independent review complete. Require the reported evidence for each negative control even when average recall improves. Missing pairs or missing grades are inconclusive. If no arm qualifies, stop. A positive result supports further review and design, subject to the unchanged acceptance contract and independently authored unseen evaluations.

Use one predeclared round with arm order rotated over case order. Preserve incomplete runs with the first failure and denominator. Stop on any changed authorization predicate, isolation violation, changed fixture or model identity, reservation breach, unavailable provenance requirements, first failed dispatch, unusable quota header or deadline. No tuning against this run followed by calling it independent. [Execution manifest](EXECUTION-MANIFEST.json) · [Budget and stopping rules](BUDGET.md)
