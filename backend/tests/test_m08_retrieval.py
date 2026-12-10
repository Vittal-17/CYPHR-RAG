"""M-08 retrieval behavior and real Atlas Local scope checks."""

import asyncio
import json
import math
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.domains.chat_answers import encode_data, evidence_data
from app.domains.document_registry import DELETED, READY
from app.domains.retrieval import (
    ABSTENTION, MAX_CONTEXT_BYTES, SOURCE_FOOTER, RetrievalService, explicit_identifiers, match_target_documents,
    referential_filenames, scope_filter,
)
from tests.evals.adapters import ATLAS_URI, ROOT, SCOPE, FixtureEmbedding, Trace, fixtures, service
from tests.evals.m08 import BASELINE_COMMIT, AblationRetrieval, ablation_store, compare_frozen, retrieval_config
from tests.evals.protocol import ProtocolFixture, completion as model_completion, response_json
from tests.evals.run_eval import deterministic_hash


def row(chunk_id, text, filename="field.pdf", score=0.9, **extra):
    return {"chunk_id": chunk_id, "filename": filename, "text": text, "score": score, **extra}


@pytest.mark.parametrize(("query", "expected"), [
    ("Which protest started in biology?", []),
    ("Look at test.pdf-old and bio.pdf.exe", []),
    ("Compare Test.PDF and bio.pdf.", ["test.pdf", "bio.pdf"]),
    ("Compare test and bio.", ["test.pdf", "bio.pdf"]),
    ("Use the CAFE\u0301.pdf", ["Café.pdf"]),
    ("Use the guide", []),
    # A content phrase that coincides with a filename stem must not scope the
    # turn to that file (D-11/Q35); it binds only with file intent.
    ("What does the policy say about reading room access for the night staff?", []),
    ("Is the reading room open to night staff?", []),
    ("Summarise the reading room", ["reading room.pdf"]),
    ("What does the reading room file say?", ["reading room.pdf"]),
    # A filename-shaped stem is its own reference, with or without intent verbs.
    ("Look at vittal_jg_resume please", ["Vittal_JG_Resume.pdf"]),
])
def test_filename_boundaries_and_multiple_matches(query, expected):
    names = ["test.pdf", "bio.pdf", "Café.pdf", "staff_guide.pdf", "field_guide.pdf", "reading room.pdf",
             "Vittal_JG_Resume.pdf"]
    assert match_target_documents(query, names) == expected


def test_gating_deduplicates_reserves_named_sources_and_bounds_context():
    rag = RetrievalService(None, None, None, min_score=0.7)
    outside = [row(str(value), "unqualified", score=value) for value in (
        None, 0.5, math.nextafter(0.7, 0), 1.01, math.nan, math.inf, True, "0.9",
    )]
    good = [
        row("first", "The code AB-301 is active", score=0.7),
        row("first", "Another row with the same ID"),
        row("repeat", " the CODE  ab-301 is ACTIVE "),
        row("oversized", "界" * MAX_CONTEXT_BYTES),
        row("other", "The service codes are documented in the handbook"),
        row("second-doc", "The code AB-301 is active", filename="ops.pdf"),
    ]
    selected = rag.select_evidence(outside + good, ["field.pdf", "ops.pdf"], {"ab-301"}, 2)
    assert [item["chunk_id"] for item in selected] == ["first", "second-doc"]
    assert sum(len(encode_data(evidence_data("C12", item)).encode()) + 1 for item in selected) <= MAX_CONTEXT_BYTES
    assert rag.select_evidence(good[:-1], ["field.pdf", "ops.pdf"], set(), 2) == []
    assert rag.select_evidence(good, [], {"ab-30"}, 3) == []
    assert not RetrievalService(None, None, None).score_is_eligible(row("neutral", "data", score=0.5))
    assert explicit_identifiers("Use /v2/reset on ABC-12, with AB-301.pdf", ["AB-301.pdf"]) == {"/v2/reset", "abc-12"}


