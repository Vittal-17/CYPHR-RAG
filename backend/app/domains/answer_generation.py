"""Grounding policy for ordinary application answer completions."""

import json
from types import SimpleNamespace

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, data_messages


GROUNDED_ANSWER_INSTRUCTIONS = ANSWER_INSTRUCTIONS_V2 + """
Only the supplied passages are eligible. A source exclusion restricts which
passages to use. Answer from remaining passages if they suffice. Never require
or attribute a fact to the excluded source.
Resolve a reference using the current question and the user's prior substantive
statements or questions. An instruction to pick or output something is not
evidence of an antecedent. If no referent is established, or multiple plausible
referents would materially change the answer, clarify instead of guessing or
substituting an unsolicited list. A clearly named subject takes precedence.
Keep all material qualifiers of each supported fact, including jointly required
conditions, exceptions, negation and limits. A yes/no question about one
condition does not make a second necessary condition optional. Keep the entire
condition attached to the claim it qualifies, and check each claim against the
specific passages assigned to it. Attribute conflicting positions separately.
"""


def grounded_answer_messages(messages):
    if messages[0]["content"] != ANSWER_INSTRUCTIONS_V2:
        return messages
    request = json.loads(messages[1]["content"])
    request["history"] = [turn for turn in request["history"] if turn["speaker"] == "user"]
    return data_messages(GROUNDED_ANSWER_INSTRUCTIONS, **request)


class GroundedAnswerProviders:
    """Apply grounding to normal answers without changing retrieval or beta dispatch."""

    def __init__(self, providers):
        self.providers = providers

    def get_provider_client(self, *args):
        client, provider, model = self.providers.get_provider_client(*args)

        async def create(*, messages, **kwargs):
            return await client.chat.completions.create(messages=grounded_answer_messages(messages), **kwargs)

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), provider, model

    def resolve_provider(self, *args, **kwargs):
        return self.providers.resolve_provider(*args, **kwargs)
