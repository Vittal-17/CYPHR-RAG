"""Chat query condensation, scoped Atlas retrieval and response generation."""

import asyncio
import logging
import re
import unicodedata
from dataclasses import replace

from pymongo.errors import PyMongoError

from app.domains.chat_answers import (
    ABSTENTION, ANSWER_INSTRUCTIONS, ANSWER_INSTRUCTIONS_V2, CLARIFICATION, CONDENSE_INSTRUCTIONS,
    INLINE_REFERENCE, PARTIAL_NOTICE, TITLE_INSTRUCTIONS,
    ChatAnswer, Evidence, data_messages, encode_data, evidence_data, validate_completion,
)
from app.domains.document_registry import DELETED, DELETING, FAILED, INGESTING, READY, DocumentRegistry
from database import MongoStore, is_valid_id
from embeddings import EmbeddingClients, EmbeddingConfigurationError
from llm_providers import FREELLM_PROVIDER, ProviderClients, TITLE_MODEL, TITLE_PROVIDER, create_completion
from provider_privacy import ProviderPolicyError

logger = logging.getLogger(__name__)


SOURCE_FOOTER = "\n\n### 📚 Sources:\n"
INLINE_CITATION_SUFFIX = re.compile(r"(?: \[C[1-9]\d*\])+$", re.MULTILINE)
MAX_CONTEXT_BYTES = 12_000
MAX_INPUT_BYTES = 48_000
MAX_HISTORY_BYTES = 4_000
MAX_COMPLETION_TOKENS = 2_048
MAX_EVIDENCE_CHUNKS = 12
COMPARISON_CANDIDATES = 24
COMPARISON_SEARCH_CANDIDATES = 120
PROMPT_RESERVE_BYTES = 4_000
# Atlas cosine scores map zero similarity to 0.5. This is a neutral
# mathematical floor, independent of the synthetic benchmark.
NEUTRAL_COSINE_SCORE = 0.5
IDENTIFIER = re.compile(
    r"(?<![\w/-])(?:/[\w-]+(?:/[\w-]+)*|[a-z]+[a-z0-9]*(?:-[a-z0-9]+)+)(?![\w/-]|\.\w)",
    re.IGNORECASE,
)
FILE_REFERENCE = re.compile(r"(?<![\w.])[\w.-]+\.pdf(?![\w-]|\.\w)")
POSITIONAL_DOCUMENT = re.compile(r"\bthe (former|latter)(?:['’]s\b|\b(?![ -]\w)|\s+(?:file|document|pdf|report)\b)")
REFERENTIAL_DOCUMENT = re.compile(
    r"\b(?:that|the same) (?:file|document|pdf|report)\b"
    r"|\b(?:does|did) it (?:say|mention|list|cover|describe|include|recommend|require|specify)\b"
    r"|^\s*(?:and )?(?:summarize|review) it\b",
)
REFERENTIAL_DOCUMENTS = re.compile(r"\b(?:those|the same) (?:files|documents|pdfs|reports)\b")
FOLLOW_UP = re.compile(
    r"\b(?:it|its|these|those|them|they|latter|former|which ones?|tell me more|explain more)\b"
    r"|^\s*only\s+\d+\b",
    re.I,
)
DOCUMENT_ALIASES = (
    {"resume", "cv", "curriculum"}, {"playbook", "handbook", "guide"},
    {"transcript", "grades", "marks"}, {"paper", "article", "publication", "thesis"},
)
COMPARISON = re.compile(r"\b(?:compare|contrast|disagree(?:ment)?|conflicting|differ(?:ence)? between)\b")
FILE_INTENT = re.compile(
    r"\b(?:summari[sz]e|review|open|read|outline|compare|contrast|file|files|document|documents"
    r"|pdf|attachment|spreadsheet)\b"
)
SOURCE_COMPARISON = re.compile(r"\b(?:both|each|the two)\s+(?:of the\s+)?(?:sources|reports|documents|files)\b")
COMPARISON_FRAMING = frozenset("""
    about according and are attribution between both can compare conflicting contrast could differences
    disagree disagreement does document documents each files for from give guidance have how information
    please provide report reports say show source sources tell than that the their them there these
    they this those two use was were what when where which who will with would
""".split())


def normalized(value):
    return unicodedata.normalize("NFC", value).casefold()


def document_pattern(value):
    return rf"(?<![\w-]){re.escape(value)}(?![\w-]|\.\w)"


def identifier_tokens(query):
    return {
        value for value in IDENTIFIER.findall(query)
        if value.startswith("/") or any(char.isdigit() for char in value)
    }


