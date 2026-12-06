"""Isolated Atlas mock study and offline replay of the sealed MODEL-DEV-01 corpus."""

import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS
from app.domains.retrieval import evidence_cost
from llm_providers import TITLE_PROVIDER
from tests.evals.adapters import SCOPE, FixtureEmbedding, corpus_store, fixtures, service
from tests.evals.m08r2a_model_dev import (
    ARMS, ENTITY_INSTRUCTIONS, DevelopmentRetrieval, MockCompletion, RecordedEmbedding,
    completion_from_wire, history_for, load_plan, stage_metrics,
)
from tests.evals.m08r2a_model_wire import MockWire, fresh_journal, mock_allowances, read_journal
from tests.evals.m08r2a_r2 import StudyTrace, ranks
from tests.evals.scoring import canonical, digest, require, unique_keys


DRIVER = "model-dev-v3-atlas-mock-v1"


def cache_key(role, body_sha256, case, arm):
    if role in {"passage", "query"}:
        case = None
    if role in {"passage", "query", "r1"}:
        arm = None
    return role, body_sha256, case, arm


class Replay:
    def __init__(self, path, journal, plan):
        self.plan = plan
        self.responses = {}
        for row in journal["attempts"]:
            require(row["outcome"] == "completion_received", "Incomplete attempt in replay source")
            key = cache_key(row["role"], row["request_sha256"], row["case"], row["arm"])
            require(key not in self.responses, "Ambiguous replay request")
            saved = (path / f'{row["attempt"]:03d}.response.json').read_bytes()
            require(digest(saved) == row["saved_sha256"], "Response changed during read")
            self.responses[key] = json.loads(saved, object_pairs_hook=unique_keys)
        self.hits = 0
        self.misses = []

    async def post(self, stage, role, body, _unused, *, case=None, arm=None, reuse=False):
        expected = self.plan["models"][stage]["model"]
        require(body["model"] == expected, "Replay model mismatch")
        key = cache_key(role, digest(canonical(body)), case, arm)
        cached = self.responses.get(key)
        if cached is None:
            self.misses.append(key)
            if role == "generation":
                return {"choices": [], "usage": None}
            raise ValueError("Required utility or embedding request absent from replay")
        require(cached["model"] == expected, "Cached model mismatch")
        self.hits += 1
        return cached


class CachedEmbedding(RecordedEmbedding):
    def encode(self, text, position=None):
        # RecordedEmbedding sends these arguments to Replay.post. Its mock
        # response is deliberately empty so cache misses cannot synthesize vectors.
        return None


class CachedCompletion:
    def __init__(self, wire, case, arm):
        self.wire, self.case, self.arm = wire, case, arm
        self.model_id = wire.plan["models"]["generation"]["model"]

    async def create(self, *, messages, model, **kwargs):
        instructions = messages[0]["content"]
        if instructions == CONDENSE_INSTRUCTIONS:
            role = "original" if self.arm == "original" else "r1"
        elif instructions == ENTITY_INSTRUCTIONS:
            role = "entity"
        else:
            require(instructions == ANSWER_INSTRUCTIONS_V2, "Unknown replay instruction set")
            role = "generation"
        generation = role == "generation"
        body = {"model": model, "messages": messages, **kwargs,
                **({"stream": False} if generation else {"include_reasoning": False})}
        saved = await self.wire.post("generation" if generation else "utility", role, body, None,
                                     case=self.case["key"], arm=self.arm, reuse=role == "r1")
        return completion_from_wire(saved)


class Trace(StudyTrace):
    def reset(self):
        super().reset()
        self.answer_input = None

    async def create(self, *, messages, model, **kwargs):
        if messages[0]["content"] == ANSWER_INSTRUCTIONS_V2:
            self.answer_input = {"model": model, "messages": messages, **kwargs, "stream": False}
        return await super().create(messages=messages, model=model, **kwargs)


