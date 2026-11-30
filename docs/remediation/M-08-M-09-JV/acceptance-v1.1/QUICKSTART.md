# Standalone offline scoring

Use Python 3.10 or later and a text editor. These files are sufficient for review in a private local folder. Work on copies and keep each `review_id` intact. The packet includes the full grading instructions. Use the separate practice packet for calibration. Each practice case starts with `practice-`.

## Review order

1. Complete the **atomization** and **shown-context question** passes independently. Return both sealed folders to the custodian. Excerpts and history are plain text.
2. The custodian locks both reviewers' first passes. The blinded adjudicator settles atom-boundary differences and returns the same `canonical-atoms.jsonl` to both reviewers. Use it for the **claim** pass. Only the assigned passages in the claim packet can support a claim grade.
3. The custodian then releases the **source-library** file. Review question completeness and state against the authorized synthetic source pages. Keep the original question grades sealed.
4. The third reviewer receives a separate opaque assignment list. Complete the assigned judgments independently before seeing another reviewer's judgments. A later disposition ledger records the reasoning and supporting excerpts.

## Commands

Run in the extracted packet directory. Replace `REVIEWER_ID` with the ID your custodian assigns. In `review-note.txt`, state your ID, role, date, rubric version, calibration completion, coverage, disclosures and actual sign-off. Keep your name outside the scoring files if the custodian assigns a pseudonym. These commands hash the note and the exact JSONL bytes for verification.

```bash
python review_forms.py make atomize --out atomize.jsonl
python review_forms.py make question --out question.jsonl
python review_forms.py check atomize --ratings atomize.jsonl
python review_forms.py check question --ratings question.jsonl
python review_forms.py seal atomize --ratings atomize.jsonl --out atomize \
  --reviewer REVIEWER_ID --attestation review-note.txt
python review_forms.py seal question --ratings question.jsonl --out question \
  --reviewer REVIEWER_ID --attestation review-note.txt

python review_forms.py make claim --input canonical-atoms.jsonl --out claim.jsonl
python review_forms.py seal claim --input canonical-atoms.jsonl --ratings claim.jsonl --out claim \
  --reviewer REVIEWER_ID --attestation review-note.txt

python review_forms.py make source --input source-library.jsonl --out source.jsonl
python review_forms.py seal source --input source-library.jsonl --ratings source.jsonl --out source \
  --reviewer REVIEWER_ID --attestation review-note.txt --prior question

python review_forms.py make third --input third-assignments.jsonl --out third.jsonl
python review_forms.py seal third --input third-assignments.jsonl --ratings third.jsonl --out third \
  --reviewer REVIEWER_ID --attestation review-note.txt
```

Edit each generated JSONL file before `check` or `seal`. One line holds one complete JSON object. Use native JSON booleans `true` or `false`. Empty arrays mean the reviewer found no applicable entries. The tool rejects missing and duplicate rows, an unexpected ID, bad labels and incomplete required fields. Each sealed folder contains `ratings.jsonl`, `seal.json` and `attestation.txt`. Return the whole folder to the custodian via the approved local process. Retain the seal SHA-256 separately. Sealing checks integrity and preserves your sign-off text. It leaves identity authentication and approval to the custodian.

## JSONL field guide

- **Atomize.** Fill `atoms` with objects containing exact contiguous `quote` text from the claim block and a concise `proposition`. Use one object for each distinct factual assertion. If the block has no factual assertion, leave `atoms` empty and give a `nonfactual_reason`. Keep disclaimed or unsupported assertions if the response still makes them.
- **Claim.** Each `atom_id` already appears in the form. Fill a `grade` of `supported`, `partial`, `unsupported` or `contradicted` and give a `rationale`. In `evidence`, provide objects with `handle` and exact `quote` from the assigned passage. When no passage supports an atom, explain the lack of support and leave the evidence array empty if there is no meaningful excerpt.
- **Question.** List acceptable `appropriate_states` and say whether the shown state is one of them. Use `shown_context_result` from the grading instructions. For each requested part fill `part`, `result`, `handles` and `rationale`. Record material errors as text. Extra-content entries use exact `quote`, `relevance` and `rationale`. Complete every prefilled cited handle with `relevance` of `supporting`, `distractor` or `uncertain`, plus a rationale. Record missing requested parts and pages in the rationale. Use optional `flags` of `citation_alignment`, `scope`, `state` or `exposure` and explain them.
- **Source.** Fill `expected_states`, `state_appropriate`, `complete_against_source` and `rationale` after reading the staged pages. For each needed authorized page absent from shown context, add `filename`, numeric `page` and `rationale` under `missing_pages`. Keep the evidence within the question's authorized scope. Use the same optional flags.
- **Third.** For `claim`, grade the canonical atom specified by the claim ID and atom ID in `item_id`. For `correct` and `state`, grade the question response end to end against authorized sources. Give a `rating` of the relevant claim label or a JSON boolean, plus `rationale`. If a sealed question or claim was exposed to prior grading, notify the custodian before continuing.

The state strings are `answer`, `partial_answer`, `clarify` and `abstain`. Direct any rubric or evidence dispute to the custodian. Do not look for implementations, original studies, or expected answers.