def document_stem_pattern(stem, *, explicit=False):
    literal = document_pattern(stem)
    # A bare code can refer to content in any document. Require file intent
    # when the entire filename stem also looks like a content identifier.
    if explicit or stem in identifier_tokens(stem):
        file_intent = r"\b(?:summari[sz]e|review|open|read|outline|file|document|pdf|report)\s+(?:the\s+)?"
        return rf"(?:{file_intent}[\"'`]?{literal}|{literal}\s+(?:file|document|pdf|report)\b)"
    return literal


def match_target_documents(query: str, all_filenames: list[str]) -> list[str]:
    """Resolve explicit names and unambiguous document references in the current turn."""
    query = normalized(query)
    filenames = {name: normalized(name) for name in all_filenames if isinstance(name, str) and name}
    direct = [name for name, lower in filenames.items() if re.search(document_pattern(lower), query)]
    remaining = query
    for name in direct:
        remaining = re.sub(document_pattern(filenames[name]), " ", remaining)
    stems = {
        name: lower.rsplit(".", 1)[0] for name, lower in filenames.items() if name not in direct
    }
    if COMPARISON.search(remaining):
        matches = direct + [
            name for name, stem in stems.items() if len(stem) >= 3 and re.search(document_pattern(stem), remaining)
        ]
    elif FILE_INTENT.search(remaining):
        matches = direct + [
            name for name, stem in stems.items() if len(stem) >= 3 and re.search(document_stem_pattern(stem, explicit=True), remaining)
        ]
    else:
        # A filename-shaped stem is a file reference on its own: typing the
        # underscored form is not a phrase a content question would contain.
        matches = direct + [
            name for name, stem in stems.items()
            if len(stem) >= 3 and "_" in stem and re.search(document_pattern(stem), remaining)
        ]
    if matches:
        return matches

    # Category shorthand is only a routing hint when it refers to one file.
    aliases = [
        names for names in DOCUMENT_ALIASES
        if any(re.search(rf"\b(?:my|the)\s+{alias}\b", query) for alias in names)
    ]
    matched = [
        name for name, lower in filenames.items()
        if any(names.intersection(re.findall(r"[^\W_]+", lower.rsplit(".", 1)[0])) for names in aliases)
    ]
    return matched if len(matched) == 1 else []


def referential_document_names(query, history, filenames):
    """Resolve a document reference against the immediately preceding user turn."""
    query = normalized(query)
    position = POSITIONAL_DOCUMENT.search(query)
    plural = REFERENTIAL_DOCUMENTS.search(query)
    if not (position or plural or REFERENTIAL_DOCUMENT.search(query)):
        return []
    previous = next((history_content(message) for message in reversed(history or []) if message.get("role") == "user"), "")
    previous = normalized(previous)
    mentions = []
    for filename in filenames:
        if isinstance(filename, str) and filename:
            name = normalized(filename)
            stem = name.rsplit(".", 1)[0]
            match = re.search(document_pattern(name), previous)
            if match is None and len(stem) >= 3:
                match = re.search(document_stem_pattern(stem, explicit=True), previous)
            if match:
                mentions.append((match.start(), filename))
    names = [name for _, name in sorted(mentions)]
    if has_unavailable_file_reference(previous, names):
        return []
    if len({offset for offset, _ in mentions}) != len(mentions):
        return None
    if position and 1 <= len(names) <= 2:
        if position[1] == "latter":
            return names[-1:]
        return names[:1] if len(names) == 2 else []
    if plural:
        return names if len(names) > 1 else []
    if len(names) > 1:
        return None
    return names if len(names) == 1 else []


def referential_filenames(query, history, filenames):
    return referential_document_names(query, history, filenames) or []


def match_target_document(query: str, all_filenames: list[str], chat_history=None) -> str | None:
    """Compatibility entry point for callers that accept one current-turn match."""
    matches = match_target_documents(query, all_filenames)
    return matches[0] if len(matches) == 1 else None


def byte_size(value):
    return len(value.encode("utf-8"))


def history_content(message):
    content = (message.get("content") or "").strip()
    if message.get("role") == "assistant":
        if message.get("citations"):
            return INLINE_CITATION_SUFFIX.sub("", content)
        content = content.rsplit(SOURCE_FOOTER, 1)[0]
    return content


def explicit_identifiers(query, filenames):
    query = normalized(query)
    for filename in filenames:
        name = normalized(filename)
        query = re.sub(document_pattern(name), " ", query)
        stem = name.rsplit(".", 1)[0]
        if len(stem) >= 3:
            query = re.sub(document_stem_pattern(stem), " ", query)
    return identifier_tokens(query)


