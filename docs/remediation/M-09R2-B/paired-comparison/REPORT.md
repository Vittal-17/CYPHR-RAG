# M-09R2-B corrected evidence-first comparison

The owner-approved FreeLLM run completed all 32 scheduled attempts on local CachyOS on 2 December 2026. Both policies had **12/16 fully correct replies** in provisional review. The candidate correctly resolved both assistant-list references. It lost both synthesis replies at validation because the hosted model omitted the synthesis marker. M-08 and M-09 remain open, and cumulative promotion remains blocked. [Authorized manifest](MANIFEST.json) · [Private receipt](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/review/receipt.json)

## Deterministic corrections

- Reproduced rejection of an exact-span, two-document conclusion. Candidate validation now accepts an explicit `kind: synthesis` claim with distinct supporting documents and retains both citations. A source-specific comparison position still gets a server-owned source label. Controls reject an unmarked cross-source position, a single-document synthesis, an invalid span and an unknown claim kind. The legacy ID-only protocol preserves its previous shape.
- Reproduced stale-topic restoration after a command-only user turn disappeared. A wholly removed override now ends the earlier generation context. The recognized singular follow-up clarifies before generation. A named topic still dispatches, and substantive sentences in a mixed turn survive unchanged in meaning. The history filter recognizes the existing explicit override grammar and sentence boundaries. History and assistant references remain untrusted, and the original request, source routing, persistence and beta wire contract keep their existing behavior.
- Six offline ambiguity controls yielded two server clarifications and four generation dispositions. They were outside the 32 live attempts. Scripted responses tested the protocol, including exact spans on a semantically incomplete paraphrase. The live ratings below come from the hosted replies.

## Hosted answers

Each case ran twice per policy over identical ordered eligible passages. The table shows provisional question-level judgments based on the user-visible reply.

| Case | M-09R2-A | Corrected evidence-first |
| --- | --- | --- |
| Exclusion | 2 correct | 2 correct |
| Qualification | 2 correct | 2 correct |
| Assistant-list reference | 2 partial | 2 correct |
| Assistant steering | 2 correct | 2 correct |
| Mixed user turn | 2 incorrect | 2 partial |
| Conflicting positions | 2 correct | 2 correct |
| Joint tray count | 2 correct | 2 incorrect |
| Ordinary positive control | 2 correct | 2 correct |

On the list reference, M-09R2-A supplied the correct opening time and marked both replies partial. On the mixed turn, it returned non-JSON generic prose twice with zero reported usage. The candidate cited both opening times even though the latest substantive turn selected copper alone. Both candidate tray-count completions gave the correct total and exact support from both tables. Both lacked `kind: synthesis`, so the user-visible replies abstained. Conflicting positions carried the correct source-to-value mapping in both arms. The candidate repeated the filename in its rendered labels and claim text. Several temperature answers used the question's shorter “below 4 °C” wording. The provisional review treats the sill-temperature reference as recoverable in context.

| Metric | M-09R2-A | Corrected evidence-first |
| --- | ---: | ---: |
| Expected answer state | 12/16 | 14/16 |
| Fully correct replies | 12/16 | 12/16 |
| Protocol rejections | 2 | 2 |
| Required page hits | 18/20 | 16/20 |
| Exact offered spans | — | 22/22 |
| Raw response varied across repetitions | 2/8 cases | 2/8 cases |
| Validated reply varied across repetitions | 2/8 cases | 1/8 cases |
| State varied across repetitions | 0/8 cases | 0/8 cases |

The provisional review found factual support for 16/16 displayed claims per policy. That judgment concerns the assigned passages. Complete answers also require the correct referent, all material conditions and a valid rendered response. All offered candidate spans matched, including those on the rejected synthesis replies. The private per-case export retains validated quotes, and the exact private journal retains the rejected quotes. The shuffled review packets omit policy metadata and quote fields while preserving user-visible source labels. Provisional ratings were recorded by review ID before consulting the custody map. Independent grades remain pending. [Per-case results](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/review/per-case.json) · [Blinded questions](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/review/blinded-questions.jsonl) · [Blinded claims](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/review/blinded-claims.jsonl) · [Reviewer instructions](../../M-09R2-A/paired-generation/REVIEW.md)

## Usage and variation

Canonical request bytes fell from 57,184 to 28,454 (50.24%). FreeLLM reported 19,874 input and 517 output tokens for M-09R2-A, and 17,106 input and 1,197 output tokens for the candidate. Reported total usage fell from 20,391 to 18,303 (10.24%). The two zero-usage control responses make the full-sample comparison sensitive to provider metering. Removing that case from both arms gives 20,391 versus 16,011 reported tokens (21.48% lower). The sample, the provider's tokenizer and the revision behind the `free-ai` alias limit extrapolation.

Raw content varied on the assistant reference and synthesis for M-09R2-A, and on exclusion and synthesis for the candidate. Candidate exclusion was the only varied candidate reply that reached the user. The run stayed within the 262,144 local reservation and used the public free route with a zero-spend cap, a serial transport and the existing stop rules. The receipt records 32 usage observations and zero input isolation violations.

## Verification

The focused answer, generation and paired-export suite passed 72 tests. The beta startup selection passed 15 tests. Broader provider-privacy and conversation integration selections were interrupted in the local sandbox and remain unverified for this turn.

All 26 protected hashes matched before and after the run. The manifest hash was `8df52d5d02c98d6837940c3a4838079b8518bf815a7458d24790f4ce08f25736`. The bound candidate and cases were preserved after observing the results. The index remained empty. [Private journal](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/journal/journal.json) · [Provisional question ratings](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/review/provisional-questions-ratings.jsonl) · [Provisional claim ratings](/home/vittal/Projects/CYPHR-RAG/.m09r2b-paired-private/review/provisional-claims-ratings.jsonl)
