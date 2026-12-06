# Current source register

This file records the identity of every source file that carries an approved
correction on `takeover/qualified-baseline`. It is the *current* register.

`FROZEN-SUBSYSTEMS.json` in this directory is the *historical* register: it
records the checkpoint at `03bea10` and is deliberately left untouched. Where
the two disagree, this file describes what the branch actually contains.

## Approved source corrections

| File | sha256 | Commit | Scope |
|---|---|---|---|
| backend/app/domains/retrieval.py | f8546d39073e49dcfa5204ac3b3b93b9e2e5de0002903f5dac8e6d5b4005623f | c9ec3b1, 228d97a, 35d02f7 | D-01: comparison topics are compared through a light inflection, so a paraphrase sharing one surface word (`gangway`) but not another (`western`/`west`, `gusts`/`wind`) is admitted. Stemming applies only to topic comparison, never to identifiers, scope or filters.<br>D-11/Q35: a filename stem binds as scope only in a turn with file intent (`summarise`/`review`/`open`/`read`/`outline`/`file`/`document`/`pdf`/`attachment`/`spreadsheet`), or in a comparison turn, which names the documents it compares. A content phrase that coincides with a stem (`reading room access for the night staff`) no longer scopes the turn to that file. Residual: a comparison turn that mentions such a phrase alongside real file intent still binds it.<br>D-02: coverage is per named file, not per distinct source, and `comparison_covers` discounts a file's own name words before testing its passage for the compared topic. A comparison whose named position has no topical passage is therefore returned as `partial_answer` instead of `answer`. |

## Approved test corrections

These change no product behaviour; each removes a hidden dependence on ambient
environment or on another module's side effects.

| File | sha256 | Commit | Scope |
|---|---|---|---|
| backend/tests/test_beta_ready.py | 7e429e35cd4b72fc121e1cc58186857475214b3466a415b0d60ed0b8d3b89178 | f9c48cd, 4b9040a | Startup validation runs against the environment the fixture constructs, not the ambient OAuth pair or the `.env` reload. |
| backend/tests/test_m03_mongo_integration.py | be0aa582944cf1d9b2ced05833e27c325d64d3b7be27a4ee0cfd4900a532b334 | 15a7d4f | The Mongo env overrides are held for the test body instead of only around import, so the file runs alone instead of depending on `test_m01_security.py` leaving `MONGODB_URI` behind. |
| backend/tests/test_m08_retrieval.py | 33b5f167592d3a4247f8ef731f32941e99d19c467c311c0c20be18bca6660ae2 | D-11 | Four cases pin the scope contract: two content phrases that coincide with the `reading room` stem stay unscoped, and the same stem still binds with `summarise` intent or a `file` noun. |
| backend/tests/test_comparison_retrieval.py | ea185deca944cf91f7f792aca9666cf8254fa8e9445a95bc6f7ec321cc64293c | 35d02f7 | Three cases pin the D-02 contract: a named file whose only cited passage is an off-topic description makes the comparison `partial_answer`, the same turn stays `answer` when every named file carries the topic, and a comparison without named files is unaffected. |

## Protected evidence fixtures

`dcdd0a4` committed the remediation patches that the pinned diagnostics read.
Their sha256 values match the pins in `backend/tests/evals/` exactly; nothing
in this branch regenerates or re-hashes the M-09R2-A or M-09R2-B packets.

## Not covered here

- The archived experimental overlay lives on branch
  `archive/codex-overlay-2026-12-06` (commit 869004b) and is not part of this
  branch.
- The private M-09R2-A rig is a historical research dependency: it imports
  `app.domains.answer_generation`, which exists only on the archive branch, and
  it pins `retrieval.py` at `f4a6ebd04c83...`, a hash no commit in this
  repository produces. It is not runnable here and is not acceptance evidence
  for this branch.
