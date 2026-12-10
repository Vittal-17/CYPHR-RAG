"""An unqualified request must not receive an unjustified definitive answer.

When the evidence pack names several distinct candidates for the requested noun
(for example a cold cabinet and a dry cabinet), the server asks which one is
meant instead of letting a completion pick one silently. The cases below are
fresh and independent of the binding corpus.
"""

import asyncio
import json

from app.domains.chat_answers import CLARIFICATION, CONDENSE_INSTRUCTIONS, PARTIAL_NOTICE, ChatAnswer, Claim
from app.domains.retrieval import entity_candidates, entity_clarification
from tests.evals.adapters import SCOPE, FixtureEmbedding, Trace, TracedRetrieval, corpus_store, fixtures, service
from tests.evals.protocol import ProtocolFixture, completion


COLD = "The cold cabinet holds kelp samples at 4 degrees Celsius."
DRY = "Dried algae slides go in the dry cabinet."


def passage(doc, text, page=1):
    return {"doc_id": doc, "filename": f"{doc}.pdf", "page": page, "text": text}


def cabinet_manual():
    return {
        "cabinet-cold": passage("kelp-lab", COLD),
        "cabinet-dry": passage("kelp-lab", DRY),
    }


class FlatEmbedding(FixtureEmbedding):
    """Rank every page equally so retrieval cannot decide the question."""

    async def embed_page(self, text, position):
        return [1.0] + [0.0] * (self.dimensions - 1)

    async def embed_query(self, query):
        return [1.0] + [0.0] * (self.dimensions - 1)


class GatedRetrieval(TracedRetrieval):
    """The production lane with the entity clarification gate enabled."""

    _entity_clarification = True


class FixedClaims(ProtocolFixture):
    """Report the given facts as an answer, citing the rows that contain them."""

    def __init__(self, facts, *, state="answer"):
        super().__init__()
        self.facts = facts
        self.state = state
        self.calls = 0

    async def create(self, *, messages, **kwargs):
        data = json.loads(messages[1]["content"])
        if messages[0]["content"] == CONDENSE_INSTRUCTIONS:
            return completion(data["question"])
        self.calls += 1
        claims = [{"text": fact, "evidence": [row["id"]]}
                  for fact in self.facts for row in data["evidence"] if fact in row["text"]]
        if claims:
            return completion(json.dumps({"state": self.state, "claims": claims}))
        return completion(json.dumps({"state": "abstain"}))


async def evaluate(question, evidence, facts, *, state="answer", gated=True):
    embedding, model = FlatEmbedding(), FixedClaims(facts, state=state)
    chunks, records = await fixtures(evidence, embedding)
    async with corpus_store("offline", chunks, records, embedding.dimensions) as (collection, registry, _):
        trace = Trace(collection, model)
        rag = service(trace, registry, embedding, model, service_type=GatedRetrieval if gated else TracedRetrieval)
        return await rag.generate_chat_response(question, **SCOPE, structured=True)


def test_candidates_are_named_pairs_from_the_pack():
    assert entity_candidates("What is the cabinet for samples?", [COLD, DRY]) == {"cold cabinet", "dry cabinet"}
    assert entity_candidates("What is the cabinet for samples?", [COLD]) == set()


def test_gate_passes_answers_that_already_name_an_entity():
    answer = ChatAnswer("The cold cabinet holds kelp samples.", "answer",
                        claims=(Claim("The cold cabinet holds kelp samples.", ("C1",)),))
    evidence = {"C1": type("Entry", (), {"text": COLD})(), "C2": type("Entry", (), {"text": DRY})()}
    assert entity_clarification(answer, "What does the cold cabinet hold?", evidence) == answer


def test_gate_passes_answers_that_account_for_every_candidate():
    claims = (Claim(COLD, ("C1",)), Claim(DRY, ("C2",)))
    answer = ChatAnswer("Two cabinets are present.", "answer", claims=claims)
    evidence = {"C1": type("Entry", (), {"text": COLD})(), "C2": type("Entry", (), {"text": DRY})()}
    assert entity_clarification(answer, "What is the cabinet for samples?", evidence) == answer


