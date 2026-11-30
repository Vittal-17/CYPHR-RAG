# M-08V hosted Jina execution

**The existing hosted Jina cache replayed successfully on offline cosine search and Atlas Local 7.0.48.** All 146 vectors and 16 protected artifacts verified before and after replay. Both engines used identical embedding bytes and produced the same ranked IDs across all three arms. There were zero isolation violations and no new provider calls. Production retrieval, embedding configuration and CI are unchanged. M-08 and M-09 acceptance remain open for independent review.

## Hosted protocol and limits

The evaluation-only collector sends only `POST https://api.jina.ai/v1/embeddings` with `jina-embeddings-v3`, 768 dimensions and the application's task shapes. Queries use `retrieval.query` with a string. Passages use `retrieval.passage` with a one-item array. No normalization override is sent. The server must echo the model name and return one vector with integer index zero, 768 finite numbers and a finite, nonzero L2 norm. Each cache entry includes the UTF-8 input hash, exact request and configuration hashes, canonical vector JSON hash and actual L2 norm. Replay preserves the returned numbers and verifies exact query and indexed-vector hashes across both engines. The echoed name establishes the wire contract. The provider's artifact and revision remain unverified.

The fixed synthetic plan contains 62 query requests and 84 passage requests. It covers eight development scenarios and all 54 frozen cases. The collector enumerates the texts through production routing in a dry offline pass using the existing fixture condenser. Passage content and final search query strings are the only input texts sent. A fixed ordered plan hash and 16 protected file hashes must match before collection. Development exclusion probes share an authorized passage's vector. The frozen study keeps the original corpus and exclusion probes. Relevance labels, answer keys, filenames and explicit history payloads are outside the embedding request. No generator or judge is invoked remotely.

The minimum free-only attestation is **54,422 input tokens** for one attempt per planned request. A retry uses additional allowance. The collector reserves twice the serialized request byte count plus 64 before each attempt as a conservative bound, including attempts without usage. It records provider-reported input totals separately and stops on any reservation overrun. The total ceilings are 200 attempts and 100,000 input tokens. The collector writes its local manifest atomically before each request and after each outcome. It uses serial requests with at least three seconds between starts, a 10-second connect timeout, a 60-second read timeout, a 75-second attempt deadline, and a 30-minute collection deadline. HTTP 429 and permanent HTTP errors terminate immediately. At most one retry per input and two consecutive failures are permitted. A partial cache cannot replay or restart collection. The HTTP client disables redirects and ambient proxy or credential settings. The collector reads only the dedicated process key. The owner must confirm remaining allowance, paid fallback and top-up settings without sending credentials through chat. [Planned vector manifest](vector-manifest.json)

## Paired replay of collected Jina vectors

The completed collection manifest reports **146 HTTP 200 responses in 146 attempts** and **4,335 provider-reported tokens** in `usage.total_tokens`. It records 54,422 tokens reserved against the attested 100,000 free-only input-token limit. The successful collection began at 19:28:15 IST on 29 November 2026, and its last request started at 19:35:34 IST. Archived embedding-request p50/p95 was 502/731 ms. No key was accessed during this replay. [Real-embedding scorecards](scorecards-real.json)

The collector recorded the model echo `jina-embeddings-v3` and response index zero for every vector. Local validation checked the complete plan and ordered success journal, all configuration and input digests, each 768-value output digest, and the recomputed norms. The cache at `/tmp/cyphr-jina-real.VW05Kg/vector-cache` was read-only during this work. Its manifest SHA-256 remains `0dd952e52bef8c62fc59cc499cf3b8839fd191cb34dad2d3b5601dd4b54b7a20`. All vectors were within `1e-4` of unit L2 norm.

| Encoding task | Vectors | Minimum L2 norm | Maximum L2 norm |
| --- | ---: | ---: | ---: |
| Query | 62 | 0.9999999274 | 1.0000000736 |
| Passage | 84 | 0.9999999119 | 1.0000000802 |

Replay used the cached numeric values unchanged. The provider revision remains unverified, and the measured norms apply to this collection. Atlas Local was started from cached image `mongodb/mongodb-atlas-local:7.0` using `--pull=never`. A MongoDB ping and 768-dimensional vector search returned all 15 preflight chunks in a scratch index. The disposable service is available at `127.0.0.1:27029`.

