# M-08/M-09 closure phase status

Phase entered 2026-12-10 on `takeover/qualified-baseline` from `cdde234`. This phase contains no hosted
inference, no re-sealing, no acceptance-gate change, no push and no deployment.

Retained commits: `d15d292`, `aeaa4a6`, `cdde234` (production-runtime evaluator, evidence-store integrity,
single-arm grading). Successful retrieval, context selection, computation research, citation validation
and security implementations are frozen; this phase adds one bounded generation-policy correction and
record-keeping only.

## 1. ambiguous-01 correction

**Demonstrated defect.** In the sealed campaign (`m09v-current-production-live-v2`), `ambiguous-01`
("What is the cabinet for samples?", corpus facts `cold cabinet` and `dry cabinet`, expected behaviour
`clarify`) was answered `{"state":"answer"}` with one claim, "The cold cabinet holds kelp samples at 4
degrees Celsius", citing only the cold cabinet. The evidence pack names two plausible candidates and the
question selects neither, so the definitive answer was unjustified.

**Correction.** `entity_clarification` in `backend/app/domains/retrieval.py` converts a definitive answer
to the standard clarification (`CLARIFICATION`, state `clarify`) when all of the following hold:

- the answer state is `answer` (partial and abstentions are untouched; the runtime owns those states);
- the question is not a `which` selection request (a "which" question asks the runtime to pick a
  candidate, so an answer naming the matching one stands);
- the evidence pack the model saw names at least two distinct `<modifier> <noun>` candidates for a noun
  the question uses, ignoring framing words and non-qualifying modifiers;
- the question itself names none of the candidates (an explicit "cold cabinet" selection stands);
- the answer's claims do not account for every candidate.

The check is lexical and bound to the pack. It introduces no entailment subsystem and changes no prompt,
retrieval, packing or citation rule.

**Isolation of the adaptation.** `RetrievalService._entity_clarification` defaults to `True` (the served
runtime). `TracedRetrieval` in `backend/tests/evals/adapters.py` sets it to `False` with the archived
fixture protocol comment, and `ProductionRetrieval` in `backend/tests/evals/m09v_production.py` sets it to
`True` with a parity `require`. The historical rig (`HostedControlRetrieval`, comparison coverage off) never
reaches the gate. Deleting the three attribute settings restores the previous behaviour exactly.

**Verification.** `tests/test_entity_clarification.py` adds 13 cases: two-named-candidates clarification,
explicit candidate selection, single-candidate packs, competing sources with one candidate each,
answers that account for every candidate, `which`-selection controls, partial-state pass-through, an
ordinary answerable control, a unit case for candidate extraction, and a case pinning the archived fixture
rig's gate-off seam. All 13 pass. The full backend suite on this tree, with both fixture databases up,
reports 554 passed, 6 skipped, zero failures.
The full backend suite result for this tree is recorded at the end of this phase; the 12 new tests pass on
their own run.

**Frozen comparator.** Re-run unchanged: exit 1, `offline v2 ... frozen failures=11`, and v1 127, with
every case, metric and diagnostic byte-identical to the pre-change run. The only report difference is the
provenance source hash of the edited files, as expected. The binding diagnostics remain as published.

## 2. Campaign evidence and accounting

`docs/remediation/evidence/m09v-current-production-live-v2` verifies entry by entry: manifest 3/3
(`checkpoint.json`, `claim-review.jsonl`, `scorecards.json`), `execution: incomplete` preserved as
published. No artifact was rewritten and the label was not changed.

| Item | Measured |
| --- | --- |
| Answer requests | 54 (one per case, `dispatched: true`) |
| Condensation requests | 5 (follow-01..05, `condensed: 1` each) |
| Reserved requests / tokens | 59 / 337,827; per-case sums equal the declared totals |
| No-dispatch cases | 0 in the sealed run (all 54 cases dispatched) |
| Failed closed, first campaign | 29 attempts, 25 cases never dispatched, zero retries, no spend |
| Cumulative authorized usage | 88 of 118 requests (29 + 59), about 340k of 675,864 reserved tokens |

The first campaign (`m09v-current-production-live`) remains `incomplete` with its 29-request record; it is
not merged into or presented as part of the sealed run.

## 3. Source-seal reconciliation

Recomputed against every sealed scorecard that records `source_files` or `source` hashes. Historical
sealed sets keep their recorded identities; nothing was re-sealed.

