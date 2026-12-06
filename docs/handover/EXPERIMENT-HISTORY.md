# M-08 and M-09 experiment history

This chronology keeps binding baselines, development studies, hosted model observations, and isolated candidates separate. Case labels and scores remain tied to the source protocol and artifact. A better subscore in one study does not replace a frozen result.

## M-08 retrieval and packing

### Dense baseline, BM25/RRF, and score cutoff

The initial M-08 report used a 54-case M-07 synthetic embedding and scripted-generation fixture, run on Offline and Atlas Local. Dense retrieval reported Recall@6/@12 .9896, MRR .9688, nDCG@6/@12 .9449, source coverage 1.0, and eight frozen diagnostic failures. Dense p50/p95 was 2.404/3.711 ms offline and 8.327/11.474 ms on Atlas Local.

| Engine / selector | Recall@6/@12 | MRR | nDCG@6/@12 | Frozen failures | p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Offline dense | .9896/.9896 | .9688 | .9449/.9449 | 8 | 2.404/3.711 |
| Offline BM25 | .9688/.9688 | .9531 | .9402/.9402 | 57 | .758/1.119 |
| Offline RRF | 1.0000/1.0000 | .9792 | .9673/.9673 | 14 | 2.606/3.608 |
| Atlas Local dense | .9896/.9896 | .9688 | .9449/.9449 | 8 | 8.327/11.474 |
| Atlas Local BM25 | .9826/.9826 | .9740 | .9601/.9601 | 37 | 8.739/12.511 |
| Atlas Local RRF | .9931/.9931 | .9792 | .9678/.9678 | 26 | 14.237/21.411 |

RRF improved some held-out ranking but lowered Atlas development Recall@6 from 1.0000 to .9855, increased frozen failures, and increased Atlas p95 latency from 11.474 to 21.411 ms. BM25 and RRF remain evaluation-only. No separate reranker is in the incumbent. The .53 score cutoff used one development abstention and zero held-out abstentions; the cutoff sweep traded recall for abstention and does not establish production answerability quality. Source: [M-08 report](../remediation/M-08/REPORT.md).

### Routing, query rewrites, and follow-up recovery

The M-08R2-A synthetic candidate addressed named-source comparisons, explicit exclusions, and contextual follow-ups. Although its three fresh routing reproductions passed, it worsened the binding fixture: for both engines, v2 diagnostic keys rose from 11 at HEAD to 80 at R2-A; Recall@6 fell .9896 to .8958, MRR .9688 to .8750, source coverage 1.0000 to .8889, strict routing .6667 to .5000, and legacy correctness 35/54 to 34/54. Citation precision/recall moved .8500/.7969 to .8421/.7500; unsupported citations .1500 to .1579. A missing utility completion boundary caused previous-question prefixes to enter embedding. Metadata-only sensitivity was diagnostic and did not restore exact query bytes.

R1 corrected five reported counterexamples. It changed only conflict-01 relative to R2-A and removed 17 v2 diagnostics per engine, but still had 63 v2 diagnostics, recall .9167, strict routing .5000, correctness 34/54, citation precision/recall .8475/.7813, and abstention precision/recall .3000/.5000. The expected passages for follow-01/follow-02 were still lost under exact-question fallback; follow-03 clarified before retrieval despite a disputed antecedent; follow-05 retained KB scope. These outcomes came from 54 frozen cases and 10 isolation probes per protocol in each local engine, with zero isolation violations. Sources: [R2-A report](../remediation/M-08R2-A/REPORT.md) and [R1 review](../remediation/M-08R2-A/R1/REPORT.md).

A later narrow retrieval-recovery correction restored follow-01 lab2 and follow-02 lab3 at packed ranks 1 and 2 using the six-row search window and a bounded literal ranking suffix. Recall@6 improved .9167 to .9583 and each engine removed 10 v2 diagnostic keys, but 53 remained (the original 11 plus 42); MRR became .9375, strict routing stayed .5000, and citation/abstention floors still failed. The report keeps follow-03, follow-05, compare-01, and conflict-02 disputes open. It also documents publication underfill: an unpublished attempt at raw row 6 caused signal2 at row 7 to be dropped; a wider diagnostic pool showed a paraphrase candidate excluded by topical admission. Source: [retrieval recovery report](../remediation/M-08R2-A/retrieval-recovery/REPORT.md).

