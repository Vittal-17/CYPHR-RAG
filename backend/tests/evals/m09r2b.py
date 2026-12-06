"""Run M-09's frozen fixture comparator through the evidence-first boundary."""

import argparse
import asyncio
import json
from pathlib import Path

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2
from app.domains.evidence_first import EVIDENCE_FIRST_INSTRUCTIONS, EvidenceFirstAnswers
from tests.evals import m09
from tests.evals.adapters import service
from tests.evals.protocol import completion


def candidate_service(trace, registry, embedding, fixture):
    fixture_create = trace.create

    async def create(*, messages, **options):
        if messages[0]["content"] != EVIDENCE_FIRST_INSTRUCTIONS:
            return await fixture_create(messages=messages, **options)
        header = {**messages[0], "content": ANSWER_INSTRUCTIONS_V2}
        response = await fixture_create(messages=[header, messages[1]], **options)
        trace.prompt = "\n".join(message["content"] for message in messages)
        if fixture.version == "v1":
            return response
        output = json.loads(response.choices[0].message.content)
        for claim in output.get("claims", ()):
            # V2 already assigns IDs to literal sentences in the passage. Only
            # encode that existing selection in the candidate's wire shape.
            claim["evidence"] = [{"id": ref, "quote": claim["text"]} for ref in claim["evidence"]]
        return completion(json.dumps(output, ensure_ascii=False))

    trace.create = create
    return service(trace, registry, embedding, fixture, answer_policy=EvidenceFirstAnswers())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "atlas"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.split = None
    raise SystemExit(asyncio.run(m09.run(args, service_factory=candidate_service,
                                        answer_instructions=EVIDENCE_FIRST_INSTRUCTIONS)))


if __name__ == "__main__":
    main()
