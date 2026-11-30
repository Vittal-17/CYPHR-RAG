# Custodian runbook v1.1

## Assign people before distributing material

| Slot | Assignment criteria | Status |
| --- | --- | --- |
| Owner | Approves assignments and rules on rubric or gate changes after review. | Method and fixture specification approved. |
| Custodian | Holds the blind key, original scores and manifests. Collects and verifies independent seals. Does not assign semantic ratings. | Unassigned |
| Reviewers A and B | Independent of implementation and corpus authorship, with no prior exposure to the study's answers, run labels or scores. Collectively cover the relevant languages and evidence-review skills. | Unassigned |
| Reviewer C and adjudicator | Independent and blinded. Resolves boundary disputes before entailment scores are collected, grades assigned outcomes independently, then adjudicates with documented evidence. | Unassigned |
| Unseen fixture authors and verifier | Separate from implementation and evaluation. Write, verify and seal a fresh corpus and labels against the approved specification. | Unassigned |

Keep assignment identity and qualification, conflicts/exposure, calibration completion, rubric version, coverage, dates and actual signatures in the custodian's private log. Record initials or an agreed sign-off. A hash demonstrates integrity of attestation bytes. The custodian authenticates the person and their approval. Retain and compare received hashes separately from editable working files.

## Local packet distribution

The bundles are in the sibling project directory `../.m08-m09-acceptance-v1-private/v1.1-release/`, relative to the repository root. The directory is owner-only mode 0700. The ZIP files and manifest are mode 0600. Copy only the relevant ZIP to a separate reviewer directory or local account under the agreed access controls. Give reviewers neither repository access nor the parent custody folder. These handoffs have not been made.

| Order | File | Release condition |
| --- | --- | --- |
| 0 | `00-calibration.zip` | Use before review. Ask reviewers to grade the examples before consulting the authored practice key. It contains no main-study questions or scores. |
| 1 | `01-blinded-review.zip` | Give a separate copy to each qualified reviewer. It contains the two opaque-ID packets, instructions and offline form tool. |
| 2 | `02-staged-source.zip` | Release only after both reviewers' shown-context question and atomization passes are sealed and the source-ready check succeeds. |
| 3 | `third-assignments.jsonl` and canonical atoms | Give only to the third reviewer with scoped evidence from the reviewer bundles. The assignment list contains only axis and item ID. Share the neutral-basis canonical copy. |

Keep the run/case linkage key, locked scores, qualitative findings, generations, prompt archive, unredacted manifests and `owner-agreement.json` private. The separate practice key is for calibration only. Reviewers should report recognition or exposure immediately. If exposure compromises a mandatory rating, reassign the review and retain the disclosed submission for audit. Do not co-locate private owner data with the standalone archives provided to reviewers. ZIP allowlists and hashes are recorded in the verification manifest.

## Custodian commands

Use the project interpreter or any local Python 3.10+. Keep `REVIEW_PACKET` as the extracted blind bundle, with `REVIEW_A` and `REVIEW_B` each containing separate sealed phase subfolders. Set the other shell variables to new or existing paths as indicated. No services or credentials are needed.

```bash
python tools/review_custody.py canon-form --packet "$REVIEW_PACKET" \
  --a "$REVIEW_A" --b "$REVIEW_B" --out "$CANON_DRAFT"

python tools/review_custody.py source-ready --packet "$REVIEW_PACKET" \
  --a "$REVIEW_A" --b "$REVIEW_B" --out "$SOURCE_RELEASE_RECEIPT"
```

The canon form prepopulates identical decompositions and leaves differences for the blinded adjudicator. Resolve split/merge, duplicate and factual-status differences without entailment grades. Each canonical record has `review_id`, `nonfactual_reason`, `basis` and `atoms`. Each atom uses consecutive `atom_id` values starting at `a1`, an exact `quote` and a `proposition`. Save the actual basis and independent atom-boundary sign-off privately, with hashes. Before distributing the final shared file, replace the `basis` text in a reviewer copy with a neutral note for adjudicated rows and distribute that same file to both reviewers. Keep `Identical reviewer atomization` only for genuine matching rows. The neutral basis exposes neither differing reviewer submissions nor grades. Hash the distributed file separately and keep it as `CANONICAL_ATOMS`. The claim forms bind to that exact file. The source pass binds to each reviewer's own earlier question seal.

```bash
python tools/review_custody.py plan --packet "$REVIEW_PACKET" --a "$REVIEW_A" --b "$REVIEW_B" \
  --canonical "$CANONICAL_ATOMS" --library "$SOURCE_LIBRARY" --out "$THIRD_PLAN"
```

The plan checks four seals per reviewer and computes pre-adjudication confusion tables, raw agreement, Cohen's κ where defined, and nominal Gwet AC1. The fixed label space is four claim grades and two boolean grades for end-to-end correctness and appropriate state. The plan also reports binary support and atomization differences separately. All A/B disagreements and flagged scope, state or citation items are assigned to reviewer C. Disputed atom boundaries are independently resolved in the canonical stage, including any block with no surviving atoms. Canonical atoms affected by those disputes are also reviewed in the assignment stage. The plan selects at least 10% of agreement items per axis by sorting opaque item IDs by SHA-256 with the fixed seed `cyphr-independent-review-v1.1-agreement-audit`. Round the sample size up.

Share `third-assignments.jsonl` only, with the necessary blinded packet rows, canonical list and source library. Use the standalone tool to collect and seal the third grades before giving reviewer C any other ratings for adjudication. For each assignment, record a disposition with the fields below. The adjudicator checks any page excerpt against the question's actual authorized scope.

```json
{"axis":"claim","item_id":"OPAQUE_CLAIM_ID/a1","resolution":"unresolved","final_rating":null,"evidence":[],"rationale":"Explain the unresolved evidence or interpretation."}
```

Use `upheld` for an evidenced majority, `adjudicated` for a documented resolution with an evidence rationale when majority is insufficient, and `unresolved` when no defensible disposition exists. Evidence entries contain `filename`, numeric `page` and exact `quote`. Factual supported, partially supported or contradicted claim decisions require an assigned excerpt. If the issue is absent evidence, explain where you looked and why none supports the judgment. The final workflow validates exact third-assignment coverage, unique IDs and the sealed hashes. Sign the disposition file separately under the same adjudicator identity and preserve the originals of all independent grades.

```bash
python tools/review_custody.py finalize --packet "$REVIEW_PACKET" --a "$REVIEW_A" --b "$REVIEW_B" \
  --canonical "$CANONICAL_ATOMS" --library "$SOURCE_LIBRARY" \
  --assignments "$THIRD_PLAN/third-assignments.jsonl" --third "$THIRD_SEAL" \
  --dispositions "$DISPOSITIONS" --adjudication-attestation "$ADJUDICATION_NOTE" --out "$BLIND_REPORT"
```

An unresolved item stays in the denominator and prevents a rate on that axis. A failed agreement threshold, exposure flag or unresolved disposition blocks review. Incomplete or modified inputs fail validation. Preserve blocked reports and obtain a fresh independent review cycle if reliability is low. After a complete eligible blind decision is sealed, the custodian may repeat `finalize` to a new owner-only output path with `--key "$PRIVATE_BLIND_KEY"`. This checks the pinned key hash and reports pooled, per-run and per-category numerator/denominator values and 95% case-cluster bootstrap intervals. Small groups with fewer than two clusters leave the interval undefined. This groups the two repeated outputs and all associated atoms by original question. The tooling produces review evidence. The owner must still assess the existing gates, unseen acceptance evidence, and semantic quality floors.