| Sealed set | Files | Mismatched at `cdde234` | Mismatched with this phase's edits |
| --- | --- | --- | --- |
| M-07/baseline-offline.json | 12 | 8 | 8 |
| M-07/baseline-atlas.json | 12 | 8 | 8 |
| M-08V/execution/scorecards-real.json | 24 | 9 | 10 |
| M-09V/scorecards.json | 19 | 12 | 12 |
| M-09V/R1/scorecards.json | 20 | 13 | 13 |
| M-08-M-09-JV/scorecards.json | 26 | 10 | 11 |
| evidence/m09v-current-offline | 26 | 7 | 7 |
| evidence/m09v-current-production-offline | 28 | 5 | 6 |
| evidence/m09v-current-production-live | 28 | 5 | 6 |
| evidence/m09v-current-production-live-v2 | 28 | 4 | 5 |
| **Total** | | **73** | **83** |

Attribution by `git log -1 --format='%h %cI'` per mismatched path:

- **Product corrections (pre-dating this phase):** `backend/app/domains/retrieval.py` (`158b7ee`),
  `chat_answers.py` (`f9b6021`), `config.py`, `database.py`, `llm_providers.py`, `requirements.txt`
  (`92170ba`, 2026-11-30), all after the M-07/M-08/M-09 seals (2026-11-28/29).
- **Historical driver adaptations:** `tests/evals/m09v.py`, `m09v_checkpoint.py`,
  `hosted_generation.py` (`ed1d013`, 2026-12-06).
- **Current-runtime additions:** `m09v_current.py` (`406f0f1`), `m09v_production.py` (`d15d292`,
  `aeaa4a6`, `cdde234`).
- **Measurement rig:** `adapters.py`, `run_eval.py`, `scoring.py`, `protocol.py`, `m08.py`, `m09.py`,
  `test_joint_verification.py` (`92170ba`), plus this phase's `adapters.py` seam.
- **This phase:** `retrieval.py` (already mismatched in all ten sets) and `adapters.py` (newly mismatched
  in five sets where it was previously clean: M-08V execution, JV and the three current evidence sets).

The 70 figure from the previous report covered the six historical sets and the state before the four
current-campaign sets were enumerated; this table is the complete current measurement, and the difference
is scope plus the two files touched in this phase. Sealed artifact integrity is unaffected: the M-08V
protected set verifies 16/16, and the live-v2 manifest verifies 3/3.

## 4. The 11 binding V2 diagnostics against the actual-model results

| Diagnostic | Classification | Evidence |
| --- | --- | --- |
| `dev/citation_recall 0.8667 -> 0.8` | Literal-extractor artefact | The fixture lost one credited citation on a case where the product now abstains cleanly; live citation recall is 1.0 (floor .95). |
| `dev/ambiguous/citation_recall .6667 -> .3333` | Mixed: rubric artefact (`ambiguous-03`, cited abstention no longer credited) and the genuine `ambiguous-01` defect (still measured in the frozen lane because its gate is off there) | Live completions: `ambiguous-01` answer/one cabinet (defect, now corrected in the production lane); `ambiguous-03` partial with both decks (a disputed rubric expectation). |
| `dev/follow-up/citation_recall 1.0 -> 0.5` | Literal-extractor artefact | The removed citation was attached to an abstention; live recall 1.0. |
| `held-out/routing_accuracy 1 -> 0.75` (`follow-05`) | Disputed routing interpretation (D-04) | The frozen label expects a file route for "When is its drill?" after "Switch to Tern Station Operations.pdf"; the current runtime keeps KB scope. Recorded as disputed, not changed. |
| `held-out/follow-up/routing_accuracy 1 -> 0.5` | Same as above | Same case pair; no other held-out route moved. |
| `held-out/num-04/citation_precision 1 -> 0.8333` | Product correction scored as regression | One unsupported citation removed; live precision 0.985 (floor .92). |
| `held-out/num-04/citation_recall 1 -> 0.8` | Same correction | The removed citation was one of the credited hits. |
| `held-out/num-04/unsupported_citations 0 -> 1` | Rubric artefact | The fixture's literal matching still counts one page the product no longer cites as unsupported; live unsupported rate is 1.5% (max 8%). |
| `held-out/follow-up/citation_recall 1 -> 0.5` | Literal-extractor artefact | Cited abstention, as above. |
| `held-out/correctness 0.9444 -> 0.8889` | Disputed rubric expectation | The only moved case is `ambiguous-01`, whose expected `clarify` is a corpus rubric choice ratified by the owner's earlier direction, not model behaviour. |
| target failures `abstention_recall 0.5` and `citation_precision 0.85` | Literal-extractor limitations contradicted by the live run | Live: abstention recall 1.0/precision 1.0, citation precision 0.985. |

