# MODEL-DEV-01 v2 · Request and resource budget

One pass of 18 cases × four arms. Embed each distinct passage or query body once. Reuse an eligible R1 utility response only within the same case and identical envelope. Issue at most one grounded answer per case–arm. Offline replay, review and database probes make no inference requests. The eight excluded synthetic rows are embedded so isolation probes test an indexed counterexample.

| Role | Attempts | Input reserve per attempt | Output reserve per attempt | Token ceiling |
| --- | ---: | ---: | ---: | ---: |
| Jina passage | 24 | 256 | 0 | 6,144 |
| Jina query | 72 | 512 | 0 | 36,864 |
| Groq original and R1 utility | 36 | 2,048 | 64 | 76,032 |
| Groq structured entity utility | 18 | 2,048 | 256 | 41,472 |
| FreeLLM grounded answer | 72 | 6,144 | 2,048 | 589,824 |
| **Whole study** | **222** | | | **750,336** |

## Required headroom before approval

| Provider | Minimum confirmed balance for a complete worst-case run | Additional limits |
| --- | --- | --- |
| Jina | 43,008 unexpired free input tokens and capacity for all 96 calls on the dedicated evaluation key | Start with the lower published ceiling of 100 RPM / 100,000 TPM, and use the lower limit if the actual key or egress budget is tighter. The free token allotment is shared across Jina endpoints. [Jina embedding API](https://jina.ai/embeddings/) · [API reference](https://api.jina.ai/docs) |
| Groq | 54 requests and 117,504 combined tokens available in the actual organization window. The component maxima are 110,592 input and 6,912 output. | Use the lower of organization headroom and 30 RPM / 8,000 TPM. Verify the actual daily request and token balances and the reset boundaries. If separate input or output minute caps apply, enforce them too. At 8,000 TPM three 2,304-token reservations fit a minute. A fourth must wait for capacity. [Groq rate limits](https://console.groq.com/docs/rate-limits) |
| FreeLLM | 72 requests and 589,824 combined tokens remaining on the same public IP and UTC quota day after allowing for other use. Input and completion reserves are 442,368 and 147,456. | Published maxima are 10,000 requests/day and 10M tokens/day, with UTC midnight reset, one request/second, burst up to three and two in flight. This study uses one in flight, three seconds between starts, and neither burst nor rollover capacity. Observed remaining headers can lower the starting headroom. [FreeLLM limits and data handling](https://apisfreellm.com/) |

Caps in the manifest are planning ceilings. Mock headroom comes from synthetic profiles and establishes no account or IP availability. Real admission needs independently confirmed nonbillable quota and the available economic and rolling limits from the actual key, organization and IP. The rolling test uses reserved input plus output, and takes no credit for provider-side prompt cache hits. For FreeLLM, both daily counters must be available and unambiguous. A public IP shared with uncontrolled traffic cannot be reserved by the local ledger.

## Reservation and stopping

Reserve before dispatch and retain the full local charge even on unknown usage, timeouts, cancellation or lower reported usage. Record consistent provider accounting separately. A valid hidden-token count is part of completion usage under a verified accounting contract. Do not subtract it or count it twice. If the service cannot establish what its counters cover, live admission remains blocked. An over-cap reported counter stops the run, including when otherwise inconsistent usage prevents reconciliation. The mock path checks encoded sizes independently. FreeLLM's guard is full serialized UTF-8 body plus 1,024 bytes of framing headroom. It is a byte guard, with no verified conversion to provider input tokens.

Use one serial dispatch across providers, a three-second minimum start gap and a 75-second total attempt deadline, with 10 seconds for connect and 60 for read. Deadline and allowance expiry are checked before dispatch, including time spent waiting for rolling capacity. The first failed transport, non-200 response, invalid envelope, model mismatch or unverified FreeLLM quota headers seals the run. HTTP 429 records sanitized Retry-After and seals immediately. A genuine provider content refusal is recorded and processed by the same response validator. There are zero automatic retries. The absolute 90-minute deadline takes precedence over the untruncated serial ceiling of (222 × (75 + 3)) seconds, or 4 h 48 min 36 s.

The 64 KiB request and 128 KiB response caps bound worst-case raw payloads to 41.625 MiB for 222 attempts. The journal and retained projected responses have a separate 64 MiB cap. The 96 raw 768-element float64 vectors occupy at most 589,824 bytes before serialization and database/index overhead. Atlas CPU, storage and measured latency remain execution observations. The mock schedule uses a virtual clock and provides no throughput estimate.

The authorized spend is **0**. No paid plan, auto-top-up, billing path, provider fallback or key/IP change can supply missing capacity. All live attempts, provider-metered tokens and charges for this revision are **0**. [Machine-readable caps](EXECUTION-MANIFEST.json)