Identifier binding review corrected substring misbinding in conversational ranking for a compound identifier and possessive forms. It retained the follow-up and publication-window recovery, but did not qualify a different selector. The frozen scores matched the prior corrected retrieval: 53 v2 diagnostics, recall .9583, MRR .9375, strict routing .5000. Source: [retrieval selection report](../remediation/M-08R2-A/retrieval-selection/REPORT.md).

### Contextual fallback and dual-query controls

The R2 local study paired four arms across 23 authored conversations, 53 synthetic passages and eight excluded twins. It graded 16 retrieval cases and used 13 guarded controls; 92 case-arm pairs matched query bytes, query-vector hashes and stage ranks across Offline and Atlas Local. On 16 answerable cases, contextual fallback and dual query both achieved packed Recall 1.0 and source coverage 1.0. Contextual fallback MRR/nDCG were 1.0/1.0; dual query MRR/nDCG were .8438/.8847. The controlled study also found that both prototypes attached stale or ambiguous history in three guarded searches. Dual query used 34 embeddings/searches versus 22 for the other arms and had local p50/p95 10.88/12.77 ms offline and 18.47/31.90 ms Atlas. These mock-provider, fixture-vector metrics do not authorize history-based query expansion. Source: [R2 context recovery study](../remediation/M-08R2-A/R2/REPORT.md).

### Dense eligibility and selector admission

An eight-case cached real-Jina-vector selector comparison held candidate pool and packing limits fixed. Production topical admission and common-pool dense each had packed recall .7143, precision .3333, MRR .8571, and cross-document coverage .500. One-slot diversity and one intent-guard arm reached recall .7857, precision .3611, MRR .8571, and coverage .625, driven by one case. A second topical guard returned to the dense baseline. BM25 within the dense pool scored .6429/.3056/.7143/.375; RRF .7143/.3333/.7500/.500. Diversity also replaced a valid same-document passage with an inspection notice in a control, reducing passage coverage 2/2 to 1/2. All selectors packed unsupported evidence when all factual passages were removed, and all six cached frozen unanswerable cases retained nonempty context. Dense production selection therefore stayed in place. Source: [selection report](../remediation/M-08R2-A/retrieval-selection/REPORT.md).

### Comparison admission and six-/twelve-row effects

In the frozen wind-limit comparison, the required station2 passage sat outside the original six-row result at rank 7 with score .537901, despite passing scope, provenance, and the neutral score floor. It cost 229 bytes, well below the 12,000-byte evidence budget, so the loss occurred at candidate retrieval, not packing. A bounded supplemental dense search found station2, but the two-topic-word promotion rule did not admit its paraphrase. A broader diagnostic expansion improved evidence availability but did not establish a safe six-row selector. Historical twelve-row generation supplied the missing station passage and improved answer content, but does not measure a deployable six-row selection correction. The later shadow admission probe changed zero of seven archived frames; row count, not byte budget, blocked two six-row cases. Sources: [comparison review](../remediation/M-09V/comparison-review/REPORT.md) and private shadow-v2 report.

The bounded comparison proposal preserves exact IDs and source scope, uses the same query vector, and caps the additional dense search at 24 returned rows with at most two additional source representatives. It retains known paraphrase and clarification tradeoffs. No retrieval or response-state patch qualified for retention in the latest shadow review.

### Parent packing, feasible allocation, and PDF compiler limits

The parent-packing study over 20 synthetic PDF questions increased whole-evidence coverage from 9/24 to 20/24 groups and fully covered cases from 8/20 to 17/20. Reindexing parent records added no ranking or coverage benefit. A narrow tagged-PDF compiler handled a restricted authored profile; it is not a general PDF solution. A separate feasible candidate had a 1,200/1,200 oracle allocation versus 639/1,200 equal-share allocation, yet rejected 13/13 independent nonblank PDFs. Parent continuation Q11 remained unsupported. Later latest-packet parent-enabled modes retained only 16/24 full evidence groups and 15/20 complete cases. These are distinct study cohorts and should not be merged. Sources: private m08-parent-compiler and m08-m09-component-regressions reports.

### Publication neighborhoods

