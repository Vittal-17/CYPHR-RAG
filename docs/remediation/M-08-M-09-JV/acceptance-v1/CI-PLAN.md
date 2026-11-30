# Proposed CI and local acceptance plan v1.0

**Review only. No workflow, branch protection or gate has changed.**

## PR and merge gate

`backend-qc` runs the legacy backend security and provider privacy tests, then the M-07 scoring tests and the M-09 offline gate. The unified `ci-gate` requires successful frontend, backend and Docker jobs. The current offline M-09 step returns 1. The local Atlas command returns 1 on the same frozen v2 requirements. V1 is a paired diagnostic, and an isolation failure in either protocol blocks the job. [Current workflow](../../../../.github/workflows/ci.yml)

After owner approval of this plan, propose the following narrow edit in `backend-qc`. Keep the existing offline step, its commands and the unified job's `needs` and result checks unchanged. Insert the invariant step after provider privacy and before the existing frozen step. Append the artifact step immediately after the existing offline step. Use existing dependencies. Run these exact invariant selectors locally before submitting the workflow change. They exercise the offline engines and mocked provider boundaries. Atlas-dependent integration stays in the local release checklist.

```yaml
# Proposed insertion immediately before the existing frozen offline step.
- name: Check deterministic M-08 and M-09 invariants
  env:
    PYTHON_DOTENV_DISABLED: '1'
  run: |
    python -m pytest -q \
      tests/test_m08_retrieval.py \
      tests/test_m08_chunking.py \
      tests/test_comparison_retrieval.py \
      tests/test_m09_chat_answers.py \
      tests/test_m09_attribution.py \
      --deselect 'tests/test_m08_retrieval.py::test_dense_lexical_and_rrf_exclude_stale_deleted_and_wrong_provenance[atlas]' \
      --deselect 'tests/test_comparison_retrieval.py::test_comparison_recovers_a_conflicting_source_crowded_out_of_dense_top_six[atlas]'
    python -m tests.evals.m08_chunking --json "$RUNNER_TEMP/m08-chunking.json"
    cmp "$RUNNER_TEMP/m08-chunking.json" ../docs/remediation/M-08/chunking-scorecard.json

# Existing step remains unchanged.
- name: Gate offline RAG evaluation against the frozen M-07 baseline
  run: |
    python -m pytest tests/test_m07_evaluation.py -q
    python -m tests.evals.m09 --mode offline --out "$RUNNER_TEMP"

# Proposed insertion immediately after the existing frozen step.
- name: Archive frozen RAG and PDF scorecards
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: frozen-rag-scorecards
    path: |
      ${{ runner.temp }}/offline-v1.json
      ${{ runner.temp }}/offline-v2.json
      ${{ runner.temp }}/m08-chunking.json
    if-no-files-found: warn
    retention-days: 7
```

The proposed invariant selectors passed 125 tests locally with two Atlas-only cases explicitly deselected. The PDF output was byte-identical. The targeted run used the installed project interpreter. The GitHub Actions job remains unexecuted. Run the two Atlas parameters as part of the full local suite.

Artifact collection reports completed files even when the job is red. It has no power to mask an exit code and includes only deterministic synthetic outputs. Keep external generation and embeddings, cached real vectors, review keys and model artifacts out of the workflow. The invariant and PDF checks trace to `RET-001/002`, `EMB-001`, `CHUNK-001`, `CTX-001`, `CITE-001/002`, `SEC-009` and `GEN-001`. Archiving traces to M-07 reproducibility and makes frozen split/category failures available without changing their enforcement.

## Local release acceptance

Use the documented project interpreter, disabled dotenv, existing loopback MongoDB and Atlas Local, and no external provider. Run full modular/legacy backend and frontend tests, build/lint, and the affected Chromium workflows. From `backend/`, execute the following with a fresh existing output directory in a local approved environment. Retain each exit code and report. Retain an immutable copy of the incumbent and candidate provenance and scores.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09 --mode offline --out "$ACCEPTANCE_OUTPUT_DIR"
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09 --mode atlas --out "$ACCEPTANCE_OUTPUT_DIR"
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m08_chunking --json "$ACCEPTANCE_OUTPUT_DIR/m08-chunking.json"
cmp "$ACCEPTANCE_OUTPUT_DIR/m08-chunking.json" ../docs/remediation/M-08/chunking-scorecard.json
```

Run real-model requirements and independent review on the approved local stack according to the supplement. A custodian-owned signed decision record should bind repository commit, dirty-tree source fingerprint, corpus and label version, engine/index, model and generation config, both frozen command outcomes and all four engine/protocol records, labeled review outputs, dated review sign-offs and unresolved dispositions. For any future release evidence check, its observable rule is to require a complete, approved local record for that exact candidate with all numeric, deterministic and security gates met or their authorized versioned disposition. Missing coverage, unverifiable provenance or missing sign-offs block release. No model receives the adjudication labels as prompt data.

## Contract migration requires a separate decision

This draft adds prospective independent evidence and keeps the current blocking gate. It proposes adjudication of routing and wording expectations in a new rubric version. The original frozen cases, scoring code, literal outcomes and exits remain permanently replayable.

A switch to new gate authority would require a separate owner-approved change. First archive complete parallel reports for both engines and both incumbent/candidate sources against the old and new contracts. Inventory each changed obligation by original requirement, exact old/new computation, observed result, reviewer disposition, and compensating independent check. Preserve zero tolerance for security and evidence-boundary violations and all absolute quality thresholds. Use the held-back independent set for the new lane after finalizing the rubric. A release must continue to report the original gate outcome as failed whenever its exit is nonzero, regardless of the newer contract's outcome.

Before approval, a reviewer must be able to reproduce the comparator exit, confirm bad hash and missing-report behavior, and demonstrate that an isolation regression fails the unified check. Test the proposed workflow changes on an authorized checkout and revert the new steps if they conceal failures or cannot produce comparable artifacts. A future authority switch needs concrete workflow and branch-protection diffs, a promotion test, and rollback to the original required check. Keep the required check red whenever its upstream job fails.
