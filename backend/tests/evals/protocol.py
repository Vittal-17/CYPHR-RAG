"""Versioned bridge from the frozen literal extractor to M-09's JSON protocol."""

import json
from types import SimpleNamespace

from app.domains.chat_answers import ABSTENTION, ANSWER_INSTRUCTIONS, ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS
from tests.evals.adapters import FixtureCompletion
from tests.evals.scoring import sentences


def completion(content, *, refusal=None, finish_reason="stop"):
    return SimpleNamespace(choices=[
        SimpleNamespace(message=SimpleNamespace(content=content, refusal=refusal), finish_reason=finish_reason),
    ])


def response_json(text, evidence=("C1",)):
    return json.dumps({"state": "answer", "claims": [{"text": text, "evidence": list(evidence)}]})


class ProtocolFixture:
    """The original extractor decides text and refusals. V2 adds exact excerpt IDs."""

    def __init__(self, version="v2"):
        self.legacy = FixtureCompletion()
        self.version = version
        self.model_id = self.legacy.model_id if version == "v1" else "literal-context-extractor-v2"
        self.last_prose = None

    async def create(self, *, model, messages, **kwargs):
        system, user = (message["content"] for message in messages)
        data = json.loads(user)
        query = data["question"]
        if system == CONDENSE_INSTRUCTIONS:
            history = "\n".join(f"{entry['speaker']}: {entry['text']}" for entry in data["history"])
            return await self.legacy.create(
                model=model, messages=[{"content": f"History:\n{history}\n\nFollow-up: {query}\n\nStandalone Search Query:"}],
                **kwargs,
            )
        if system not in (ANSWER_INSTRUCTIONS, ANSWER_INSTRUCTIONS_V2):
            raise ValueError("Unexpected completion prompt")

        evidence = data["evidence"]
        context = "\n\n".join(
            f"Source: {row['filename']} (Page {row['page_start']})\nContext: {row['text']}" for row in evidence
        )
        original = await self.legacy.create(
            model=model, messages=[
                {"content": f"\n<context>\n{context}\n</context>\n\nQuestion:\n{query}"},
                {"content": query},
            ], **kwargs,
        )
        answer = original.choices[0].message.content
        self.last_prose = answer
        if self.version == "v1":
            return original

        if answer == ABSTENTION:
            return completion('{"state":"abstain"}')
        # Assign an ID only to a literal statement that actually came from
        # the prompt. The original extractor has no citation protocol.
        passages = {}
        for row in evidence:
            for sentence in sentences(row["text"]):
                passages.setdefault(sentence, row["id"])
        claims = [{"text": claim, "evidence": [passages[claim]]} for claim in sentences(answer)]
        return completion(json.dumps({"state": "answer", "claims": claims}, ensure_ascii=False))
