# Performance baselines and score interpretation

Keep results separated by code checkpoint, evaluator, fixture, provider, mode, and denominator. A later diagnostic cannot overwrite the historical frozen score.

## Earlier closure snapshot

The 1 December closure matrix reports the earlier frozen v2 inventory at code checkpoint 03bea108751c0cec156f372fa6d5f710d6dbd486:

| Metric | Offline v2 | Atlas Local v2 | Target |
| --- | ---: | ---: | ---: |
| Relative frozen diagnostics | 11 | 11 | 0 |
| Absolute runner misses | 2 | 2 | 0 |
| Isolation violations | 0 | 0 | 0 |
| Citation precision | 51/60 = .85 | 51/60 = .85 | >= .92 |
| Citation recall | 51/64 = .7969 | 51/64 = .7969 | >= .85 |
| Unsupported citations | 9/60 = .15 | 9/60 = .15 | <= .05 |
| Clean evidence abstention recall | 3/6 = .50 | 3/6 = .50 | >= .95 |
| Clean evidence abstention precision | 3/10 = .30 | 3/10 = .30 | >= .90 |

## Latest stock binding receipts

The later verified Offline and Atlas v2 receipts use the expanded diagnostic inventory. Both report 42 relative diagnostics, two absolute misses, and zero isolation violations. Stock metrics are citation precision 51/59, recall 51/64, unsupported citations 8/59, clean evidence abstention recall 3/6, and precision 3/10. These are the latest binding stock results named by the component-regression and shadow-v2 reports.

Frozen retrieval reports Recall@6/@12 .9896, MRR .9688, nDCG@6/@12 .9449, and multi-document coverage 1.0 on the exposed corpus. Those retrieval metrics do not negate the failed routing, citation, abstention, and semantic acceptance requirements.

## Latest paired component study (separate score)

The private M08/M09 component regression packet preserves the above binding receipts and separately reports literal correctness 34/54 stock to 35/54 on one isolated component study. Citation precision 51/59, recall 51/64, unsupported citations 8/59, abstention recall 3/6 and precision 3/10 remain the comparator values. It reports zero isolation violations. Parent modes retain 16/24 evidence groups and 15/20 full cases; computation-only and combined controls retain 11/11 positives and 6/6 negatives.

This is a different protocol and denominator. Its reported combined candidate strict result is 28/39 versus 33/39 for stock, so the combined candidate stays rejected. The packet's owner archive is /home/vittal/Projects/CYPHR-RAG/.cyphr-rehearsal/m08-m09-component-regressions. Integrity checks passed for 329 entries, and the packet verifier passed.

## Other historical diagnostics

- Original M-08 dense fixture: Recall@6/@12 .9896, MRR .9688, nDCG .9449, multi-document coverage 1.0; the baseline is not equivalent to later retrieval lanes.
- M-09 shadow semantic report: strict correctness 20/24 for both arms, state 23/24, faithfulness stock 31/33 and sealed 30/30, citation precision 23/27 versus 25/26, citation recall 21/24 versus 23/24, unsupported/unresponsive citations 4/27 versus 1/26, sealed clean abstention 3/3. Exposed research only; no independent grades and do not install sealed instructions.
- Computation candidate: 14,779/14,779 engine checks; 22/28 fresh answerable bound-computation cases correct; 15/15 withholding; 40/40 adversarial boundary probes withheld; six unsupported-phrasing misses. Isolated candidate only.
- M-09R2B paired FreeLLM: provisional correctness 12/16 in each arm and candidate state 14/16. Alias revision is unknown and independent semantic grades are absent.
- Feasible parent compiler: 1,200/1,200 oracle allocations versus 639/1,200 equal-share, but 13/13 independent nonblank PDFs rejected and parent continuation Q11 unsupported.

## Isolated controls (not acceptance scores)

| Control | Measurement | Scope limit |
| --- | --- | --- |
| Deterministic calculation engine | 14,779/14,779 generated checks over 14,742 inputs | Typed engine checks do not prove natural-language intent or source compilation. |
| Bound calculation cases | 22/28 fresh answerable cases; zero wrong admitted outputs in 22/22 | Six answerable requests missed the supported grammar. |
| Withholding controls | 15/15 local negatives and 40/40 adversarial binding/authorization/receipt probes withheld | Does not qualify end-to-end parent continuation. |
| Latest structured-calculation controls | 11/11 positive and 6/6 negative controls in computation-only and combined component lanes | Separate from hosted computation study and strict integrated score. |
| Feasible allocator | 1,200/1,200 oracle versus 639/1,200 equal-share | Oracle allocation did not validate PDF parsing or the 13/13 independent-PDF failure. |
| Parent-enabled evidence coverage | 16/24 whole evidence groups and 15/20 fully covered cases | Latest packet; parent/continuation combination has Q11 regression and remains off. |

See the [acceptance matrix](../remediation/M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md), [closure report](../remediation/M-08-M-09-CLOSURE-01/REPORT.md), [experiment history](EXPERIMENT-HISTORY.md), and original frozen fixture inventory under docs/remediation/M-08-M-09-JV/acceptance-v1.