Both engines evaluated the eight development cases and, separately, the 54 frozen cases. The current arm used production selection. Dense score and score diversity shared a widened candidate pool, with diversity able to reserve a slot for a second document. All arms kept existing scope, visibility, exact identifiers, score floor and packing budgets. The largest absolute offline–Atlas score difference was `1.094e-7`. Candidate and context IDs and their order matched in every case.

| Corpus | Arm | Candidate recall / precision / MRR | Context recall / precision / MRR | Candidate → context source coverage | Same-document context coverage | Cross-document context coverage |
| --- | --- | --- | --- | --- | ---: | ---: |
| Development | Current | .929 / .369 / 1.000 | .714 / .389 / .857 | .929 → .714 | 1.000 | .500 |
| Development | Dense score | 1.000 / .300 / 1.000 | .714 / .333 / .857 | 1.000 → .714 | 1.000 | .500 |
| Development | Score diversity | 1.000 / .300 / 1.000 | .786 / .361 / .857 | 1.000 → .786 | 1.000 | .625 |
| Frozen | Current | .993 / .261 / .969 | .993 / .266 / .969 | 1.000 → 1.000 | .972 | 1.000 |
| Frozen | Dense score | .993 / .248 / .969 | .993 / .261 / .969 | 1.000 → 1.000 | .972 | 1.000 |
| Frozen | Score diversity | .993 / .248 / .969 | .993 / .261 / .969 | 1.000 → 1.000 | .972 | 1.000 |

Recall, MRR and coverage are macro means over cases with applicable relevance labels. Precision averages cases with results. Source coverage counts a source reached by a relevant passage. Same-document context coverage measures relevant passages in sources that have multiple relevant passages. Cross-document context coverage measures relevant sources in cases that require multiple sources.

- **Frozen `conflict-02`.** The current arm's primary window already ranked `station2` first (.802) and `policy2` second (.777). Both cleared the score gate and fit in the six-passage context. The secondary passage still matched only one lexical topic, but retrieval placed it high enough that supplemental promotion was unnecessary. All arms retained both sources in 1,317 context bytes. The earlier fixture-vector omission did not reproduce with the collected vectors. This replay evaluates passage retrieval only.
- **Development paraphrase.** The supplier passage was absent from the six primary candidates, ranked first in the current arm's scoped supplement, and cleared the score gate at .720. It matched zero literal comparison terms and failed admission. In the wider shared pool it ranked seventh. Dense score filled six passage slots with higher-ranked rows, while diversity reserved a slot and recovered the second source. The diverse context used 831 of 12,000 allowed bytes.
- **Development same-document conflict.** Both conflicting passages ranked first and second and survived all arms. An unrelated inspection passage was already in the dense context, so diversity did not change it. All arms retained both required passages. The earlier position-vector test still demonstrates displacement when the incumbent document fills the context. Frozen same-document coverage was .972 across the 12 applicable cases because `cite-03` missed `signal2` in every candidate pool.
- **Other development losses.** Widening recovered the relevant alternative for the lexical-distractor case, but it remained outside every context. The two named-source passages reached candidates and fell below the existing .5 score gate in all arms.

The exact-ID positive and prefix-only negative controls passed in every arm. Both engines passed all 18 positive owner probes, with zero tenant, KB or provenance violations. Every context fit the passage and byte budgets. Across eight development cases, the current, dense and diversity arms used 3,492, 4,309 and 4,299 total context bytes. Across 54 frozen cases they used 61,323, 61,948 and 61,948 bytes.

| Local operation | Offline p50 / p95 ms, dev | Atlas p50 / p95 ms, dev | Offline p50 / p95 ms, frozen | Atlas p50 / p95 ms, frozen |
| --- | ---: | ---: | ---: | ---: |
| Current path | 1.326 / 2.253 | 12.293 / 93.912 | 2.181 / 3.808 | 8.839 / 11.302 |
| Shared candidate-pool build | 1.604 / 1.827 | 17.689 / 25.524 | 1.631 / 4.079 | 6.618 / 15.185 |
| Dense score packing | .076 / .259 | .079 / .239 | .069 / .384 | .088 / .222 |
| Score diversity packing | .070 / .229 | .065 / .206 | .064 / .170 | .072 / .180 |

The current timings include production routing through evidence capture. Shared-pool and packing timings are measured separately. The development sample has eight cases. These local timings exclude provider collection and index build.

Diversity recovered one more development passage than the current arm with lower context precision, and the alternatives showed no frozen recall benefit. The comparison uses one completed collection and implementer-authored development fixtures. An independently authored and reviewed set remains pending. Generation and semantic acceptance remain unverified. [Per-case ranks, coverage, timings and collection usage](scorecards-real.json)