def test_topic_switch_scans_current_scope_and_low_score_skips_generation():
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        evidence = {
            "first": {"doc_id": "old", "filename": "policy.pdf", "page": 1, "text": "The annual leave allowance is 20 days."},
            "second": {"doc_id": "new", "filename": "projects.pdf", "page": 1, "text": "The workshop cost is forty dollars."},
        }
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            prior = [
                {"role": "user", "content": "What is on policy.pdf?"},
                {"role": "assistant", "content": "Leave rules.\n\n### 📚 Sources:\n- **policy.pdf** (Page 1)"},
            ]
            completion.create = AsyncMock(wraps=completion.create)
            answer = await rag.generate_chat_response("What about workshop cost?", **SCOPE, chat_history=prior)
            assert "forty dollars" in answer
            assert trace.filenames == []
            completion.create.assert_awaited_once()
            assert all("### 📚 Sources:" not in m["content"] for m in completion.create.call_args.kwargs["messages"])
            completion.create.reset_mock()
            trace.reset()
            answer = await rag.generate_chat_response("What about ZZ-900?", **SCOPE, target_doc_id="new")
            assert answer == ABSTENTION and trace.prompt == ""
            completion.create.assert_not_awaited()

    asyncio.run(scenario())


def test_identifier_shaped_filename_stem_does_not_require_a_body_match():
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        text = "The intake valve is inspected monthly."
        evidence = {"manual": {"doc_id": "manual", "filename": "QX-714.pdf", "page": 1, "text": text}}
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            completion.create = AsyncMock(return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=response_json(text)))],
            ))
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            answer = await rag.generate_chat_response("Summarize QX-714", **SCOPE)
            assert answer.startswith(text)
            assert trace.filenames == ["QX-714.pdf"]
            completion.create.assert_awaited_once()

            completion.create.reset_mock()
            trace.reset()
            answer = await rag.generate_chat_response("What does QX-714 mean in QX-714.pdf?", **SCOPE)
            assert answer == ABSTENTION
            assert trace.filenames == ["QX-714.pdf"]
            completion.create.assert_not_awaited()

    asyncio.run(scenario())


def test_content_identifier_can_be_answered_from_a_different_document():
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        evidence = {
            "file": {"doc_id": "file", "filename": "QX-714.pdf", "page": 1, "text": "The intake valve is inspected monthly."},
            "index": {"doc_id": "index", "filename": "codes.pdf", "page": 1, "text": "QX-714 means the pump has overheated."},
        }
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            answer = await rag.generate_chat_response("What does QX-714 mean?", **SCOPE)
            assert "pump has overheated" in answer
            assert trace.filenames == []
            assert any(item["chunk_id"] == "index" for item in trace.rows)

    asyncio.run(scenario())


@pytest.mark.parametrize(("query", "prior", "expected"), [
    ("And the latter’s schedule?", ["Compare ops.pdf and field.pdf."], ["field.pdf"]),
    ("What about the former?", ["Compare ops.pdf and field.pdf."], ["ops.pdf"]),
    ("What do those documents recommend?", ["Compare ops.pdf and field.pdf."], ["ops.pdf", "field.pdf"]),
    ("What is in that document?", ["Summarize QX-714."], ["QX-714.pdf"]),
    ("What does it say about costs?", ["Summarize field.pdf."], ["field.pdf"]),
    ("What about workshop costs?", ["Summarize field.pdf."], []),
    ("Does it say when it opens?", ["Summarize field.pdf.", "Tell me about the workshops."], []),
    ("What does it say about costs?", [], []),
    ("What is in that document?", ["Compare ops.pdf and missing.pdf."], []),
])
def test_resolves_only_explicit_references_from_the_preceding_user_turn(query, prior, expected):
    history = [{"role": "user", "content": text} for text in prior]
    history.append({"role": "assistant", "content": "You should also check assistant.pdf."})
    docs = ["assistant.pdf", "field.pdf", "ops.pdf", "QX-714.pdf"]
    assert referential_filenames(query, history, docs) == expected


def test_referential_retrieval_keeps_current_explicit_document_and_scoped_prior_reference():
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        evidence = {
            name: {"doc_id": name, "filename": name + ".pdf", "page": 1,
                   "text": f"The inspection schedule in {name} is monthly."}
            for name in ("manual", "schedule")
        }
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            history = [
                {"role": "user", "content": "Read manual.pdf."},
                {"role": "assistant", "content": "Use schedule.pdf."},
            ]
            await rag.generate_chat_response("What does it say about inspections?", **SCOPE, chat_history=history)
            assert trace.filenames == ["manual.pdf"]
            assert [item["chunk_id"] for item in trace.rows] == ["manual"]
            trace.reset()
            await rag.generate_chat_response("What does it say in schedule.pdf?", **SCOPE, chat_history=history)
            assert trace.filenames == ["schedule.pdf"]
            assert [item["chunk_id"] for item in trace.rows] == ["schedule"]

    asyncio.run(scenario())