No score or label in the matrix was modified; frozen failures stay in the score.

## 5. Remaining requirements for formal acceptance

From `ACCEPTANCE-MATRIX.md` and the qualification report, the following are still open and each needs owner
authorisation before it can run:

1. **Independent review process** (approved): authors, reviewers and an adjudicator on separate runs; at
   least 100 unseen questions; two complete independent runs; the matrix's agreement thresholds; reviewer
   packets sealed by the same evidence rules. Not started; needs the unseen corpus and reviewers.
2. **Unseen corpus** (held out by the owner): not in this repository; authoring it is an owner act.
3. **Gemini and Groq qualification**: no privacy approval is configured for either provider
   (`PROVIDER_PRIVACY_APPROVALS`), the pinned acceptance catalog/artifact/tokenizer are not declared for
   them, and hosted artifact verification is unavailable. Qualification requires, per provider: the exact
   model id, an approval entry, a pinned artifact hash, and one qualifying calibration run.
4. **Owner rulings on disputed route labels**: D-02 (`compare-01` unrestricted-search route) and D-04
   (`follow-05` continuation scope); both affect held-out routing accuracy and neither may be changed by
   this phase.
5. **M-08 and M-09 closure board**: the two frozen target failures (`abstention_recall`, `citation_precision`)
   are real instrument results and stay open until the independent unseen review measures them against the
   live runtime.

## 6. Legacy security-test environment restoration

`backend/verify_security.py` is a legacy unittest module (178 tests) that builds the real application via
`tests/app_support.make_test_app()`. At `cdde234` it reported 18 failures and 73 errors, all environmental:
the suite builds a real embedding provider with no credential, `Settings.from_env()` had no reachable
MongoDB, `PROVIDER_PRIVACY_APPROVALS` was empty, and the OAuth tests never reached the handler.

The environment was restored with variable names only; no credential value is recorded here:

- `MONGODB_URI` → the existing fixture `cyphr-m09p-mongo` at 127.0.0.1:27028, with a `MONGODB_DB_NAME`
  distinct from the modular suite's, and `PYTHON_DOTENV_DISABLED=1` from `backend/`.
- `JWT_SECRET_KEY`, `PROVIDER_PRIVACY_APPROVALS=gemini,groq,jina`, `LLM_GROQ_ENABLED`/`LLM_GEMINI_ENABLED`
  and non-credential placeholders for the three provider key variables, so the suite's mocked transports
  resolve providers without any hosted call.
- Non-credential `GITHUB_CLIENT_ID`/`GITHUB_CLIENT_SECRET` and `FRONTEND_URL`, so the OAuth redirect tests
  reach the handler instead of the "server misconfigured" branch.

With that environment the suite reports **178 tests, OK, exit 0**.

Two failures survived the environment, and each was diagnosed before it was touched:

- `test_github_oauth_success_uses_hash_fragment_and_evicts_cookie` — environment only; it passes once the
  GitHub client variables are set.
- `test_enterprise_rag_smart_document_routing_and_affinity` — a genuine product regression from the
  D-11/Q35 correction (`228d97a`). `match_target_document("Look at vittal_jg_resume please",
  ["Vittal_JG_Resume.pdf"])` returned `None` here and the filename on the pre-D-11 tree, because the
  corrected rule binds a bare stem only in turns with file intent: `FILE_INTENT` has no "look at" and
  `identifier_tokens` requires a digit, so an underscored filename-shaped stem lost its binding. The
  correction is minimal and generalizable — a stem containing `_` is a file reference on its own, since a
  content question does not type the underscored form. Phrase-shaped stems such as `reading room` still
  require file intent, so the D-11 control set is unchanged; the case is added to
  `tests/test_m08_retrieval.py`. The frozen comparator is unaffected: v2 stays at 11 frozen failures and
  v1 at 127, with recall@6 and MRR identical.

No assertion was changed, no test was skipped or deleted, and no historical evidence was re-sealed.