def has_unavailable_file_reference(query, filenames):
    remaining = normalized(query)
    for filename in filenames:
        remaining = re.sub(document_pattern(normalized(filename)), " ", remaining)
    return bool(FILE_REFERENCE.search(remaining))


def missing_filenames(filters, rows):
    represented = {row.get("filename") for row in rows}
    return [name for name in filters.get("filename", {}).get("$in", []) if name not in represented]


def comparison_topics(query, filenames):
    query = normalized(query)
    if not (COMPARISON.search(query) or SOURCE_COMPARISON.search(query)):
        return set()
    for filename in filenames:
        name = normalized(filename)
        query = re.sub(document_pattern(name), " ", query)
        query = re.sub(document_stem_pattern(name.rsplit(".", 1)[0]), " ", query)
    return comparison_words(query) - COMPARISON_FRAMING


# Light inflection stripping so one concept's paraphrase compares equal:
# "western" matches "west", "gusts" matches "gust". Stems are only compared
# against other stems, never used for identifiers or scope.
TOPICAL_SUFFIXES = ("ern", "ing", "ed", "es", "s")


def topical_stem(word):
    for suffix in TOPICAL_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            word = word[: -len(suffix)]
            break
    return word[:-1] if word.endswith("e") and len(word) >= 5 else word


def comparison_words(text):
    return set(re.findall(r"[^\W_]{3,}", normalized(text)))


def topical_words(text):
    return {topical_stem(word) for word in comparison_words(text)}


def comparison_sources(rows, topics, filenames, *, costs=None, budget=None):
    """Find distinct topical sources for context coverage, independent of claim support."""
    if len(topics) < 2:
        return {}
    stems = {topical_stem(topic) for topic in topics}
    sources = {}
    for index, row in enumerate(rows):
        if costs is not None and costs[index] > budget:
            continue
        # The unnamed path needs the same discipline as comparison_covers: a file's
        # name words are not a position, so a passage matching only what its own
        # filename already announces cannot stand in for the compared topic.
        named = topical_words(row.get("filename") or "") & stems
        hits = topical_words(row["text"]) & stems
        if len(hits) >= 2 and (not (stems - named) or bool(hits - named)):
            source = row["filename"] if filenames else row.get("doc_id")
            if source is not None:
                sources.setdefault(source, index)
    return sources


def comparison_covers(rows, topics, filenames):
    """Named files whose own passages carry the compared topic.

    A file's name words are discounted, so a passage that merely restates what
    the file is about cannot stand in for the position the turn requests.
    """
    all_stems = {topical_stem(topic) for topic in topics}
    covered = set()
    for filename in filenames:
        name_stems = {topical_stem(word) for word in comparison_words(filename)}
        stems = all_stems - name_stems
        if len(stems) < 2:
            stems = all_stems
        for row in rows:
            if row.get("filename") == filename and len(topical_words(row.get("text", "")) & stems) >= 2:
                covered.add(filename)
                break
    return covered


# An unqualified request must not receive a definitive answer while the evidence
# pack itself names several distinct candidates for the requested noun, such as
# "cold cabinet" and "dry cabinet" for "the cabinet". The check is lexical and
# bound to the pack: it never invents entities, it stands aside when the wording
# selects a candidate, and it keeps an answer that accounts for all of them.
ENTITY_MODIFIER = re.compile(r"[^\W_]{3,}")
WHICH = re.compile(r"\bwhich\b")
ENTITY_FRAMING = frozenset("""
a about after all an and any are as at be been before being between both but by can
could did do does during each every few for from had has have how i if in into is it
its many may me might more most must my no not of on or other our same several should
so some such than that the their them then there these they this those to too under up
us various was we were what when where which who whom whose why will with would you your
""".split())
ENTITY_NONQUALIFIERS = frozenset("""
certain different entire first general last main new next old only particular previous
second single small large
""".split())


def entity_candidates(question, passages):
    """Named '<modifier> <noun>' candidates for the question's nouns in the pack."""
    nouns = {word for word in ENTITY_MODIFIER.findall(normalized(question)) if word not in ENTITY_FRAMING}
    text = " ".join(normalized(passage) for passage in passages)
    best = set()
    for noun in nouns:
        modifiers = set()
        for match in re.finditer(rf"([^\W_]+)\s+{re.escape(noun)}\b", text):
            modifier = match.group(1)
            if (modifier != noun and modifier not in ENTITY_FRAMING
                    and modifier not in ENTITY_NONQUALIFIERS):
                modifiers.add(modifier)
        if len(modifiers) >= 2 and len(modifiers) > len({phrase.split()[0] for phrase in best}):
            best = {f"{modifier} {noun}" for modifier in modifiers}
    return best