def test_gate_converts_an_unqualified_definitive_answer_to_clarification():
    answer = ChatAnswer("The cold cabinet holds kelp samples.", "answer",
                        claims=(Claim("The cold cabinet holds kelp samples.", ("C1",)),))
    evidence = {"C1": type("Entry", (), {"text": COLD})(), "C2": type("Entry", (), {"text": DRY})()}
    result = entity_clarification(answer, "What is the cabinet for samples?", evidence)
    assert (result.state, result.response, result.claims) == ("clarify", CLARIFICATION, ())


def test_unqualified_request_with_two_named_candidates_requests_clarification():
    result = asyncio.run(evaluate("What is the cabinet for samples?", cabinet_manual(), [COLD]))
    assert (result.state, result.response, result.citations, result.claims) == ("clarify", CLARIFICATION, (), ())


def test_explicit_candidate_selection_answers_normally():
    result = asyncio.run(evaluate("What does the cold cabinet hold?", cabinet_manual(), [COLD]))
    assert (result.state, tuple(claim.text for claim in result.claims)) == ("answer", (COLD,))


def test_single_candidate_pack_answers_normally():
    single = {"cabinet-cold": passage("kelp-lab", COLD)}
    result = asyncio.run(evaluate("What is the cabinet for samples?", single, [COLD]))
    assert (result.state, tuple(claim.text for claim in result.claims)) == ("answer", (COLD,))


def test_competing_sources_with_one_candidate_each_request_clarification():
    north = "The north pump pressure rating is 6 bar."
    south = "The south pump pressure rating is 9 bar."
    evidence = {"pump-north": passage("north-log", north), "pump-south": passage("south-log", south)}
    result = asyncio.run(evaluate("What is the pump pressure rating?", evidence, [north]))
    assert (result.state, result.response) == ("clarify", CLARIFICATION)


def test_answer_accounting_for_both_candidates_survives_the_gate():
    result = asyncio.run(evaluate("What is the cabinet for samples?", cabinet_manual(), [COLD, DRY]))
    assert result.state == "answer"
    assert {claim.text for claim in result.claims} == {COLD, DRY}


def test_partial_answer_state_is_left_to_the_runtime():
    answer = ChatAnswer("The cold cabinet holds kelp samples. " + PARTIAL_NOTICE, "partial_answer",
                        claims=(Claim("The cold cabinet holds kelp samples.", ("C1",)),))
    evidence = {"C1": type("Entry", (), {"text": COLD})(), "C2": type("Entry", (), {"text": DRY})()}
    assert entity_clarification(answer, "What is the cabinet for samples?", evidence) == answer


def test_ordinary_answerable_control_is_untouched():
    heater = "The muster point heater is set to 18 degrees."
    evidence = {"heater": passage("station-log", heater)}
    result = asyncio.run(evaluate("What temperature is the muster point heater set to?", evidence, [heater]))
    assert (result.state, tuple(claim.text for claim in result.claims)) == ("answer", (heater,))


def test_which_question_selects_a_candidate_and_answers_normally():
    # "Which" requests a selection, so an answer naming the matching candidate
    # stands even though the pack holds both.
    north = "The north pump pressure rating is 6 bar."
    south = "The south pump pressure rating is 9 bar."
    evidence = {"pump-north": passage("north-log", north), "pump-south": passage("south-log", south)}
    result = asyncio.run(evaluate("Which pump has a pressure rating of 9 bar?", evidence, [south]))
    assert (result.state, tuple(claim.text for claim in result.claims)) == ("answer", (south,))


def test_archived_fixture_rig_keeps_the_gate_off():
    # The binding comparator reproduces historical generation; the seam keeps
    # this correction from moving its frozen results.
    result = asyncio.run(evaluate("What is the cabinet for samples?", cabinet_manual(), [COLD], gated=False))
    assert (result.state, tuple(claim.text for claim in result.claims)) == ("answer", (COLD,))