An offline PDF-neighborhood probe recovered six known split groups across five PDFs from 0/6 to 6/6 by adding immediate same-publication neighbors, with average extra context cost 2,091 bytes and seven identity/budget controls. Three of three association controls added a misleading nearby fact from the same source; no cross-publication join was observed. This gives no hosted semantic false-association rate. The exact WAV token remained unrecovered. Keep runtime neighborhoods off. Source: private m08-m09-publication report.

### Latest source-scope and citation-intent corrections

The latest component packet reports isolated source-scope change from 22/40 to 34/40. A dependent citation-intent change reached 40/40 on that scope patch. Optional-child fallback kept selected child identity/order/publication guard, but Q12 still rejected a repeated evidence identifier. Introductory source restriction routed Q28 to Night Circular.pdf with the relevant passage in a local-stub routing-only run and seven independent controls. These changes do not apply directly to HEAD: direct applicability checks failed for all four packet patches.

## M-09 answer quality and citations

### Frozen extractor and original failures

The frozen v1 plaintext control causes protocol rejection rather than meaningful semantic abstention. The v2 literal extractor binds copied output sentences to evidence IDs and can reject malformed shape, invalid handles, or non-verbatim output. It is a deterministic protocol check, not an entailment or completeness judge. At the later binding revision, v2 has 42 relative diagnostic failures and two absolute misses; citation precision is 51/59, recall 51/64, unsupported 8/59, clean evidence abstention recall 3/6 and precision 3/10. A prior closure matrix retains the earlier 11-key/51-of-60 snapshot; preserve both with their evaluator revision.

The original semantic weaknesses include missed answerable follow-ups, false refusals, missed clean abstentions, incomplete multi-source answers, unsupported broad absence claims, and answers to cases requiring clarification. A response may have a valid reference and still fail claim entailment. Exact quote behavior also made line-joined candidate text fail when the source preserved a newline.

### Actual-model FreeLLM observations

Two complete M-09V FreeLLM runs each covered the 54 frozen cases after an earlier run segment had two transport failures and was resumed. On both complete runs, legacy correctness was 52/54; citation precision/recall was 1.0000/.9844; supported-page unsupported rate was 0; clean evidence abstention precision/recall was 1.0/1.0; there were six correct evidence abstentions and zero false refusals; and zero isolation failures. Exact sentence matches were only 16/49 and 14/50. In conflict-02, retrieval omitted station2, so the model returned a partial answer from the available limit. In ambiguous-01, it answered instead of clarifying. Alias revision was unverified and independent semantic grades remained pending. These are exposed historical observations, not acceptance. Source: [M-09V R1 report](../remediation/M-09V/R1/REPORT.md).

The M-08/M-09 joint study ran two 54-case FreeLLM arms over preserved real Jina vectors and fresh Atlas Local indexes. Both scored 52/54 by the unchanged legacy rubric; cited-page score was 64/65 with one extra page and all 64 required pages covered. Each had six model abstentions and zero retrieval-insufficiency abstentions. The paired arm used current instructions and production retrieval. Study exposures were not unseen; semantic review and exact model artifact verification were still required. Source: [joint verification report](../remediation/M-08-M-09-JV/REPORT.md).

### M-09R2 generation experiments

The M-09R2-A paired comparison used 16 cases, two requests per case/policy, identical ordered evidence, FreeLLM free-ai, temperature .2 and a 2,048-token cap; the served model revision is unknown. State agreement was 26/32 for both policies; false evidence abstentions were 2 in each. Required-page overlap among cited pages was 26/34 (76.5%) versus 28/33 (84.8%); required-page coverage was 26/30 (86.7%) versus 28/30 (93.3%). The policy removed assistant-authored history and added instructions for exclusions, conditions, ambiguity and source attribution, but exact request pairs sometimes varied and did not isolate one factor. Independent semantic review was pending. Source: [paired-generation report](../remediation/M-09R2-A/paired-generation/REPORT.md).

