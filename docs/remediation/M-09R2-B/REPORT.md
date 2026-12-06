# M-09R2-B evidence-first generation candidate

Prepared on 1 December 2026 for independent review. M-08 and M-09 remain open and cumulative promotion remains blocked. The incremental patch targets the working M-09R2-A candidate over `03bea108751c0cec156f372fa6d5f710d6dbd486`. [Exact stage paths](STAGE-PATHS.txt) · [Verification record](VERIFICATION.json)

## Generation boundary

| Change | Positive and negative controls |
| --- | --- |
| Separate source constraints from the semantic question | A validated leading source-only exclusion is projected out of the answer question. The original still drives routing, search, and persistence. The fresh purge case keeps its unheated-bin and temperature constraints verbatim and supplies only the permitted passage. Embedded conditions, quoted mentions, unknown files, bare exclusions, and an excluded explicit target exercise the boundaries. |
| Clarify demonstrable ambiguity | A short singular follow-up with two coordinated subjects independently present in the packed evidence stops before answer completion. An earlier instruction override alone cannot supply a subject. A unique subject, an explicit topic switch, a pair with only one evidenced subject, and a substantive question that happens to contain “ignore” still reach generation. |
| Retain usable history | Filter user turns before the existing history budget and turn limit. An older user turn survives a long assistant sequence. An explicit reference to an assistant list can carry one bounded recent assistant turn in a separate untrusted field. An ordinary follow-up receives no assistant steering. A quote found only in assistant text fails evidence validation. |
| Validate spans and map conflicting positions | Every candidate claim carries an exact, bounded quote from its assigned passage. The shared validator still enforces IDs, response shape, finish status, and refusals. In recognized multi-source comparisons each displayed claim carries its server-owned source label. A merged cross-document claim is rejected even when both quotes are valid. |

Source projection is limited to a leading standalone clause or an unambiguous leading comma construction. The ambiguity check covers a narrow English construction. Other references still reach the answer policy for interpretation. Exact span validation proves containment in the assigned passage. A valid span can still omit a material condition, and even a complete span can accompany an incomplete paraphrase or a swapped value. Fresh scripted controls exercised both failures. Semantic support, condition completeness, and source-to-value correctness still need independent grading. The prompt asks for separate positions whenever evidence disagrees. Server enforcement applies to recognized multi-source comparisons. Explicit assistant references still carry untrusted language and can influence semantic interpretation.

The ordinary ASGI path opts into the policy after scoped evidence selection. The beta path retains its old wire protocol. Existing authentication, publication checks, persistence and quota code are unmodified. The Atlas conversation test verifies that the saved question retains its exclusion and that idempotent replay uses the original request even after the cited chunk is deleted.

## Paired evidence and cost

- The sealed M-09R2-A archive and private review artifact hashes verified. The 64 observed calls still establish 26/32 state matches per policy, 45,206 versus 50,821 provider-reported tokens, and unresolved quality findings. The earlier assistant-steering improvement remains the observed live result. [Prior paired study](../M-09R2-A/paired-generation/REPORT.md)
- Replaying the 16 archived generation inputs through candidate preparation clarified `brake-two` and `history-user-command` before answer dispatch. It projected `baffle-excluded`, retained its eligible evidence, and enabled source labels for `gate-discovery`. Ordered evidence was identical for all 14 inputs that still reach generation. The original `gate-ordinal` and `hidden-toggle` controls retained `clarify` and `abstain` in the sealed archive.
- Four fresh dispatched fixture pairs used the existing paired validator and coverage summaries for exclusion, qualification, assistant reference, and attribution. Scripted positive completions gave 4/4 state matches and 5/5 required page hits in each arm. Separate fresh negative controls exercised omission, swapped values, invalid spans, and combined attribution. These results describe boundary behavior. Hosted answer quality and output compliance remain unmeasured.
- The instruction text shrank from 2,964 to 1,166 UTF-8 bytes. Across the 14 archived inputs that still dispatch, canonical request bytes fell from 57,662 to 31,896. Across the four fresh pairs they fell from 13,943 to 6,642, while scripted completion bytes rose from 518 to 847 as quotes were added. Request and completion bytes are size proxies. Hosted token counts and total cost for this policy remain unknown. Temperature .2 and the 2,048 completion-token cap are unchanged.

## Regression and frozen checks

The affected local backend selection passed 201 tests, including publication, persisted response replay, privacy, FreeLLM quota and the exact-role beta workflow. The strict-role fixture initially restarted with an empty temporary database. Reinitializing it with its existing local test setup resolved the authentication failure. Local Chromium passed the PDF seam, cross-page attribution, abstention, partial answer, clarification, and reload flow. The sealed historical suite passed 26 tests in a separate M-09R2-A source copy, as its source lock intentionally binds the old retrieval and validator bytes.

Both frozen engines ran the control and candidate on all 54 cases per protocol. Each exited 1 with 173 v1 diagnostics and 63 v2 diagnostics per policy. Recall@6 was .9167, MRR was .8958, clean abstention recall was .50, and citation precision was .8475 for v2. Isolation violations were zero. Rankings, states, citation assignments, scores and diagnostics matched. Four v2 rendered responses gained source labels and changed the corresponding deterministic report digests. The fixture bridge maps the original extractor’s literal sentence and ID to the candidate span shape. V1 plain prose still reaches the validator unchanged. All 26 protected hashes verified. [Frozen deltas and hashes](VERIFICATION.json)

From `backend/`, use the existing Python 3.12 environment with dotenv disabled, loopback networking, the disposable Atlas fixture on port 27029, and empty output directories. Run the historical controls in the preserved M-09R2-A source copy to satisfy their sealed source hashes.

```sh
python -m tests.evals.m09r2b --mode offline --out OFFLINE_DIR
python -m tests.evals.m09r2b --mode atlas --out ATLAS_DIR
python -m pytest -s tests/test_m09r2b_generation.py -k fresh_paired_boundary
```

No new hosted calls were made. Any live comparison requires one explicit owner approval after independent review. A follow-on with four dispatched cases, two policies, and two repetitions would cap the run at 16 attempts and 131,072 reserved tokens under the existing 8,192-token reservation. Provider-reported usage and blinded semantic grades would be needed before judging quality or cost. [Existing reviewer guidance](../M-09R2-A/paired-generation/REVIEW.md)