async def run_cases(mode, wire, plan, cases, corpus, on_case):
    offline = mode == "offline"
    embedding = CachedEmbedding(wire) if offline else RecordedEmbedding(wire)
    chunks, records = await fixtures(corpus, FixtureEmbedding())
    require(len(chunks) == len(corpus) + plan["design"]["excluded_twins"], "Excluded twins missing")
    vector_digests = {}
    for position, row in enumerate(chunks):
        key = row["chunk_id"]
        if key not in corpus:
            row["text"] = "The test toggle TB-232 stays locked during disassembly. Synthetic twin " + key
        vector = await embedding.embed_page(row["text"], position)
        vector_digests[key] = digest(canonical(vector))
        row["embedding"] = vector
    output = []
    async with corpus_store(mode, chunks, records, embedding.dimensions) as (collection, registry, metadata):
        for index, case in enumerate(cases):
            arms = {}
            for arm in ARMS[index % len(ARMS):] + ARMS[:index % len(ARMS)]:
                model_cls = CachedCompletion if offline else MockCompletion
                trace = Trace(collection, model_cls(wire, case, arm))
                embedding.case, embedding.arm, embedding.calls = case["key"], arm, []
                original_misses = len(wire.misses) if offline else 0
                rag = service(trace, registry, embedding, trace.completion, service_type=DevelopmentRetrieval)
                rag.llm.get_provider_client = lambda provider, model=None: (
                    SimpleNamespace(chat=SimpleNamespace(completions=trace)), provider,
                    plan["models"]["utility" if provider == TITLE_PROVIDER else "generation"]["model"],
                )
                rag.arm, rag.entity, rag.window_change_rejected = arm, None, False
                rag.entity_cap = plan["models"]["utility"]["entity_max_completion_tokens"]
                answer = await rag.generate_chat_response(case["question"], **SCOPE, chat_history=history_for(case),
                                                          structured=True)
                missing = wire.misses[original_misses:] if offline else []
                require(all(key[0] == "generation" for key in missing), "Missing replay vectors or utility response")
                visible, packed = ranks(trace.candidates), ranks(trace.rows)
                require(set(visible + packed) <= corpus.keys()
                        and not set(visible + packed).intersection(case.get("excluded", [])), "Isolation failure")
                require(all(cite.chunk_id in packed for cite in answer.citations), "Citation escaped packed scope")
                if trace.answer_input:
                    require(json.loads(trace.answer_input["messages"][1]["content"])["question"] == case["question"],
                            "Answer query bytes changed")
                searches = [{key: row[key] for key in ("filter", "limit", "numCandidates")} for row in trace.searches]
                for search in searches:
                    require(all(search["filter"].get(key) == {"$eq": value} for key, value in {
                        **SCOPE, "embedding_provider": embedding.provider_id, "embedding_model": embedding.model_id,
                        "embedding_dimensions": embedding.dimensions,
                    }.items()), "Expected authoritative predicates missing")
                arms[arm] = {
                    "query_vectors": embedding.calls, "searches": searches, "entity": rag.entity,
                    "window_change_rejected": rag.window_change_rejected, "visible": visible,
                    "score_eligible": ranks([row for row in trace.candidates if rag.score_is_eligible(row)]),
                    "packed": packed, "packed_bytes": sum(evidence_cost(row) for row in trace.rows),
                    "packed_retrieval_at_6": stage_metrics(packed, case["required"], corpus),
                    "prompt_sha256": digest(canonical(trace.answer_input)) if trace.answer_input else None,
                    "answer_prompt": trace.answer_input,
                    "answer": None if missing else {
                        "state": answer.state, "abstention_reason": answer.abstention_reason,
                        "claims": [vars(claim) for claim in answer.claims], "citations": [vars(cite) for cite in answer.citations],
                    },
                }
            require(all(row["searches"] == arms["r1"]["searches"] for row in arms.values()),
                    "An arm changed scoped candidate windows")
            record = {"key": case["key"], "arms": arms}
            if on_case:
                on_case(record)
            output.append(record)
    controls = {case["key"]: case["arms"] for case in output}
    require(all("switch" in row["packed"] for row in controls["owned-toggle"].values())
            and all(not row["packed"] and row["answer"]["state"] == "abstain"
                    for row in controls["hidden-toggle"].values()), "Isolation controls failed")
    return {"driver": DRIVER, "engine": metadata, "vectors": vector_digests, "cases": output}