def test_budget_can_reserve_exact_evidence_without_discarding_a_requested_document():
    rag = RetrievalService(None, None, None)
    rows = [
        row("high-ranked", "a" * 170),
        row("other", "b" * 150, filename="ops.pdf"),
        row("path-prefix", "The endpoint /v2/reset/old is retained."),
        row("exact", "Use /v2/reset to reset the relay."),
        row("brief", "The new relay is ready.", filename="ops.pdf"),
    ]
    budget = 245
    selected = rag.select_evidence(rows, ["field.pdf", "ops.pdf"], {"/v2/reset"}, 2, context_budget=budget)
    assert [item["chunk_id"] for item in selected] == ["exact", "brief"]
    assert sum(len(encode_data(evidence_data("C12", item)).encode()) + 1 for item in selected) <= budget
    assert rag.select_evidence(rows[:3], [], {"/v2/reset"}, 3) == []


@pytest.mark.parametrize(("content", "structured_refusal", "expected", "has_sources"), [
    (ABSTENTION, None, ABSTENTION, False),
    ("I don't know. Please share more information.", None, ABSTENTION, False),
    ("Sorry, I don’t have enough information to answer that question.", None,
     ABSTENTION, False),
    ("I cannot determine the interval. The documents do not mention the interval.", None,
     ABSTENTION, False),
    ("I don't have enough information, so I can't answer for version 1.2.", None,
     ABSTENTION, False),
    (ABSTENTION + SOURCE_FOOTER + "- **manual.pdf** (Page 1)", None, ABSTENTION, False),
    (None, "I cannot answer this question.", ABSTENTION, False),
    ("The intake valve is inspected monthly.", None, "The intake valve is inspected monthly.", True),
    ("I cannot confirm the warranty. The intake valve is inspected monthly.", None,
     "I cannot confirm the warranty. The intake valve is inspected monthly.", True),
    ('The template says "I do not have enough information."', None,
     'The template says "I do not have enough information."', True),
    ("The documents do not mention quarterly service.", None,
     "The documents do not mention quarterly service.", True),
])
def test_explicit_generated_refusal_has_no_source_footer(content, structured_refusal, expected, has_sources):
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        evidence = {"manual": {"doc_id": "manual", "filename": "manual.pdf", "page": 1,
                               "text": "The intake valve is inspected monthly."}}
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            completion.create = AsyncMock(return_value=model_completion(
                response_json(content) if has_sources else content, refusal=structured_refusal,
            ))
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            answer = await rag.generate_chat_response("How often is the valve inspected?", **SCOPE, structured=True)
            assert answer.response == (expected + " [C1]" if has_sources else expected)
            assert [citation.chunk_id for citation in answer.citations] == (["manual"] if has_sources else [])
            assert [item["chunk_id"] for item in trace.rows] == ["manual"]
            completion.create.assert_awaited_once()

    asyncio.run(scenario())


def test_bounded_multi_document_pipeline_and_explicit_id():
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        evidence = {
            "left": {"doc_id": "left", "filename": "left.pdf", "page": 1, "text": "The blue drum holds 20 liters."},
            "right": {"doc_id": "right", "filename": "right.pdf", "page": 1, "text": "The blue drum holds 40 liters."},
            "outside": {"doc_id": "outside", "filename": "outside.pdf", "page": 1, "text": "The blue drum holds 400 liters."},
        }
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            question = "Compare left.pdf and right.pdf on blue drum capacity."
            await rag.generate_chat_response(question, **SCOPE)
            assert trace.filenames == ["left.pdf", "right.pdf"]
            assert {item["chunk_id"] for item in trace.rows} == {"left", "right"}
            trace.reset()
            await rag.generate_chat_response(question, **SCOPE, target_doc_id="right")
            assert trace.filenames == []
            assert [item["chunk_id"] for item in trace.rows] == ["right"]
            trace.reset()
            answer = await rag.generate_chat_response("Compare left.pdf and unavailable.pdf.", **SCOPE)
            assert answer == ABSTENTION and not trace.candidates and not trace.prompt

    asyncio.run(scenario())