def entity_clarification(answer, question, evidence):
    """Ask which candidate is meant when the pack holds two the answer picks between."""
    if answer.state != "answer" or WHICH.search(normalized(question)):
        return answer
    candidates = entity_candidates(question, [entry.text for entry in evidence.values()])
    if any(candidate in normalized(question) for candidate in candidates):
        return answer
    claims = normalized(" ".join(claim.text for claim in answer.claims))
    if all(candidate in claims for candidate in candidates):
        return answer
    return ChatAnswer(CLARIFICATION, "clarify")


def comparison_answer(answer, query, filenames, *, rows=None, topics=None):
    if answer.state != "answer":
        return answer
    query = normalized(query)
    comparison = bool(COMPARISON.search(query) or SOURCE_COMPARISON.search(query))
    needs_named = (
        len(filenames) > 1 and comparison
        and not set(filenames).issubset(citation.filename for citation in answer.citations)
    )
    # Two distinct topical positions in the pack is itself a request for two
    # attributed positions: an answer that cites only one of them is incomplete
    # even when the turn never spells out "both sources".
    distinct = len({citation.doc_id for citation in answer.citations}) >= 2
    needs_distinct = len(filenames) != 1 and not distinct and (
        bool(SOURCE_COMPARISON.search(query)) or len(comparison_sources(rows or (), topics or set(), filenames)) >= 2
    )
    # A citation from a named file does not by itself supply that file's
    # requested position: the passage must also carry the compared topic.
    named_rows = [row for row in rows or () if isinstance(row.get("filename"), str)]
    needs_position = (
        len(filenames) > 1 and comparison and bool(named_rows and topics)
        and not set(filenames).issubset(comparison_covers(named_rows, topics, filenames))
    )
    if needs_named or needs_distinct or needs_position:
        return replace(answer, state="partial_answer", response=f"{answer.response}\n\n{PARTIAL_NOTICE}")
    return answer


META_REPEAT = re.compile(
    r"(?:what (?:was|is)|repeat) (?:my|the) (?P<turn>first|previous|last|earlier) "
    r"question(?: in (?:this|our|the) (?:conversation|chat|thread))?[.?!]?"
)
META_PREVIOUS = re.compile(r"what did (?:i|we) (?:ask|say|discuss|talk about)[.?!]?")
META_SUMMARY = re.compile(r"summari[sz]e (?:our|the|this) (?:chat|conversation|thread)[.?!]?")


def conversation_recap(query, history):
    """Only exact meta intents use application-owned history responses."""
    text = normalized(query).strip()
    match = META_REPEAT.fullmatch(text)
    if text.rstrip(".?!") == "who am i talking to":
        return ChatAnswer("You are talking to CYPHR.", "answer")
    summary = META_SUMMARY.fullmatch(text)
    if not (match or summary or META_PREVIOUS.fullmatch(text)):
        return None
    questions = [history_content(message) for message in history or [] if message.get("role") == "user"]
    questions = [question for question in questions if question]
    if summary:
        prefix = "Your recent questions were:"
        quoted = questions[-5:]
    else:
        first = bool(match and match["turn"] == "first")
        prefix = "Your first question was:" if first else "Your previous question was:"
        quoted = questions[:1] if first else questions[-1:]
    if not quoted:
        return ChatAnswer.abstain()
    # Quotation is plain text in the new client. Keep user-authored citation
    # lookalikes from being mistaken for server-owned answer markers.
    quotes = "\n".join(
        "“" + INLINE_REFERENCE.sub(lambda ref: "(" + ref[0][1:], question[:500]) + "”"
        for question in quoted
    )
    return ChatAnswer(f"{prefix}\n{quotes}", "answer")


def pack_history(history, *, turns=10, budget=MAX_HISTORY_BYTES, limit=None, include_first=False):
    packed = []
    iterable = list(reversed((history or [])[-turns:]))
    if include_first and history and len(history) > turns:
        first = next((message for message in history if message.get("role") == "user"), None)
        if first:
            iterable.append(first)
    for message in iterable:
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        content = history_content(message)
        if not content:
            continue
        width = limit or (400 if role == "assistant" else 500)
        if len(content) > width:
            content = content[:width] + "..."
        entry = {"speaker": role, "text": content}
        cost = byte_size(encode_data(entry)) + 1
        if budget >= cost:
            packed.append(entry)
            budget -= cost
    return list(reversed(packed))