The M-09R2-B corrected evidence-first comparison completed 32 scheduled attempts on eight cases, twice per policy. Both policies had 12/16 fully correct replies in provisional review; expected state was 12/16 incumbent and 14/16 candidate; required-page hits were 18/20 and 16/20; each had two protocol rejections. The candidate resolved two assistant-list references, but its two synthesis replies were rejected because the hosted model omitted a required synthesis marker. Other candidate issues included excess citation of both times despite a narrowed latest user turn and two incorrect joint tray counts. Offline controls tested six ambiguity cases but were not live-run semantic grades. Source: [paired-comparison report](../remediation/M-09R2-B/paired-comparison/REPORT.md).

### Semantic shadow and hardened evaluator

The shadow replay evaluated 24 complete instruction pairs over archived answers; it made no fresh provider calls. Both arms had strict correctness 20/24, state correctness 23/24, zero strict wins, zero losses, and 24 ties. Assigned-atom faithfulness was stock 31/33 and sealed 30/30. Stock versus sealed citation precision was 23/27 versus 25/26, recall 21/24 versus 23/24, and unsupported/unresponsive citations 4/27 versus 1/26. Sealed clean abstention precision/recall were 3/3 each. The sample is small and exposed, and those numbers are not independent acceptance grades. Both arms answered an unspecified muster destination instead of clarifying; the expanded gangway example demonstrated supplying a missing source, not a safe six-row retrieval change.

The hardened v2 evaluator revalidated 48 archived raw and displayed completions through the existing validator/display path, added typed fact atoms and per-claim citation assignment accounting, and preserved the original score crosswalk. It found the historical page metric and per-assignment metric differed on eight slots. A bounded admission probe changed zero of seven historical frames and generated no fresh completion. No evaluator change grants a new acceptance gate; D1 remains approved and D4 proposal-only. Sources: private m08-m09-shadow-semantic and m08-m09-shadow-semantic-v2 reports.

### Deterministic calculation research

An isolated deterministic engine passed 14,779/14,779 generated checks over 14,742 distinct inputs. Its local binder answered 22/28 fresh answerable cases, withheld 15/15 cases requiring withholding, and withheld all 40 wrong-binding, authorization, resource, and receipt-tampering boundary probes. Six answerable questions missed the supported grammar; among admitted answers there were zero wrong values/bindings reaching display. Supported operations included arithmetic, comparison, conversion, rounding, statistics, date intervals, recurrences, business calendars, and DST-aware elapsed time over already typed operands. Historical numerical errors included wrong operand/source binding, condition mismatches, sign/unit/decimal rewriting, wall-time treatment across daylight-saving transitions, and exact-intermediate errors in otherwise correctly rounded provider answers. Parent/compiler operand work separately produced signed 15 kg and five-day leap-year results in 2/2 supported cases and withheld 9/9 conflict/authority/condition negatives; those were local typed-record controls, not general language intent.

Provider comparison was diagnostic. Packet.ai had 7/10 exact raw and displayed numerical results, 1/2 current correct withholdings, and 9/10 local exact displayed numerical results. FreeLLM had 6/10 exact raw, 5/10 exact displayed, 0/2 current correct withholdings, and 9/10 local exact displayed. The combined local path was not implemented. In the latest component replay, computation-only with parent packing off replayed 36 byte-identical incumbent frames: Q07 displayed a verified 23 kg, Q08 retained four calendar days with a verified receipt, and only Q07/Q08 changed public response text; Q34 stayed citation-free. Signed receipts bind typed inputs, source provenance and policy details; source compilation, durable production publication, Gemini/Groq qualification, and natural-language operand intent remain unproved. Source: private m09-computation-candidate and m08-m09-component-regressions reports.

### Integrated candidate and current disposition

The latest combined candidate scored 28/39 strict versus 33/39 stock: one gain, six losses, 32 ties, and one incomplete matched pair. The latest component controls separately show computation-only and combined 11/11 positive and 6/6 negative controls, but parent-enabled modes remain at 16/24 evidence groups and 15/20 full cases. These controls do not erase the strict regression or qualify release. The archived rehearsal profile reports its experimental flags off; the dirty working-tree runtime is different and unguarded, because lifecycle.py unconditionally passes EvidenceFirstAnswers into RetrievalService.

## Acceptance status

There are no independent unseen grades or adjudications. The v1.1 review design is approved, but its authors, reviewers, custodian, unseen set, and actual rating records remain pending. No result above closes M-08 or M-09, changes the original gates, authorizes production inference, or opens M-10.