async def atlas_mock(journal_path):
    plan, cases, corpus = load_plan()
    with fresh_journal(journal_path, plan, mock_allowances(plan)) as (journal, profiles):
        journal.state["driver"] = DRIVER
        journal.state["driver_sha256"] = digest(Path(__file__).read_bytes())
        journal.save()
        wire = MockWire(plan, journal, profiles)
        report = await run_cases("atlas", wire, plan, cases, corpus, journal.retain_case)
        require(len(wire.ledger) == sum(wire.counts.values()), "Mock attempt accounting mismatch")
        report.update(mock_requests=len(wire.ledger), reserved_tokens=wire.reserved,
                      cache_hits=dict(wire.cache_hits), external_inference_requests=0)
        journal.state["atlas_engine"] = report["engine"]
        journal.state["passage_vector_sha256"] = report["vectors"]
        journal.state["status"] = "completed"
        journal.save()
    return report


def scoped_searches(searches):
    # Mongo distinct order can differ between Atlas and the fixture engine.
    # A $nin operator is pure membership; preserve literal filters in traces.
    return [
        {**search, "filter": {
            key: {operator: sorted(value) if operator == "$nin" else value for operator, value in predicate.items()}
            for key, predicate in search["filter"].items()
        }} for search in searches
    ]


def compare_pair(atlas, replay):
    require(scoped_searches(atlas["searches"]) == scoped_searches(replay["searches"])
            and atlas["query_vectors"] == replay["query_vectors"] and atlas["entity"] == replay["entity"],
            "Replay changed scope, utility state or query vectors")
    if atlas["prompt_sha256"] != replay["prompt_sha256"]:
        replay["answer"] = None
        return False
    require(atlas["answer"] == json.loads(canonical(replay["answer"])), "Exact-prompt replay changed validated answer")
    return True


async def offline_replay(journal_path):
    plan, cases, corpus = load_plan()
    journal = read_journal(journal_path, plan)
    require(journal["status"] == "completed" and journal["driver"] == DRIVER
            and journal["driver_sha256"] == digest(Path(__file__).read_bytes())
            and len(journal["completed_cases"]) == len(cases), "Expected sealed, complete v3 Atlas mock journal")
    replay = Replay(journal_path, journal, plan)
    report = await run_cases("offline", replay, plan, cases, corpus, None)
    require(report["vectors"] == journal["passage_vector_sha256"], "Document vectors differ from Atlas")
    paired, unpaired = 0, []
    for index, (local, case) in enumerate(zip(report["cases"], journal["completed_cases"], strict=True), 1):
        raw = (journal_path / f"case-{index:02d}.json").read_bytes()
        require(digest(raw) == case["saved_sha256"], "Atlas case changed during replay")
        atlas = json.loads(raw, object_pairs_hook=unique_keys)
        require(local["key"] == atlas["key"] == case["key"], "Case mismatch")
        for name in ARMS:
            a, b = atlas["arms"][name], local["arms"][name]
            if compare_pair(a, b):
                paired += 1
            else:
                unpaired.append({"case": local["key"], "arm": name,
                                 "atlas_prompt_sha256": a["prompt_sha256"], "offline_prompt_sha256": b["prompt_sha256"],
                                 "atlas_packed": a["packed"], "offline_packed": b["packed"]})
    report.update(atlas_engine=journal["atlas_engine"], paired_case_arms=paired, unpaired_case_arms=unpaired,
                  saved_response_hits=replay.hits, external_inference_requests=0)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("atlas-mock", "offline-replay"))
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run = atlas_mock if args.mode == "atlas-mock" else offline_replay
    report = asyncio.run(run(args.journal))
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.write("\n")
    print(json.dumps({key: report[key] for key in ("mock_requests", "paired_case_arms", "external_inference_requests")
                      if key in report}))


if __name__ == "__main__":
    main()