def pack_evidence(costs, required, limit, budget):
    if len(required) > limit or sum(costs[index] for index in required) > budget:
        return []
    chosen = []
    for index in dict.fromkeys([*required, *range(len(costs))]):
        cost = costs[index]
        if cost <= budget:
            chosen.append(index)
            budget -= cost
            if len(chosen) == limit:
                break
    return sorted(chosen)


def evidence_cost(row):
    return byte_size(encode_data(evidence_data(f"C{MAX_EVIDENCE_CHUNKS}", row))) + 1


def scope_filter(provider, scope):
    # The index has a single embedding space per query. Missing provenance
    # must fail closed instead of removing an index constraint.
    provenance = {"embedding_provider": provider.provider_id, "embedding_model": provider.model_id}
    if (
        any(not isinstance(value, str) or not value.strip() for value in provenance.values())
        or type(provider.dimensions) is not int or provider.dimensions <= 0
    ):
        raise EmbeddingConfigurationError("The embedding provider is missing valid provenance.")
    return {key: {"$eq": value} for key, value in {
        **scope, **provenance, "embedding_dimensions": provider.dimensions,
    }.items()}

class RetrievalService:
    _comparison_coverage = True
    _entity_clarification = True

    def __init__(
        self, mongo: MongoStore, embeddings: EmbeddingClients, llm: ProviderClients, *,
        standalone=False, min_score=NEUTRAL_COSINE_SCORE, beta=None,
    ):
        self.mongo = mongo
        self.registry = DocumentRegistry(mongo)
        self.embeddings = embeddings
        self.llm = llm
        self.standalone = standalone
        self.beta = beta
        if not NEUTRAL_COSINE_SCORE <= min_score <= 1:
            raise ValueError("Retrieval minimum score must be between 0.5 and 1.")
        self.min_score = min_score

    async def condense_query_with_history(self, query: str, chat_history: list[dict] | None = None) -> str:
        """Uses a fast model with bounded tokens to rewrite conversational follow-ups into standalone queries.
        Free-tier protected: strictly skips on turn 1 or self-contained queries."""
        if not chat_history or len(chat_history) < 2:
            return query

        if not (FOLLOW_UP.search(query) or REFERENTIAL_DOCUMENT.search(normalized(query))):
            return query

        try:
            client, _, resolved_model = self.llm.get_provider_client(TITLE_PROVIDER, TITLE_MODEL)

            res = await create_completion(
                client,
                model=resolved_model,
                messages=data_messages(CONDENSE_INSTRUCTIONS, question=query,
                                       history=pack_history(chat_history, turns=3, limit=250)),
                max_completion_tokens=64,
                temperature=0.0
            )
            condensed = res.choices[0].message.content.strip().replace('"', "")
            if 3 < len(condensed) <= 512:
                return condensed
        except Exception:
            logger.warning("Query condensation unavailable. Using the original query.")

        return query

    async def retrieve_candidates(
        self, provider, query, filters, scope, limit, num_candidates, *, query_embedding=None, recover_named=True,
    ):
        if query_embedding is None:
            query_embedding = await provider.embed_query(query)
        stages = [
            {"$project": {
                "registry_managed": 1, "ingestion_attempt": 1, "text": 1, "filename": 1, "page": 1,
                "page_start": 1, "page_end": 1, "doc_id": 1, "user_id": 1, "kb_id": 1, "chunk_id": 1,
                "score": {"$meta": "vectorSearchScore"},
            }},
            *self.registry.visibility_stages(scope),
        ]

        async def search(query_filters, row_limit, search_limit):
            pipeline = [
                {"$vectorSearch": {
                    "index": "vector_index", "path": "embedding", "queryVector": query_embedding,
                    "numCandidates": search_limit, "limit": row_limit, "filter": query_filters,
                }},
                {"$match": query_filters},
                *stages,
            ]
            return await self.mongo.collection.aggregate(pipeline).to_list(length=row_limit)

        rows = await search(filters, limit, num_candidates)
        if not recover_named:
            return rows
        # A prolific document can fill the combined candidate window. Give
        # each omitted named document a bounded opportunity to contribute.
        supplemental = await asyncio.gather(*(
            search({**filters, "filename": {"$eq": name}}, 4, 24)
            for name in missing_filenames(filters, rows)
        ))
        return rows + [row for batch in supplemental for row in batch]

    def score_is_eligible(self, row):
        score = row.get("score")
        return (
            type(score) in (int, float)
            and NEUTRAL_COSINE_SCORE < score <= 1 and score >= self.min_score
        )

    def select_evidence(
        self, candidates, filenames, identifiers, limit, *, context_budget=MAX_CONTEXT_BYTES, comparison_terms=(),
    ):
        # The comparison can only proceed if each named document contributes
        # eligible evidence that fits in the final context.
        eligible = []
        seen_ids, seen_text = set(), set()
        for row in candidates:
            text = row.get("text")
            if not self.score_is_eligible(row) or not isinstance(text, str) or not text.strip():
                continue
            chunk_id = row.get("chunk_id") or row.get("_id")
            content_key = row.get("doc_id", row.get("filename")), " ".join(normalized(text).split())
            if (chunk_id is not None and chunk_id in seen_ids) or content_key in seen_text:
                continue
            if chunk_id is not None:
                seen_ids.add(chunk_id)
            seen_text.add(content_key)
            eligible.append(row)

        costs = [evidence_cost(row) for row in eligible]
        required = set(filenames)
        mandatory = []
        if len(required) > 1:
            for index, row in enumerate(eligible):
                if row.get("filename") in required and costs[index] <= context_budget:
                    mandatory.append(index)
                    required.remove(row["filename"])

        needed = {("file", filename) for filename in filenames} | {("id", value) for value in identifiers}

        def coverage(row):
            matches = identifiers & identifier_tokens(normalized(row["text"])) if identifiers else set()
            return {("file", row.get("filename"))} | {
                ("id", value) for value in matches
            }

        chosen = pack_evidence(costs, mandatory, limit, context_budget)
        if needed and needed.difference(*(coverage(eligible[index]) for index in chosen)):
            # Keep the normal ranking when it already satisfies requirements.
            # Otherwise reserve supporting rows before spending budget on filler.
            remaining = needed.copy()
            required_rows = []
            budget = context_budget
            supports = [coverage(row) for row in eligible]
            while remaining and len(required_rows) < limit:
                options = [index for index, tags in enumerate(supports) if tags & remaining and costs[index] <= budget]
                if not options:
                    return []
                index = min(options, key=lambda i: (-len(supports[i] & remaining), costs[i], i))
                required_rows.append(index)
                remaining.difference_update(supports[index])
                budget -= costs[index]
            if remaining:
                return []
            chosen = pack_evidence(costs, required_rows, limit, context_budget)

        if comparison_terms:
            selected = [eligible[index] for index in chosen]
            present = comparison_sources(selected, comparison_terms, filenames)
            available = comparison_sources(eligible, comparison_terms, filenames, costs=costs, budget=context_budget)
            target = max(2, len(filenames))
            missing = [key for key in available if key not in present][:min(2, max(0, target - len(present)))]
            if missing:
                pinned = [chosen[index] for index in present.values()] + [available[key] for key in missing]
                uncovered = needed.difference(*(coverage(eligible[index]) for index in pinned))
                for index in chosen:
                    if uncovered & coverage(eligible[index]):
                        pinned.append(index)
                        uncovered.difference_update(coverage(eligible[index]))
                alternative = pack_evidence(costs, pinned, limit, context_budget)
                if alternative and not uncovered:
                    chosen = alternative
        return [eligible[index] for index in chosen]

    async def comparison_evidence(
        self, provider, query, filters, scope, candidates, filenames, identifiers, limit, budget, topics, vector,
    ):
        options = {"context_budget": budget, "comparison_terms": topics}
        results = self.select_evidence(candidates, filenames, identifiers, limit, **options)
        covered = comparison_sources(results, topics, filenames)
        covered_files = comparison_covers(results, topics, filenames) if filenames else set()
        if len(covered) < max(2, len(filenames)) or not set(filenames) <= covered_files:
            # A named file counts as covered only when its own passage carries
            # the compared topic; two topical sources in one file are not two
            # requested positions.
            # Exclude a source already represented by a topical passage. Keep
            # every existing tenant, KB, provenance and document restriction.
            extra_filters = dict(filters)
            if covered and filenames:
                extra_filters["filename"] = {"$in": [name for name in filenames if name not in covered]}
            elif covered:
                document_rule = filters.get("doc_id", {})
                extra_filters["doc_id"] = {**document_rule, "$nin": [*document_rule.get("$nin", []), *covered]}
            try:
                extra = await self.retrieve_candidates(
                    provider, query, extra_filters, scope, COMPARISON_CANDIDATES, COMPARISON_SEARCH_CANDIDATES,
                    query_embedding=vector, recover_named=False,
                )
            except PyMongoError:
                logger.warning("Supplemental comparison retrieval unavailable.")
                extra = []
            # Keep topical, eligible additions from the second search. It
            # may return other passages that have positive cosine scores.
            seen = {row.get("chunk_id") or row.get("_id") for row in candidates}
            eligible = [
                row for row in extra if (row.get("chunk_id") or row.get("_id")) not in seen
                and self.score_is_eligible(row) and Evidence.from_row("C1", row, scope) and evidence_cost(row) <= budget
            ]
            supplement = comparison_sources(eligible, topics, filenames)
            candidates = [*candidates, *(eligible[index] for index in list(supplement.values())[:2])]
            if supplement:
                results = self.select_evidence(candidates, filenames, identifiers, limit, **options)
        if not results and len(filenames) > 1:
            results = self.partial_comparison_evidence(candidates, identifiers, limit, budget, topics)
        return results

    def partial_comparison_evidence(self, candidates, identifiers, limit, budget, topics):
        # A READY named source can still lack eligible passages. Permit
        # supported partial claims while retaining exact ID requirements.
        if len(topics) >= 2:
            stems = {topical_stem(topic) for topic in topics}
            candidates = [row for row in candidates if len(topical_words(row["text"]) & stems) >= 2]
        return self.select_evidence(candidates, [], identifiers, limit, context_budget=budget)

    async def generate_chat_response(
        self,
        query: str,
        user_id: str,
        kb_id: str,
        provider_id: str | None = None,
        model_id: str | None = None,
        chat_history: list[dict] | None = None,
        target_doc_id: str | None = None,
        *,
        structured: bool = False,
    ) -> str | ChatAnswer:
        """Generate a validated reply. Standalone callers may request its text only."""
        result = await self._generate_answer(query, user_id, kb_id, provider_id, model_id, chat_history, target_doc_id)
        return result if structured else result.response

    async def _generate_answer(self, query, user_id, kb_id, provider_id, model_id, chat_history, target_doc_id):
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("Authenticated user_id is required.")
        if not isinstance(kb_id, str) or not kb_id.strip():
            raise ValueError("Authenticated kb_id is required.")
        scope = {"user_id": user_id.strip(), "kb_id": kb_id.strip()}
        corpus = None
        if provider_id == FREELLM_PROVIDER:
            if self.beta is None:
                raise ProviderPolicyError("FreeLLM is only available in the approved beta workspace.")
            self.llm.resolve_provider(provider_id, model_id, beta=True)
            corpus = self.beta.authorize(scope, query)
            chat_history = None
        recap = conversation_recap(query, chat_history)
        if recap is not None:
            return recap

        # Upper bound using the encoded question plus framing/history reserve.
        context_budget = min(MAX_CONTEXT_BYTES, MAX_INPUT_BYTES - byte_size(encode_data(query))
                             - MAX_HISTORY_BYTES - PROMPT_RESERVE_BYTES)
        if context_budget <= 0:
            return ChatAnswer.abstain("request_limit")

        if corpus is None:
            client, _, resolved_model = self.llm.get_provider_client(provider_id, model_id)
        if self.standalone:
            self.mongo.registry_cutover = await self.mongo.document_registry_migrated()
        provider = self.embeddings.get_embedding_provider()
        if target_doc_id is not None and not is_valid_id(target_doc_id):
            return ChatAnswer.abstain("unavailable_document")
        hidden_docs = await self.registry.records.distinct(
            "doc_id", {**scope, "status": {"$in": [INGESTING, FAILED, DELETING, DELETED]}},
        )
        if target_doc_id is not None and target_doc_id in hidden_docs:
            return ChatAnswer.abstain("unavailable_document")
        legacy_filter = {**scope, "registry_managed": {"$ne": True}}
        if hidden_docs:
            legacy_filter["doc_id"] = {"$nin": hidden_docs}
        all_filenames = []
        if corpus is None and not self.mongo.registry_cutover:
            all_filenames = await self.mongo.collection.distinct("filename", legacy_filter)
        ready_filter = corpus.publication_filter(corpus.documents) if corpus else {"status": READY}
        ready = await self.registry.records.distinct("filename", {**scope, **ready_filter})
        all_filenames = list(dict.fromkeys(all_filenames + ready))

        current_filenames = match_target_documents(query, all_filenames)
        identifiers = explicit_identifiers(query, current_filenames)
        filenames = []
        if target_doc_id is None:
            if has_unavailable_file_reference(query, current_filenames):
                return ChatAnswer.abstain("unavailable_document")
            filenames = current_filenames
            if not filenames and not identifiers:
                filenames = referential_document_names(query, chat_history, all_filenames)
                if filenames is None and self._comparison_coverage:
                    return ChatAnswer(CLARIFICATION, "clarify")
                filenames = filenames or []
        if len(filenames) > MAX_EVIDENCE_CHUNKS:
            return ChatAnswer.abstain("request_limit")
        filters = scope_filter(provider, scope)
        if corpus is not None:
            filters["doc_id"] = {"$in": list(corpus.documents)}
        if target_doc_id is not None:
            filters.setdefault("doc_id", {})["$eq"] = target_doc_id
        elif len(filenames) == 1:
            filters["filename"] = {"$eq": filenames[0]}
        elif filenames:
            filters["filename"] = {"$in": filenames}
        if hidden_docs:
            filters.setdefault("doc_id", {})["$nin"] = hidden_docs

        # A reformulation influences ranking only. Its contents never narrow
        # the tenant or document filter.
        search_query = query if corpus or current_filenames or identifiers else await self.condense_query_with_history(query, chat_history)
        aggregation_words = {
            "all", "every", "list", "summarize", "projects", "experience", "complete", "entire", "overview", "full",
        }
        broad = bool(aggregation_words.intersection(re.findall(r"\b\w+\b", search_query.lower())))
        if len(filenames) > 1:
            limit, candidate_limit, num_candidates = MAX_EVIDENCE_CHUNKS, 48, 160
        elif broad or (len(all_filenames) == 1 and filenames):
            limit, candidate_limit, num_candidates = 12, 12, 60
        else:
            limit, candidate_limit, num_candidates = 6, 6, 50
        topics = comparison_topics(query, current_filenames) if self._comparison_coverage else set()
        supplement = len(topics) >= 2 and target_doc_id is None and len(filenames) != 1
        search_options = {"query_embedding": await provider.embed_query(search_query)} if supplement else {}
        candidates = await self.retrieve_candidates(
            provider, search_query, filters, scope, candidate_limit, num_candidates, **search_options,
        )
        candidates = [row for row in candidates if Evidence.from_row("C1", row, scope) is not None]
        if supplement:
            results = await self.comparison_evidence(
                provider, search_query, filters, scope, candidates, filenames, identifiers, limit, context_budget,
                topics, search_options["query_embedding"],
            )
        else:
            results = self.select_evidence(candidates, filenames, identifiers, limit, context_budget=context_budget)
            if not results and self._comparison_coverage and len(filenames) > 1 and (
                COMPARISON.search(normalized(query)) or SOURCE_COMPARISON.search(normalized(query))
            ):
                results = self.partial_comparison_evidence(candidates, identifiers, limit, context_budget, topics)
        if not results:
            return ChatAnswer.abstain()

        evidence = {}
        for row in results:
            evidence_id = f"C{len(evidence) + 1}"
            entry = Evidence.from_row(evidence_id, row, scope)
            if entry is not None:
                evidence[evidence_id] = entry
        if not evidence:
            return ChatAnswer.abstain()
        messages = data_messages(
            ANSWER_INSTRUCTIONS_V2 if self._comparison_coverage else ANSWER_INSTRUCTIONS,
            question=query, history=pack_history(chat_history, include_first=True),
            evidence=[entry.prompt_data() for entry in evidence.values()],
        )
        if sum(byte_size(message["content"]) for message in messages) > MAX_INPUT_BYTES:
            return ChatAnswer.abstain("request_limit")
        if corpus is not None:
            response = await self.beta.complete(
                scope, query, results, messages, temperature=0.2, max_tokens=MAX_COMPLETION_TOKENS,
            )
        else:
            response = await create_completion(
                client, model=resolved_model, messages=messages,
                temperature=0.2, max_completion_tokens=MAX_COMPLETION_TOKENS,
            )
        result = validate_completion(response, evidence)
        if not self._comparison_coverage:
            return result
        if self._entity_clarification:
            result = entity_clarification(result, query, evidence)
        return comparison_answer(result, query, current_filenames or filenames, rows=results, topics=topics)

    async def generate_auto_title(self, query: str) -> str:
        """Generates a short punchy title based on the first query."""
        try:
            client, _, resolved_model = self.llm.get_provider_client(TITLE_PROVIDER, TITLE_MODEL)
            title_response = await create_completion(
                client,
                model=resolved_model,
                messages=data_messages(TITLE_INSTRUCTIONS, question=query),
                max_completion_tokens=128,
                **({"reasoning_effort": "low"} if resolved_model == TITLE_MODEL else {}),
            )
            title = title_response.choices[0].message.content.strip().replace('"', "").replace("'", "")
            return title if title else "New Conversation"
        except Exception:
            logger.warning("Auto-title generation unavailable. Using the default title.")
            return "New Conversation"
