"""Replay pre-M-08R2-A study inputs from a verified evaluation fixture."""

from functools import cache
from pathlib import Path
from types import ModuleType

from tests.evals.scoring import digest, require

REVISION = "03bea108751c0cec156f372fa6d5f710d6dbd486"
SOURCE = "backend/app/domains/retrieval.py"
SOURCE_SHA256 = "e8efe61697e63f628339dd27e421d44f9777cb07ea962f0c87be80cdad27c797"
SNAPSHOT = Path(__file__).with_name("fixtures") / f"retrieval-{REVISION[:7]}.py.txt"


@cache
def archived_retrieval():
    raw = SNAPSHOT.read_bytes()
    require(digest(raw) == SOURCE_SHA256, "Archived routing source hash mismatch")
    module = ModuleType("archived_cyphr_retrieval")
    exec(compile(raw, f"{REVISION}:{SOURCE}", "exec"), module.__dict__)
    return module.RetrievalService


class ArchivedRouting:
    """Pin old query and prompt construction, keeping shared tracing and validation."""

    async def _generate_answer(self, *args, **kwargs):
        return await archived_retrieval()._generate_answer(self, *args, **kwargs)

    async def condense_query_with_history(self, query, chat_history=None):
        return await archived_retrieval().condense_query_with_history(self, query, chat_history)