def test_named_document_crowded_out_of_combined_candidate_window():
    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        evidence = {
            f"left-{index}": {"doc_id": "left", "filename": "left.pdf", "page": index + 1,
                              "text": "The blue drum capacity is twenty liters."}
            for index in range(50)
        }
        evidence["right"] = {"doc_id": "right", "filename": "right.pdf", "page": 1, "text": "The container can hold more."}
        chunks, records = await fixtures(evidence, embedding)
        async with ablation_store("offline", chunks, records, embedding.dimensions, use_lexical=False) as (collection, registry, _):
            trace = Trace(collection, completion)
            rag = service(trace, registry, embedding, completion)
            await rag.generate_chat_response("Compare left.pdf and right.pdf on blue drum capacity.", **SCOPE)
            assert len(trace.candidates) == 49
            assert {item["filename"] for item in trace.rows} == {"left.pdf", "right.pdf"}
            assert len(trace.rows) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["offline", "atlas"])
def test_dense_lexical_and_rrf_exclude_stale_deleted_and_wrong_provenance(mode):
    if mode == "atlas" and os.getenv("M03_ATLAS_LOCAL_URI") != ATLAS_URI:
        pytest.skip("Requires the allowlisted loopback Atlas Local instance.")

    async def scenario():
        embedding, completion = FixtureEmbedding(), ProtocolFixture()
        text = "The QX-714 manual documents the reserve crew payroll PIN."
        evidence = {"control": {"doc_id": "control", "filename": "control.pdf", "page": 1, "text": text}}
        chunks, records = await fixtures(evidence, embedding)
        for eid, values, status in (
            ("deleted", {}, DELETED),
            ("wrong-provider", {"embedding_provider": "other"}, READY),
            ("wrong-dimensions", {"embedding_dimensions": 512}, READY),
        ):
            chunks.append({**chunks[0], **values, "doc_id": eid, "chunk_id": eid})
            records.append({**records[0], "doc_id": eid, "status": status})
        async with ablation_store(mode, chunks, records, embedding.dimensions, use_lexical=True) as (collection, registry, _):
            for variant in ("dense", "bm25", "rrf"):
                trace = Trace(collection, completion)
                rag = service(trace, registry, embedding, completion, service_type=AblationRetrieval, variant=variant)
                filters = scope_filter(embedding, SCOPE)
                candidates = await rag.retrieve_candidates(embedding, "Reserve crew payroll PIN", filters, SCOPE, 24, 80)
                assert {item["chunk_id"] for item in candidates} == {"control"}
                assert {item["chunk_id"] for item in trace.candidates} == {"control"}
                for eid in ("deleted", "wrong-provider", "wrong-dimensions", "excluded-stale-attempt"):
                    answer = await rag.generate_chat_response("What is the payroll PIN?", **SCOPE, target_doc_id=eid)
                    assert answer == ABSTENTION

    asyncio.run(scenario())


def test_controlled_comparison_preserves_original_floors_and_configuration():
    path = ROOT / "docs/remediation/M-07/baseline-offline.json"
    baseline = json.loads(path.read_bytes())
    candidate = json.loads(path.read_bytes())
    candidate["configuration"]["retrieval"] = retrieval_config("dense", 0.5, None)
    candidate["provenance"]["commit"] = BASELINE_COMMIT
    candidate["deterministic_sha256"] = deterministic_hash(candidate)
    assert compare_frozen(baseline, candidate) == []
    candidate["categories"]["held-out"]["identifier"]["metrics"]["recall@6"] = 0.0
    candidate["deterministic_sha256"] = deterministic_hash(candidate)
    assert any(error.startswith("held-out/identifier/recall@6") for error in compare_frozen(baseline, candidate))
    candidate["configuration"]["models"]["embedding"] = "different"
    candidate["deterministic_sha256"] = deterministic_hash(candidate)
    with pytest.raises(ValueError, match="Incompatible evaluation configuration"):
        compare_frozen(baseline, candidate)
