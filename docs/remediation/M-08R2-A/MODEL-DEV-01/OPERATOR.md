# MODEL-DEV-01 v2 · Operator review

## Inspect on CachyOS

Use the pinned R1/R2 worktree and project Python 3.12 environment. From `backend/`, use a fresh output file and, for a durable inspection, an absent journal path inside a private local directory.

```sh
PYTHON_DOTENV_DISABLED=1 python -m pytest -q tests/test_m08r2a_model_dev.py tests/test_m08r2a_model_wire.py
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m08r2a_model_dev \
  --inspect /tmp/model-dev-v2-dry.json --journal /tmp/model-dev-v2-journal
```

Only HTTPX MockTransport is constructed. There is no live flag, secret reader, default HTTP transport, provider SDK dispatch or beta activation. The dry-run journal uses simulated elapsed time and confirmed mock allowances. Its outbound test blocks DNS lookup, socket connects and datagram sends. Inspect the exact synthetic request bodies, stages, cache hits and paired evidence traces in the dry-run file. The fixed allowed destinations are the Jina embeddings, Groq chat completions and FreeLLM chat completions POST endpoints in the manifest. Only the FreeLLM request supplies an authorization header, with the public literal `Bearer free`. [Execution manifest](EXECUTION-MANIFEST.json) · [Dry-run receipt](DRY-RUN-RECEIPT.json)

## Restore and review evidence

The journal atomically persists an in-flight debit before dispatch. The response files are private, hashed projections. They retain exact returned vector values and preserve answer content, refusal, finish reason and usage fields needed for offline review. Raw reasoning text and unrelated metadata are dropped. Completed four-arm cases are persisted separately. Request body hashes bind the projections to the case and role, and the journal pins the plan and mock allowance-profile digests. File hashes detect accidental changes. They do not authenticate a locally edited and re-sealed directory.

A failure or incomplete exit seals the run with its recorded debits. No invocation reopens an existing directory for sending. `read_journal(path, plan)` verifies the journal and completed response hashes. `seal_interrupted(path, plan)` explicitly seals a process-killed journal after acquiring its lock, marking in-flight attempts as uncertain without returning their allowance. Review locally, and leave incomplete pairs unscored. Provider budget rollover, an expired Retry-After or a new client do not authorize another segment. No retries, rotation or fallback.

Only exact embedding requests reuse a vector, keyed by model/destination, task and serialized body. R1 and contextual arms can reuse the same case's identical R1 utility body, including its stop/refusal metadata. That is the same upstream outcome even when the R1 application rejects it. Original utility, structured entity utility and grounded answer requests are separate. No grounded answer is shared across arms. The saved model outputs and case–arm metadata support independent review and offline replay. An Atlas replay driver and owner-approved live transport remain prerequisites for real execution.

## Required approval and evidence

1. Obtain explicit owner approval of one study revision, all three exact destinations and model identities, the fixed synthetic corpus and prompts, retention/data-transfer disposition and zero-cost operation. Confirm Jina's actual free balance and no billing path, the Groq organization's available minute and daily limits and no paid service tier, and FreeLLM's remaining budget on the same coordinated public IP before the earliest reset. Establish a source of present-day evidence for egress headroom without sending a request under this approval-pending package. Unknown competing consumers, unset balances or expired evidence block live admission. Keep the approved identity and egress fixed.
2. Obtain provider-specific tokenizer and framing evidence, deployed model revision or an explicit owner provenance disposition, and a reliable accounting contract for output including hidden reasoning. Confirm the live capability and counter semantics in a separately authorized step. The current public sources, historical JV use and byte guard leave these requirements unresolved. [Provider audit](PROVIDER-EVIDENCE.md) · [Required headroom](BUDGET.md)
3. Review any future live transport as a separate change. It must fail closed on unknown profile values, require current zero-cost evidence and exact tokenizer preflight, accept only manifest-checked synthetic inputs and exact HTTPS POSTs with no ambient proxies, redirects, inherited credentials or provider fallback. Use separate approved evaluation credentials for Jina and Groq, supplied only at runtime after approval. Cap artifact space, attempts, budgets, pacing and deadlines before any outbound dispatch. Review all controls using mocks first.
4. Verify Atlas Local against freshly pinned vectors using indexed positive and excluded controls. Keep tenant/KB, READY/published, embedding provenance and document constraints independent of semantic text. Run one predeclared study with original answer instructions and validator, store complete paired prompts and responses, and use those bytes for offline replay without provider calls. Disclose any partial result, provider protocol difference, scope failure or unpaired prompt. Keep frozen gate and prior evidence authority unchanged.
5. Export blinded materials for independent review. A development result supplies neither an acceptance grade nor authority to activate a provider or change a frozen gate. [Acceptance matrix](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

## Verification and patch

The dry run completed all 18 cases with 148 intercepted requests, zero external inference and 602,880 simulated reservation tokens. All 72 case–arm traces match the v1 mock inspection. The output provider and request-level accounting changed. The wire, entity and prior routing checks passed 143 tests with two Atlas cases deselected. All 26 protected artifacts and the prior R1/R2 evidence matched. The preserved frozen results still show 63 v2 diagnostics per engine. [Dry-run receipt](DRY-RUN-RECEIPT.json)

The transport patch is an overlay against the original MODEL-DEV-01 v1 preparation, which was already uncommitted. It covers only the evaluation harness, tests and plan files. The generated receipt and patch file are separate review artifacts. [Transport patch](MODEL-DEV-01-v2-transport.patch)

Explicit owner approval and verified live prerequisites remain pending.
