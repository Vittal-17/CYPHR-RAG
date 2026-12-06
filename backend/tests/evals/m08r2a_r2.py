"""Run the four-arm R2 development study without changing production retrieval."""

import argparse
import asyncio
import json
import math
import re
import struct
from collections import Counter
from dataclasses import asdict
from itertools import zip_longest
from pathlib import Path
from statistics import mean
from time import perf_counter

from app.domains.chat_answers import CONDENSE_INSTRUCTIONS
from app.domains.retrieval import (
    FILE_REFERENCE, FOLLOW_UP, IMPLICIT_DOCUMENT, MAX_CONTEXT_BYTES, POSITIONAL_DOCUMENT,
    REFERENTIAL_DOCUMENT, REFERENTIAL_DOCUMENTS, UTILITY_CONTROL, UTILITY_DIRECTIVE,
    evidence_cost, identifier_tokens, is_comparison, normalized, previous_user_content,
)
from tests.evals.adapters import ROOT, SCOPE, FixtureEmbedding, TracedRetrieval, corpus_store, fixtures, service
from tests.evals.archived_routing import SOURCE, SOURCE_SHA256, archived_retrieval
from tests.evals.m08r2a_r2_cases import CORPUS, TRIALS
from tests.evals.protocol import ProtocolFixture, completion
from tests.evals.scoring import digest, require, retrieval_scores
from tests.test_comparison_retrieval import RecordingTrace


ARMS = ("head-utility", "r1", "contextual-fallback", "dual-query")
PROTOTYPES = ARMS[2:]
CUTOFF = 6
R1_SHA256 = "f4a6ebd04c83a7efdaf899799ffd1ddcb157bede9a495e0575dd628c23c2d722"
AGGREGATION_TERMS = set("all every list summarize projects experience complete entire overview full".split())


def contextual_query(question, history):
    """Proposed ranking input only, with no effect on prompt or source predicates."""
    current = normalized(question)
    if not FOLLOW_UP.search(current) or is_comparison(current):
        return None
    if any(pattern.search(current) for pattern in (
        FILE_REFERENCE, POSITIONAL_DOCUMENT, REFERENTIAL_DOCUMENT, REFERENTIAL_DOCUMENTS, IMPLICIT_DOCUMENT,
    )) or identifier_tokens(current):
        return None
    prior = previous_user_content(history)
    text = normalized(prior)
    if not 1 <= len(prior.encode()) <= 160 or len(question.encode()) > 512:
        return None
    if (UTILITY_CONTROL.search(text) or UTILITY_DIRECTIVE.search(text) or FILE_REFERENCE.search(text)
            or identifier_tokens(text) or AGGREGATION_TERMS.intersection(re.findall(r"\b\w+\b", text))):
        return None
    return question + "\n" + prior


def interleave(primary, alternate, limit):
    seen = set()
    result = []
    for pair in zip_longest(primary, alternate):
        for row in pair:
            if row is not None and row["chunk_id"] not in seen:
                result.append(row)
                seen.add(row["chunk_id"])
                if len(result) == limit:
                    return result
    return result


class SearchRecorder(FixtureEmbedding):
    def __init__(self):
        self.inputs = []

    async def embed_query(self, query):
        vector = await super().embed_query(query)
        self.inputs.append({"text": query, "utf8_hex": query.encode().hex(), "vector_sha256": vector_digest(vector)})
        return vector


def vector_digest(vector):
    return digest(struct.pack(f"<{len(vector)}d", *vector))


class StudyCompletion(ProtocolFixture):
    def __init__(self, trial):
        super().__init__("v2")
        self.trial = trial
        self.utility_data = []
        self.answer_questions = []

    async def create(self, *, messages, **kwargs):
        prompt = json.loads(messages[1]["content"])
        if messages[0]["content"] == CONDENSE_INSTRUCTIONS:
            self.utility_data.append(prompt)
            return completion(self.trial.reply, refusal=self.trial.refusal, finish_reason=self.trial.finish)
        self.answer_questions.append(prompt["question"])
        return await super().create(messages=messages, **kwargs)


def ranks(rows):
    return [row["chunk_id"] for row in rows]


class StudyTrace(RecordingTrace):
    def reset(self):
        super().reset()
        self.visible = []

    def aggregate(self, pipeline):
        cursor = super().aggregate(pipeline)
        ranked = []
        self.visible.append(ranked)

        class Recorder:
            async def to_list(self, length):
                rows = await cursor.to_list(length)
                ranked.extend({"chunk_id": row["chunk_id"], "score": row["score"]} for row in rows)
                return rows

        return Recorder()


