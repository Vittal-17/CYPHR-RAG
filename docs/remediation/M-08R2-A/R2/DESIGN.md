# R2 development study design

The study varies search construction on newly authored synthetic conversations. It uses one corpus, one mock embedding function, one scripted utility result per conversation, R1 authorization and scope resolution, and the same per-search candidate window, score floor, retained candidate cap, packing, prompt and response validator. No frozen or joint-study cases supply development inputs, labels or vector features. The original user question, scope and generation data stay independent of the tested search text.

| Arm | Change relative to R1 |
| --- | --- |
| HEAD utility | Use the verified HEAD utility method, with R1 routing and evidence validation. This isolates pre-R2-A utility behavior under the required identical scope. A full historical checkout supplies the existing frozen HEAD reference separately. |
| R1 | Run current retrieval and utility validation unchanged. |
| Contextual fallback | If R1 returns the original query, attach the latest eligible user utterance as a bounded suffix to a separate embedding string. Keep the original question exactly, including trailing whitespace. Ignore the utility reply's contents. |
| Bounded dual query | On the same trigger, search the original then the contextual string. Interleave by rank, original first, deduplicate by chunk, and keep at most the original candidate limit for the existing selector. One added vector call and one added search at most. No refill or second search on comparison and document-scope paths. |

Both prototypes use the existing follow-up trigger. They exclude document references, identifier-bearing requests, explicit comparisons, discovery, long/structured prior content, control characters, instruction-like history, scope-bearing prior text, and latent candidate-window changes caused by aggregation terms. Only the most recent user utterance can supply the suffix. The study tests what these restrictions do in the presence of multiple plausible entities, newer unrelated subjects, ordinary topic switches with pronouns, adversarial assistant and user turns, document references, source discovery and isolation twins. Utility validation stays unchanged in both prototypes. Legitimate standalone replacements and altered numbers, units, negation and relations are intentional paired controls.

## Decision rule

- A candidate must improve packed Recall@6 on uniquely answerable entity follow-ups and must preserve or improve MRR, nDCG@6 and source coverage on that subset in both engines. Report macro Precision@6 and all per-case deltas, including the all-answerable macro averages.
- A candidate may lose no required packed passage relative to R1. Topic switch, ambiguous or missing antecedent, document scope, exact ID, discovery and adversarial controls must keep their authorized predicates and R1 behavior. An extra query containing stale, ambiguous or adversarial content fails this check even if the fixed-corpus top ranks happen to agree. Ineligible or out-of-scope evidence at any visible candidate or prompt stage is disqualifying.
- Use the original question in generation. Keep the original score floor, candidate and context limits. A second query is justified only by a packed recovery unavailable to the single contextual query, plus the same controls.
- Run the predeclared comparison once on fixture cosine and loopback Atlas Local, then rerun the existing frozen evaluators unchanged for the selected candidate or the unchanged R1 checkpoint. No tuning against either frozen run. If neither prototype qualifies, keep R1 code intact and export the study only. Full regressions and exact-role Atlas are required for a selected candidate.

For each arm report query UTF-8 bytes, vector hashes, physical predicates and limits, post-publication candidate ranks, score-eligible ranks, selector input and packed ranks, required passage and source coverage, answer boundary observations, operation counts and local elapsed time. Candidate-stage measurements start after production visibility filtering. Do not infer index-internal ranks, semantic equivalence, real-model quality, or acceptance scores from fixture vectors.
