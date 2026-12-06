# MODEL-DEV-01 v3 · Separate phases and reservation ceilings

The preflight has one fixed ordered schedule. It uses synthetic strings and a single synthetic evidence card, separate from the development corpus and all grading labels.

| Probe | Input reserve | Completion reserve | Total |
| --- | ---: | ---: | ---: |
| Jina passage | 256 | 0 | 256 |
| Jina query | 512 | 0 | 512 |
| Groq default effort, plain 64 | 2,048 | 64 | 2,112 |
| Groq low effort, plain 64 | 2,048 | 64 | 2,112 |
| Groq low effort, plain 128 | 2,048 | 128 | 2,176 |
| Groq low effort, entity JSON 256 | 2,048 | 256 | 2,304 |
| FreeLLM grounded answer | 6,144 | 2,048 | 8,192 |
| FreeLLM evidence abstention | 6,144 | 2,048 | 8,192 |
| **Sealed schedule** | **21,248** | **4,608** | **25,856** |

The preflight hard ceiling is **8 attempts and 50,000 reserved tokens**. The schedule cannot use the 24,144-token difference to add probes, change caps or retry. The unchanged full study has its own **222-attempt, 750,336-token** ceiling. The cumulative administrative ceiling is **230 attempts and 800,336 tokens**. The exact scheduled preflight plus a full study at its existing maximum would reserve at most 776,192 tokens. An interrupted preflight keeps its reservations, and full-study approval would require charging earlier attempts to the cumulative ledger. Old mock attempts do not consume provider capacity.

| Provider | Preflight admission minimum | Additional full-study balance if later approved | Combined scheduled minimum if both share a quota window |
| --- | --- | --- | --- |
| Jina | 2 attempts and 768 free input tokens | 96 attempts and 43,008 free input tokens | 98 attempts and 43,776 free input tokens |
| Groq | 4 attempts and 8,704 free tokens | 54 attempts and 117,504 tokens | 58 attempts and 126,208 tokens |
| FreeLLM | 2 attempts and 16,384 free shared-IP tokens | 72 attempts and 589,824 tokens | 74 attempts and 606,208 tokens |

Preflight requires present-day nonbillable balance and rate evidence, including any organization-specific separate Groq input/output budgets. The published Groq planning cap is 30 RPM / 8,000 TPM. Three of the four consecutive Groq reservations can fit a clean minute at that ceiling. The fourth must wait. FreeLLM's first call needs signed current egress headroom, and both remaining-requests and remaining-tokens headers are required for each successful response. A lower observed balance tightens the local bound. Use the earlier, verified reset or expiry, with no automatic rollover or resume. The operator must confirm account/headroom after allowing for competing use. [v2 provider evidence](../PROVIDER-EVIDENCE.md) · [Groq limits](https://console.groq.com/docs/rate-limits) · [FreeLLM service limits](https://apisfreellm.com/)

Use one request at a time, at least three seconds between starts, 10 seconds to connect, 60 seconds to read and at most 75 seconds total for each attempt. Admission also checks the absolute 12-minute run deadline and the earliest allowance, evidence or approval expiry. At 64 KiB/request and 128 KiB/response, the schedule can hold at most 1.5 MiB of raw request and response bodies before projection. The durable journal and response projections are limited to 4 MiB. Provider and disk latency remain unmeasured.

Reserve the entire input and completion bounds before dispatch. Keep the debit on missing usage, HTTP failure, timeout, cancellation or interruption. Treat hidden reasoning as part of the output only under evidence that covers it in the signed maximum. A consistent breakdown is explanatory and never added again. A counter above the signed bound or the reservation stops the run. The authorized spend, real inference attempts and metered tokens for this preparation are **zero**. [Machine-readable limits](PREFLIGHT-MANIFEST.json)