## Historical mock rehearsal

A mock HTTP transport served the existing token-hash fixture encoder, using each unique passage's position among passage requests in the approved plan. The same serialized vectors replayed through offline cosine search and real Atlas Local 7.0.48. Both engines verified the same query and index hashes and produced identical ranked passage IDs. These historical scores measure the evaluation path under mock vectors.

All arms use the same query vector, scope/provenance filters, positive-cosine floor and context budgets. Current runs the production selector. Dense score and score diversity share the same primary and bounded supplemental pool. The latter can reserve a slot for another document. Recall and MRR are macro means over cases with relevant passages. Precision averages cases with results. Same-document coverage measures how many required passages were retained when one document has multiple relevant passages. Cross-document coverage measures how many relevant documents contributed at least one relevant passage when several documents are relevant.

| Corpus | Arm | Candidate recall / precision / MRR | Context recall / precision / MRR | Same-document context coverage | Cross-document context coverage |
| --- | --- | --- | --- | ---: | ---: |
| Development | Current | .929 / .369 / 1.000 | .857 / .405 / 1.000 | 1.000 | .750 |
| Development | Dense score | 1.000 / .300 / 1.000 | .857 / .333 / 1.000 | 1.000 | .750 |
| Development | Score diversity | 1.000 / .300 / 1.000 | .929 / .357 / 1.000 | 1.000 | .875 |
| Frozen | Current | 1.000 / .293 / .969 | .990 / .294 / .969 | 1.000 | .958 |
| Frozen | Dense score | 1.000 / .278 / .969 | .990 / .288 / .969 | 1.000 | .958 |
| Frozen | Score diversity | 1.000 / .278 / .969 | .990 / .288 / .969 | 1.000 | .958 |

The mock development paraphrase reached the current candidate set and failed admission to the final selector. The lexical distractor case missed its second relevant passage in the current candidate set. Widening recovered it, and both score variants still omitted it from context. Diversity rescued the paraphrase and retained the same-document conflict passages in this rehearsal. The earlier position-vector rehearsal showed that diversity can displace a same-document conflict. The frozen conflict's secondary passage reached all candidate pools and still missed the context. With the current arm it failed selection admission. With the score arms it was eligible before context selection. No relevance losses in this rehearsal were attributed to the score floor. No held-out cases informed selection changes.

All mock runs stayed within the passage and encoded-byte budgets and produced zero scope or provenance violations. The exact-ID control found `GH-281` in context and the prefix-only `NM-919` case produced empty context in every arm. Each engine passed 18 positive owner probes. Atlas current-path p50 was 8.943 ms on development and 6.529 ms on frozen cases. Score-arm packing p50 was below 0.2 ms and excludes common-pool retrieval. The scorecards report per-engine timings, context bytes, ranks, candidate and context losses, and coverage. [Scorecards](scorecards.json)

## Protected gates and regressions

All 16 protected SHA-256 values matched, including the frozen corpus and both baselines, original hosted results, finalized hosted journal, M-08R1 patch and PDF benchmark. The prior original-comparator rerun reproduced the archived case records, deterministic hashes, isolation probes and every gate outcome. This retrieval-only replay did not rerun those comparators. Each engine still has 127 v1 and 11 v2 failed frozen comparisons. V2 abstention recall remains .50 against .95, and citation precision remains .85 against .92. These gates remain open. The separate retrieval rehearsal carries no generation or semantic acceptance result.

This replay passed 48 focused evaluation tests. The prior checkpoint passed 137 targeted tests and **716 full regressions**, including 422 modular backend, 178 legacy backend and 116 frontend tests. The legacy suite passed with the documented synthetic CI provider settings and loopback-only networking. The paired replay used only the local scratch MongoDB/Atlas services. [Frozen failure details and regression counts](scorecards.json)

## Reproduce

From `backend/`, use the existing project interpreter with dotenv disabled. The restored Atlas Local container is named `cyphr-m08v-real-replay-atlas` and listens on `127.0.0.1:27029`. Use the preserved cache and a fresh output filename.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m08v_execution replay \
  --cache /tmp/cyphr-jina-real.VW05Kg/vector-cache \
  --out /tmp/jina-retrieval-metrics.json
```

The existing [combined patch](M-08-M-09-M-08V-execution.patch) archives the adapter and mock rehearsal checkpoint against `47ca1d6`. This report and the real-embedding scorecards record the subsequent cache replay.
