# MODEL-DEV-01 full study

One synthetic pass of the original 18 cases, nine pairs and four arms. Selection and review criteria remain in [the original study design](../DESIGN.md). The sealed fixture, published controls, earlier journals and frozen evaluator authority are unchanged. The full study uses one explicit local operator authorization.

## Configuration and budget

The saved Groq low-128 reply was “Does it latch after cooling?” The user history names “the paper iris catch.” The stopped reply repeated the question without resolving its referent, so it failed semantically, even with literal matching set aside. It reported 98 completion tokens including 83 reasoning tokens. The low-256 entity probe returned the wrong state. Keep these results unchanged. Use Groq GPT-OSS-20B at low effort with a 256-token cap for plain responses and a 512-token cap for entity JSON as experimental settings. The study records valid wrong answers, unresolved references, refusals and truncated completions without reissuing them.

| Provider and role | Max attempts | Input + completion per attempt | Reserved tokens |
| --- | ---: | ---: | ---: |
| Jina v3/768 passage | 24 | 256 + 0 | 6,144 |
| Jina v3/768 query | 72 | 512 + 0 | 36,864 |
| Groq GPT-OSS-20B plain | 36 | 2,048 + 256 | 82,944 |
| Groq GPT-OSS-20B entity | 18 | 2,048 + 512 | 46,080 |
| FreeLLM free-ai grounded generation | 72 | 6,144 + 2,048 | 589,824 |
| **Study only** | **222** | | **761,856** |

The prior eight probes retained 25,856 local tokens and reported 3,510 usage tokens. The aggregate administrative ceiling including the separately capped prior phase is 230 attempts and 811,856 local reserved tokens. The study execution never uses the preflight journal for cached completions or vectors. The original capabilities probe texts are unrelated to the sealed studies. The run deduplicates exact passage/query bodies and the same case's exact R1 utility envelope across eligible arms; it sends separate grounded requests for distinct case–arm pairs. The planned ceilings are designed for zero cache hits.

Local caps are research reservations. Chat framing, tokenizer identity, provider model weights/revisions and the coverage of hidden-token counters remain unverified. Byte guards only constrain payload sizes. The run retains the complete reservation regardless of reported usage, stops on missing/inconsistent or over-reserve usage, and requires the Groq reasoning count. An over-reserve observation also lowers the locally tracked allowance if it establishes additional usage. Provider usage and local reservations are reported separately. Confirm zero-spend routing in the same dedicated accounts before dispatch.

## Local authorization and admission

The operator has authorized one synthetic full study, reported-usage research and quota discovery on the first scheduled FreeLLM answer. At dispatch, `--authorize-local` also confirms that the same dedicated Jina key, Groq free organization and public IP are in use, paid routing and top-ups remain off, and no other consumers have used or will use the allowances since the preflight. If any of those facts changed, stop before dispatch. The archived signed preflight remains under its original controls.

The runner checks the sealed study and all 26 protected artifacts. It verifies the original receipt and uses the completed archive only as historical account evidence. The new journal has a fixed private path and is created exclusively. The study is capped at 90 minutes and must stay in the preflight's UTC quota day. Local balances account for preflight debits and never credit upstream refills.

| Provider | Study admission |
| --- | --- |
| Jina | Require 43,008 free tokens after preflight debits. The 96-request figure is a study cap. The preflight measured tokens and did not report a daily request balance. Local rolling ceilings are 100 RPM / 100,000 TPM, capped by the archived account profile. |
| Groq | Require at least 129,024 tokens and 54 requests in carried-forward conservative free allowance. The last preflight ledger retained 191,296 tokens and 996 requests. Use up to 30 RPM / 8,000 TPM and tighten from current response headers. |
| FreeLLM | The first scheduled answer reserves one request and 8,192 tokens. Both same-IP headers must cover the remaining maximum after the initial debit. No separate discovery call. |

The run admits one request at a time with at least three seconds between starts, TLS verification, 10 seconds to connect, 60 seconds to read and 75 seconds per attempt. Groq's observed minute headroom and reported reset can delay dispatch while the local rolling ledger continues to enforce RPM and TPM. Same-IP and daily counters only tighten available capacity, except for the explicitly approved first-answer discovery. HTTP failure, rate limiting, transport or accounting failure, provider identity changes, isolation violations or deadline expiry stop execution. No retry, resume, rollover, fallback or paid route is available. Exact accepted HTTP 200 response bodies, including malformed bodies within the byte limit, remain in private custody. Non-200 status and sanitized headers are recorded without storing an untrusted error body.

## Fish operator commands

Run from `/home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend`. Atlas Local must be ready on loopback port 27029. Load dedicated credentials only into the owner terminal from which the study will run. Fish keeps the newly entered keys scoped to this block. The public FreeLLM bearer is set by the adapter.

```fish
begin
    umask 077
    set -l p /home/vittal/.cyphr-preflight.K0URX6W0
    set -l py /tmp/cyphr-r1/python
    cd /home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend; or exit 1

    set -lx JINA_EVAL_API_KEY $JINA_EVAL_API_KEY
    set -lx GROQ_EVAL_API_KEY $GROQ_EVAL_API_KEY
    if not test -n "$JINA_EVAL_API_KEY"
        read --silent --export --prompt-str 'Jina evaluation key: ' JINA_EVAL_API_KEY; or exit 1
    end
    if not test -n "$GROQ_EVAL_API_KEY"
        read --silent --export --prompt-str 'Groq evaluation key: ' GROQ_EVAL_API_KEY; or exit 1
    end

    env PYTHON_DOTENV_DISABLED=1 LD_LIBRARY_PATH="$py/lib" \
        "$py/bin/python3.12" -m tests.evals.m08r2a_full_study live-study \
        --journal "$p/full-study-journal" --authorize-local
end
```

To verify the archive and proposed admission offline, use `check-admission --journal /home/vittal/.cyphr-preflight.K0URX6W0/full-study-journal` with the same interpreter and unset credentials. Only the live command uses `--authorize-local`.

Run the export even if the study stops. For a killed process, first run `seal-interrupted --journal "$journal"` with credentials unset after verifying the process has exited. The offline export uses recorded request and response bytes, including captured vectors and validated completions. It reports any rank/prompt divergence, omits unpaired replay answer comparisons and excludes incomplete pairs from aggregate metrics.

```fish
set -l p /home/vittal/.cyphr-preflight.K0URX6W0
set -l py /tmp/cyphr-r1/python
env -u JINA_EVAL_API_KEY -u GROQ_EVAL_API_KEY PYTHON_DOTENV_DISABLED=1 LD_LIBRARY_PATH="$py/lib" \
    "$py/bin/python3.12" -m tests.evals.m08r2a_full_study export \
    --journal "$p/full-study-journal" --out "$p/full-study-review"
```

Supply only the two blinded JSONL files to independent reviewers. Keep the arm mapping, prompts, scores and raw journal with the custodian. Reviewers apply the original atomic-claim and question rubrics. Required-page overlap and valid evidence IDs are mechanical measurements. Claim entailment, answer correctness, antecedent judgment and promotion criteria remain pending independent review. Frozen diagnostics and milestone acceptance remain open.

## Historical mock verification

The earlier mocked Atlas run completed 18 cases and 72 replayed case–arm pairs with unchanged ranks, zero isolation violations, 141 intercepted requests and no external inference. The affected regression selection passed 247 tests. The original unconfigured trust-lock test passed separately with the archived V3 plan without the owner anchor. The current owner trust binding, original receipt and all 26 protected hashes remain intact. The mock reservations and outcomes describe the test transport. [Mock receipt](MOCK-RECEIPT.json)