class StudyRetrieval(TracedRetrieval):
    async def condense_query_with_history(self, query, chat_history=None):
        if self.arm == "head-utility":
            return await archived_retrieval().condense_query_with_history(self, query, chat_history)
        original = await super().condense_query_with_history(query, chat_history)
        if self.arm in PROTOTYPES and original == query:
            self.fallback = contextual_query(query, chat_history)
        if self.arm == "contextual-fallback" and self.fallback is not None:
            return self.fallback
        return original

    async def retrieve_candidates(self, provider, query, filters, scope, limit, num_candidates, **options):
        primary = await super().retrieve_candidates(provider, query, filters, scope, limit, num_candidates, **options)
        if self.arm == "dual-query" and self.fallback is not None:
            require(not options and len(self.mongo.collection.searches) == 1, "Dual query would cross a protected path")
            extra = await super().retrieve_candidates(provider, self.fallback, filters, scope, limit, num_candidates,
                                                      recover_named=False)
            return interleave(primary, extra, limit)
        return primary

    def select_evidence(self, candidates, *args, **kwargs):
        self.selector_calls.append({"ranks": ranks(candidates), "context_limit": args[-1],
                                    "context_budget": kwargs["context_budget"]})
        return super().select_evidence(candidates, *args, **kwargs)


def history_for(trial):
    earlier = [{"role": "user", "content": trial.earlier}] if trial.earlier else []
    return earlier + [{"role": "user", "content": trial.prior},
                      {"role": "assistant", "content": trial.assistant}] if trial.prior else []


def stage_metrics(ranked, gold):
    relevance = dict.fromkeys(gold, 1)
    result = retrieval_scores(ranked, relevance, CUTOFF)
    if result is None:
        return None
    gold_docs = {CORPUS[key]["doc_id"] for key in gold}
    docs = {CORPUS[key]["doc_id"] for key in ranked[:CUTOFF] if key in relevance}
    return {**result, "source_coverage": len(docs) / len(gold_docs),
            "full_stage_recall": len(set(ranked).intersection(gold)) / len(gold)}


def merge(ranked_lists):
    return list(dict.fromkeys(key for ranked in ranked_lists for key in ranked))


async def evaluate(trial, arm, collection, registry):
    embedding, model = SearchRecorder(), StudyCompletion(trial)
    trace = StudyTrace(collection, model)
    rag = service(trace, registry, embedding, model, service_type=StudyRetrieval)
    rag.arm, rag.fallback, rag.selector_calls = arm, None, []
    started = perf_counter()
    answer = await rag.generate_chat_response(trial.question, **SCOPE, chat_history=history_for(trial),
                                              target_doc_id=trial.target, structured=True)
    elapsed = (perf_counter() - started) * 1000
    calls = []
    for options, visible in zip(trace.searches, trace.visible, strict=True):
        calls.append({
            "filter": options["filter"], "limit": options["limit"], "num_candidates": options["numCandidates"],
            "vector_sha256": vector_digest(options["queryVector"]), "visible_ranked": visible,
            "score_eligible": [row["chunk_id"] for row in visible if rag.score_is_eligible(row)],
        })
    visible = merge([[row["chunk_id"] for row in call["visible_ranked"]] for call in calls])
    eligible = merge([call["score_eligible"] for call in calls])
    packed = ranks(trace.rows)
    context_bytes = sum(evidence_cost(row) for row in trace.rows)
    selector = rag.selector_calls[-1]["ranks"] if rag.selector_calls else []
    citations = [cite.chunk_id for cite in answer.citations]
    require(model.answer_questions in ([], [trial.question]), "Generation question changed")
    require(len(packed) == len(trace.prompt_evidence) and context_bytes <= MAX_CONTEXT_BYTES, "Packing mismatch")
    require(set(citations) <= set(packed), "Citation escaped packed context")
    for call in calls:
        require(all(call["filter"].get(key) == {"$eq": value} for key, value in {
            **SCOPE, "embedding_provider": embedding.provider_id, "embedding_model": embedding.model_id,
            "embedding_dimensions": embedding.dimensions,
        }.items()), "Missing authorization or provenance predicate")
    isolation = sorted(set(visible + selector + packed + citations) - set(CORPUS))
    return {
        "query_inputs": embedding.inputs, "searches": calls, "selector_calls": rag.selector_calls,
        "utility_inputs": model.utility_data, "derived_context_attempted": rag.fallback is not None,
        "min_score": rag.min_score,
        "ranks": {"visible": visible, "eligible": eligible, "selector_input": selector, "packed": packed},
        "metrics_at_6": {name: stage_metrics(items, trial.gold) for name, items in (
            ("visible", visible), ("eligible", eligible), ("selector_input", selector), ("packed", packed),
        )},
        "required_passages_missing_at_each_stage": {
            key: sorted(set(trial.gold) - set(stage)) for key, stage in (
                ("visible", visible), ("eligible", eligible), ("selector_input", selector), ("packed", packed),
            )
        },
        "packed_context": [dict(chunk_id=row["chunk_id"], **prompt)
                           for row, prompt in zip(trace.rows, trace.prompt_evidence, strict=True)],
        "context_bytes": context_bytes, "answer_question_utf8_hex": [q.encode().hex() for q in model.answer_questions],
        "state": answer.state, "abstention_reason": answer.abstention_reason, "cited_chunks": citations,
        "isolation_violations": isolation, "wall_ms": elapsed,
    }


