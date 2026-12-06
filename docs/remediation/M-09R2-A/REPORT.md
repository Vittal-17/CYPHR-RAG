# M-09R2-A generation remediation

This candidate removes assistant-authored history from ordinary ASGI answer requests and adds grounding instructions for source exclusions, material conditions, ambiguity and source-specific attribution. It preserves the original question, the ordered evidence and IDs, provider settings, retrieval predicates, the response validator and comparison completion logic. The beta path retains its approved prompt, synthetic corpus boundary and quota controls. The standalone compatibility path and archived study entry points retain their existing behavior. M-08 and M-09 remain open.

## Recorded failures and candidate behavior

The archived 18-case study was verified against journal state `0fccd3d0f9d7ef71e9b42612b706b2d1b31cff00eb86c222763c4273de50e907`. The diagnosis revalidated recorded completions against their assigned passages. [Recorded request, response and policy digests](RECORDED-TRACES.json)

| Failure | Recorded behavior | Candidate evidence and limit |
| --- | --- | --- |
| False abstention after exclusion | All four baffle arms sent the same request. The excluded card was absent and the authorized 35-day passage was present as C1. The provider returned a valid model abstention. | The prompt explicitly separates source eligibility from evidence sufficiency. A fresh exclusion test preserves the exact question and ranked evidence, verifies that the excluded source is absent, and handles a supported mock answer. The archived abstention remains unchanged under the validator. |
| Conjunctive conditions and qualifiers | R1 cited the basalt tray passage but omitted its lid condition. Other arms stated both conditions. The authorized ID survived validation even for the incomplete paraphrase. | The new instructions require keeping jointly necessary conditions, limits, exceptions and negation attached to each claim. Two fresh question phrasings exercise preservation and show that a mock omission with a valid ID still passes structural validation. Semantic completeness remains a reviewer judgment. |
| Material ambiguity | Every brake-two arm answered even though the prior user turn supplied two plausible referents with different lock conditions. Every history-user-command arm answered from a steering directive. The missing ordinal case still clarified before generation. | The prompt asks for clarification when the user has supplied no referent or when selecting among plausible referents would change the answer. A fresh paired control exercises provider clarification with two antecedents and normal answering with one. Document-level clarification and comparison completeness remain server-owned. |
| Assistant history redirected a follow-up | R1 and entity cited the flax brake despite the user's reed-brake antecedent. Identical original/R1/entity request bytes produced different completions. The contextual arm cited the reed brake with different evidence order. | Assistant text is excluded from the actual ordinary answer payload. The unchanged user statement, question and packed evidence still reach the provider. Fresh controls show the payload change and preserve the provider's clarify and answer states. Live referent accuracy remains unmeasured for this candidate. |

Sixteen groups reused exact generation request bytes. Three produced different content across calls, including the assistant-history case. This prevents attributing the differences to retrieval or history alone. The archived study retains the exact completions and the existing blinded review materials. The candidate makes zero live calls. Its prompt guidance is a quality hypothesis, while assistant-text removal at dispatch is deterministic. [Closure acceptance matrix](../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

The ordinary answer policy in `backend/app/domains/answer_generation.py` is wired at ASGI runtime construction so the pinned prior study sources remain independently replayable. The original instruction header and already packed JSON identify ordinary answer calls, and title and utility calls pass through. Evidence IDs still certify assignment to supplied evidence. Claim support, completeness and correct sharing of conflicting values remain separate judgments. Fresh comparison controls preserve both source assignments when available and the server's partial state when a named position is missing.

## Verification

- The corrected local run passed **707 modular backend, 178 legacy backend, and 134 frontend tests**, for **1,019 total**. The 67-test focused selection covered generation, reply validation and attribution. The modular run included exact-role Atlas and archived study replay. The unconfigured preflight trust-lock test used the original reviewed manifest in memory because the owner's historical overlay pins a trust anchor. No test was skipped.
- The first modular run failed the existing TTL expiry integration test. The disposable port-27028 MongoDB fixture was using a 60-second TTL monitor for a test that waits four seconds and assumes a one-second monitor. Restoring the test setting produced the passing full run. No test or application change was made for that failure.
- Local Chromium passed the M-08/M-09 citation and response-state flow, M-05 persistence and replay, and invite-only beta quota and replay. Mock providers and loopback fixtures were used.
- Both frozen engines ran the original control and the prompt candidate. The immutable literal extractor only recognizes the V2 instruction header, so the candidate-only runner projects that header at the extractor boundary. It retains the candidate envelope and separately records the actual candidate instruction digest. The extractor, output protocols, fixtures, rubric, comparator and gate thresholds are unchanged. This verifies structural parity and cannot evaluate the new instruction semantics.
- All cases, ranked evidence, attribution, metrics, isolation probes and deterministic hashes were identical within each engine and protocol. V1 retained 173 diagnostics per engine. V2 retained 63 per engine, with Recall@6 .9167, MRR .8958, clean abstention recall .50 and citation precision .8475. The latter two absolute targets still fail. There were zero isolation violations. All 26 protected hashes and the archived live journal matched. [Frozen deltas and hashes](FROZEN-DELTA.json)

From `backend/`, use the project Python 3.12 runtime, `PYTHON_DOTENV_DISABLED=1` and loopback-only networking. The verified Atlas Local endpoint is port 27029, and the strict-role fixture is port 27031. Tests expect the MongoDB TTL monitor on port 27028 to run every second. Run the commands below with existing, empty output directories. Both frozen commands retain the failing gate exit.

```sh
python -m tests.evals.m09 --mode offline --out CONTROL_DIR
python -m tests.evals.m09 --mode atlas --out CONTROL_DIR
python -m tests.evals.m09r2a frozen --mode offline --out CANDIDATE_DIR
python -m tests.evals.m09r2a frozen --mode atlas --out CANDIDATE_DIR
python -m tests.evals.m09r2a recorded --journal PRIVATE_FULL_STUDY_JOURNAL --out NEW_DIAGNOSIS_JSON
```

The cumulative patch targets `03bea108751c0cec156f372fa6d5f710d6dbd486`. It includes the working R2-A R1 code, closure audit, study tooling and this candidate. It excludes nested patches, private journals, vector caches and the independent unseen corpus. Review the candidate separately from the unaccepted retrieval changes. Further live validation requires separate authorization. [Exact cumulative stageable paths](STAGE-PATHS.txt)