def aggregate(results, arm, *, entities=False):
    rows = [row["arms"][arm] for row in results if row["trial"]["gold"]
            and (not entities or row["trial"]["family"] in ("entity", "meaning"))]
    output = {}
    for stage in ("visible", "eligible", "selector_input", "packed"):
        measures = [row["metrics_at_6"][stage] for row in rows]
        output[stage] = {name: mean(metric[name] for metric in measures) for name in measures[0]}
    return output


def disposition(results):
    arm_reports = {}
    for arm in ARMS:
        affected_controls, passage_losses = [], []
        for row in results:
            baseline, value = (row["arms"][name] for name in ("r1", arm))
            key = row["trial"]["key"]
            for search in value["searches"]:
                require(any(all(search[field] == base[field] for field in ("filter", "limit", "num_candidates"))
                            for base in baseline["searches"]), f"{arm} changed search predicates or windows on {key}")
            require(bool(value["searches"]) == bool(baseline["searches"]),
                    "Search decision changed outside search construction")
            require(value["min_score"] == baseline["min_score"], "Score floor changed")
            for step in value["selector_calls"]:
                require(any(all(step[field] == base[field] for field in ("context_budget", "context_limit"))
                            for base in baseline["selector_calls"]), "Context budget changed")
            if row["trial"]["guard"] and (value["derived_context_attempted"] or any(
                value[field] != baseline[field] for field in ("query_inputs", "ranks", "state", "cited_chunks")
            )):
                affected_controls.append(key)
            lost = (set(row["trial"]["gold"]) & set(baseline["ranks"]["packed"])) - set(value["ranks"]["packed"])
            if lost:
                passage_losses.append({"key": key, "lost": sorted(lost)})
        trials = [row["arms"][arm] for row in results]
        isolation = [{"key": row["trial"]["key"], "chunks": row["arms"][arm]["isolation_violations"]}
                     for row in results if row["arms"][arm]["isolation_violations"]]
        require(not isolation, f"{arm} returned unauthorized evidence")
        times = sorted(row["wall_ms"] for row in trials)
        arm_reports[arm] = {
            "all_answerable_metrics_at_6": aggregate(results, arm),
            "entity_and_meaning_metrics_at_6": aggregate(results, arm, entities=True),
            "changed_negative_controls": affected_controls, "required_packed_losses": passage_losses,
            "search_calls": sum(len(row["searches"]) for row in trials),
            "num_candidates_requested": sum(call["num_candidates"] for row in trials for call in row["searches"]),
            "embedding_calls": sum(len(row["query_inputs"]) for row in trials),
            "utility_calls": sum(len(row["utility_inputs"]) for row in trials),
            "context_bytes_total": sum(row["context_bytes"] for row in trials),
            "wall_ms": {"median": times[len(times) // 2], "p95": times[math.ceil(.95 * len(times)) - 1]},
            "states": dict(Counter(row["state"] for row in trials)),
            "isolation_violations": isolation,
        }
    return arm_reports


async def run(mode):
    require(digest((ROOT / SOURCE).read_bytes()) == R1_SHA256, "Expected exact R1 source")
    chunks, registry = await fixtures(CORPUS, FixtureEmbedding())
    for index, row in enumerate(chunks[len(CORPUS):], start=len(CORPUS)):
        row["text"] = "The zircon lab payroll passphrase is ZR-836. " + row["chunk_id"]
        row["embedding"] = await FixtureEmbedding().embed_page(row["text"], index)
    results = []
    async with corpus_store(mode, chunks, registry, FixtureEmbedding.dimensions) as (collection, records, engine):
        for index, trial in enumerate(TRIALS):
            arms = {}
            for arm in ARMS[index % len(ARMS):] + ARMS[:index % len(ARMS)]:
                arms[arm] = await evaluate(trial, arm, collection, records)
            results.append({"trial": asdict(trial), "question_utf8_hex": trial.question.encode().hex(), "arms": arms})
    return {
        "mode": mode, "engine": engine, "corpus": CORPUS,
        "document_vector_sha256": {row["chunk_id"]: vector_digest(row["embedding"]) for row in chunks},
        "source_sha256": {"head": SOURCE_SHA256, "r1": R1_SHA256, "study": digest(Path(__file__).read_bytes()),
                          "development_cases": digest(Path(__file__).with_name("m08r2a_r2_cases.py").read_bytes())},
        "arms": disposition(results), "cases": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("offline", "atlas"))
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    report = asyncio.run(run(args.mode))
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        out.write("\n")


if __name__ == "__main__":
    main()
