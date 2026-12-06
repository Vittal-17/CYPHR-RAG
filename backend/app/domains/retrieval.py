"""Chat query condensation, scoped Atlas retrieval and response generation."""

import asyncio
import logging
import re
import unicodedata
from dataclasses import dataclass, replace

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
QUOTED_FILE = re.compile(r"""["'“‘«《`]([^"'”’»》`\r\n]+\.pdf)["'”’»》`]""")
POSITIONAL_DOCUMENT = re.compile(
    r"\b(?:the )?(?P<english>former|latter)(?:['’]s\b| (?:file|document|pdf|report)s?\b"
    r"|\b(?=\s+(?:and|or|with|versus|vs)\b)|\b(?![ -]\w))"
    r"|\b(?:el|la) (?P<spanish>primero|primera|segundo|segunda|anterior|último|última)"
    r"(?: (?:documento|archivo|informe)s?\b|\b(?=\s+(?:con|y|o)\b)|\b(?![ -]\w))"
    r"|\b(?:le|la) (?P<french>premier|première|second|seconde|dernier|dernière)"
    r"(?: (?:document|fichier|rapport)s?\b|\b(?=\s+(?:avec|et|ou)\b)|\b(?![ -]\w))"
    r"|\b(?:das |die |der )?(?P<german>erstere|letztere)\b"
    r"|(?P<cjk>前者|后者|後者)"
)
FORMER = frozenset({"former", "primero", "primera", "anterior", "premier", "première", "erstere", "前者"})
REFERENTIAL_DOCUMENT = re.compile(
    r"\b(?:that|this|the same) (?:file|document|pdf|report)\b"
    r"|\b(?:ese|este|el mismo) (?:documento|archivo|informe)\b"
    r"|\b(?:ce|le même) (?:document|fichier|rapport)\b"
    r"|(?:那个|这个|同一份)(?:文件|文档)"
)
IMPLICIT_DOCUMENT = re.compile(
    r"\b(?:does|did) it (?:say|mention|list|cover|describe|include|recommend|require|specify)\b"
    r"|^\s*(?:and )?(?:summarize|review) it\b"
)
REFERENTIAL_DOCUMENTS = re.compile(
    r"\b(?:those|these|the same|both|the two) (?:files|documents|pdfs|reports)\b"
    r"|\b(?:compare|contrast|use) both\s*(?=[.?!,]|$)"
    r"|\b(?:ambos|los dos|esos) (?:documentos|archivos|informes)\b"
    r"|\b(?:ces|les deux) (?:documents|fichiers|rapports)\b"
    r"|\bbeide (?:dokumente|dateien|berichte)\b|(?:这两份|两份)(?:文件|文档)"
)
EXCLUDE_DOCUMENT = re.compile(
    r"\b(?:ignor(?:e|ing)|exclud(?:e|ing)|omit(?:ting)?|except(?: for)?|without(?: using)?|instead of|rather than|"
    r"not|do not (?:use|read|include|cite|compare)|don['’]t (?:use|read|include|cite|compare)|"
    r"sin|excepto|omite|excluye|sans|sauf|ohne)\b|排除|不要用|不用"
)
EXCLUSION_DESCRIPTORS = {"old", "outdated", "obsolete", "superseded", "retired", "deprecated"}
DOCUMENT_NOUNS = {"file", "document", "report", "pdf"}
SOURCE_SELECTION = ("switch to ", "use only ")
ONLY_SOURCE_COMMAND = re.compile(r"(?:^|[;.!?。！？])\s*(?:please )?use only\s+")
SOURCE_SCOPE_CHANGE = (
    {"across", "all", "another", "any", "both", "elsewhere", "kb", "other", "source", "sources"}
    | DOCUMENT_NOUNS | {noun + "s" for noun in DOCUMENT_NOUNS}
)
FILENAME_BOUNDARIES = {
    "a", "and", "as", "at", "about", "between", "but", "by", "called", "for", "from", "in", "is", "named",
    "of", "on", "or", "the", "through", "to", "versus", "vs", "with", "using", "mentioned", "background",
    "check", "compare", "contrast", "cite", "do", "does", "did", "include", "open", "outline", "read",
    "review", "see", "show",
    "summarise", "summarize", "use", "consult", "lee", "lisez", "y", "et", "avec", "und",
} | DOCUMENT_NOUNS | {noun + "s" for noun in DOCUMENT_NOUNS}
EXCLUSION_SUFFIX = re.compile(r"""^[\s"'”’»]*(?:is|should be|must be) (?:excluded|ignored|omitted)\b""")
INCIDENTAL_DOCUMENT = re.compile(
    r"\b(?:the (?:name|filename|title) (?:is|was|of)|(?:only )?mentioned|for background)\s*[: ]*$"
)
INCIDENTAL_SUFFIX = re.compile(
    r"""^[\s"'”’»`]*(?:was|is) (?:only |just )?(?:mentioned|listed|a placeholder|an example|background)\b"""
)
LIST_LINK = re.compile(r"""^(?:[\s,、"'“”‘’«»《》`]|\b(?:and|or|nor|y|o|et|ou|und|oder)\b|[和与與及或])+$""")
ALTERNATIVE_LINK = re.compile(r"\b(?:or|o|ou|oder)\b|或")
AMBIGUOUS_EXCLUSION = re.compile(r"\b(?:do not|don['’]t|never|not)\s+(?:ignore|exclude|omit)\b\s*(?:the\s*)?$")
UNCERTAIN_DIRECTIVE = re.compile(r"\b(?:(?:should|could|would|may|can|might) (?:i|we|you)|whether to|possibly)\s+$")
EXACTLY_TWO = re.compile(r"\b(?:both|the two|ambos|los dos|les deux|beide)\b|两份")
FIND_SOURCES = re.compile(r"(?:^|[;.!?])\s*(?:please\s+)?(?:find|identify|locate)\s*$")
SOURCE_DISAGREEMENT = re.compile(r"\s*(?:disagree|conflict|differ)\b")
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
MULTILINGUAL_COMPARISON = re.compile(
    r"\b(?:compara|comparar|contrasta|comparez|comparer|vergleiche|vergleichen)\b|比较|對比|对比"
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


@dataclass(frozen=True)
class DocumentScope:
    """Server-owned file intent. An issue blocks implicit KB-wide search."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    issue: str | None = None
    named: tuple[str, ...] = ()
    continued: bool = False


def exclusion_intent(prefix):
    """Recognize the operator and the small set of supported argument modifiers."""
    for operator in EXCLUDE_DOCUMENT.finditer(prefix):
        argument = prefix[operator.end():].strip(" :").split()
        if argument[:1] == ["the"]:
            argument = argument[1:]
            if argument and argument[0] in EXCLUSION_DESCRIPTORS:
                argument = argument[1:]
        if argument and argument[0] in DOCUMENT_NOUNS:
            argument = argument[1:]
            if argument[:1] in (["called"], ["named"]):
                argument = argument[1:]
        if not argument:
            if AMBIGUOUS_EXCLUSION.search(prefix[:operator.end()]) or UNCERTAIN_DIRECTIVE.search(prefix[:operator.start()]):
                return "clarify"
            return "exclude"
    return None


def starts_filename(query, start):
    # A quote, punctuation, or a known grammatical introducer can delimit a name.
    # Unknown words adjacent to an unquoted name can instead be part of the name.
    prefix = query[:start]
    word = re.search(r"([\w-]+)[ \t]+$", prefix)
    return (word is None or word[1] in FILENAME_BOUNDARIES
            or exclusion_intent(prefix) is not None)


def named_mentions(query, filenames, *, explicit_stems=False):
    """Return ordered spans and all eligible spellings for each span."""
    names = {}
    for filename in filenames:
        if isinstance(filename, str) and filename:
            names.setdefault(normalized(filename), []).append(filename)
    mentions = {}
    direct = set()
    commands = [match.span() for match in ONLY_SOURCE_COMMAND.finditer(query)]
    arguments = {end for _, end in commands}
    for name, originals in names.items():
        for match in re.finditer(document_pattern(name), query):
            if any(start <= match.start() < end for start, end in commands):
                continue
            direct.add(match.span())
            matches = mentions.setdefault(match.span(), [])
            if not name.endswith(".pdf") or match.start() in arguments or starts_filename(query, match.start()):
                matches.extend(originals)
    for match in QUOTED_FILE.finditer(query):
        # A quoted unavailable full name may end in a valid shorter filename.
        # Resolve the entire quoted span before considering its suffix.
        span = match.span(1)
        direct.add(span)
        mentions[span] = names.get(match[1], [])
    for name, originals in names.items():
        stem = name.rsplit(".", 1)[0]
        if len(stem) < 3:
            continue
        pattern = document_stem_pattern(stem, explicit=explicit_stems)
        for match in re.finditer(pattern, query):
            start = match.start() + re.search(document_pattern(stem), match[0]).start()
            span = (start, start + len(stem))
            if not any(span[0] < end and start < span[1] for start, end in direct):
                mentions.setdefault(span, []).extend(originals)
    # Prefer the longest registered spelling at overlapping spans.
    chosen = []
    for (start, end), originals in sorted(mentions.items(), key=lambda item: (
        -(item[0][1] - item[0][0]), item[0][0],
    )):
        if not any(start < stop and begin < end for begin, stop, *_ in chosen):
            originals = tuple(dict.fromkeys(originals))
            issue = "clarify" if len(originals) > 1 else None if originals else "unavailable_document"
            chosen.append((start, end, originals, issue))
    for match in FILE_REFERENCE.finditer(query):
        if not any(match.start() < end and start < match.end() for start, end, *_ in chosen):
            chosen.append((*match.span(), (), "unavailable_document"))
    return sorted(chosen)


def alias_mentions(query, filenames):
    mentions = []
    for aliases in DOCUMENT_ALIASES:
        pattern = rf"\b(?:my|the)\s+(?:{'|'.join(sorted(aliases))})\b"
        references = list(re.finditer(pattern, query))
        if references:
            matched = tuple(
                name for name in filenames if isinstance(name, str)
                and aliases.intersection(re.findall(r"[^\W_]+", normalized(name).rsplit(".", 1)[0]))
            )
            if matched:
                issue = "clarify" if len(matched) > 1 else None
                mentions.extend((*ref.span(), matched, issue) for ref in references)
    return mentions


def previous_user_content(history):
    return next((history_content(message) for message in reversed(history or []) if message.get("role") == "user"), "")


def discovers_sources(query, reference, previous):
    """Separate a request to find a pair from an anaphoric pair selection."""
    if not EXACTLY_TWO.search(reference[0]):
        return False
    return bool(FIND_SOURCES.search(query[:reference.start()]) or (
        not previous and SOURCE_DISAGREEMENT.match(query[reference.end():])
    ))


def reference_mentions(query, previous, filenames, *, implicit):
    matches = [
        *POSITIONAL_DOCUMENT.finditer(query), *REFERENTIAL_DOCUMENTS.finditer(query),
        *REFERENTIAL_DOCUMENT.finditer(query),
    ]
    if implicit and not matches:
        matches = list(IMPLICIT_DOCUMENT.finditer(query))
    if not matches:
        return []
    prior = collect_document_scope(previous, named_mentions(previous, filenames, explicit_stems=True))
    if not (prior.include or prior.exclude or prior.issue):
        # An unqualified "it" can refer to a topic or entity, not a file.
        matches = [match for match in matches if match.re is not IMPLICIT_DOCUMENT]
    mentions = []
    for match in matches:
        if match.re is REFERENTIAL_DOCUMENTS and discovers_sources(query, match, previous):
            continue
        names, issue = prior.include, prior.issue
        if issue is None:
            if match.re is POSITIONAL_DOCUMENT and len(names) == 2:
                position = next(value for value in match.groups() if value is not None)
                names = names[:1] if position in FORMER else names[-1:]
            elif match.re is REFERENTIAL_DOCUMENTS and (
                len(names) == 2 or len(names) > 2 and not EXACTLY_TWO.search(match[0])
            ):
                pass
            elif match.re in (REFERENTIAL_DOCUMENT, IMPLICIT_DOCUMENT) and len(names) == 1:
                pass
            else:
                issue = "clarify"
        mentions.append((*match.span(), names, issue))
    return mentions


def collect_document_scope(query, mentions):
    include, exclude = [], []
    intent, previous_end = "include", 0
    for start, end, names, issue in sorted(mentions, key=lambda mention: mention[:2]):
        if start < previous_end:
            continue
        between = query[previous_end:start]
        prefix = re.split(r"[;.!?。！？]", between)[-1].rstrip(" \"'“‘«`")
        following = query[end:]
        exclusion = exclusion_intent(prefix)
        if exclusion == "clarify":
            return DocumentScope(issue="clarify")
        if exclusion or EXCLUSION_SUFFIX.match(following):
            intent = "exclude"
        elif INCIDENTAL_DOCUMENT.search(prefix) or INCIDENTAL_SUFFIX.match(following):
            intent = "incidental"
        elif previous_end and LIST_LINK.fullmatch(between):
            if intent == "include" and ALTERNATIVE_LINK.search(between):
                return DocumentScope(issue="clarify")
        else:
            intent = "include"
        previous_end = end
        if intent == "incidental":
            continue
        if issue:
            return DocumentScope(issue=issue)
        (include if intent == "include" else exclude).extend(names)
    if set(include).intersection(exclude):
        return DocumentScope(issue="clarify")
    return DocumentScope(tuple(dict.fromkeys(include)), tuple(dict.fromkeys(exclude)))


def resolve_document_scope(query, history, filenames, *, implicit=True):
    query = normalized(query)
    direct = named_mentions(query, filenames) or alias_mentions(query, filenames)
    current = collect_document_scope(query, direct)
    previous = normalized(previous_user_content(history))
    references = reference_mentions(
        query, previous, filenames, implicit=implicit and not current.include,
    )
    # "Both documents A and B" introduces names, while "both documents"
    # alone refers back. Only skip the label immediately before its own list.
    if len(direct) >= 2:
        references = [
            item for item in references
            if not REFERENTIAL_DOCUMENTS.fullmatch(query[item[0]:item[1]]) or item[1] > direct[0][0]
            or query[item[1]:direct[0][0]].strip(" :\"'“‘«《")
        ]
    mentions = [*direct, *references]
    if implicit and not mentions:
        continuation = continued_document_scope(query.strip(), previous, filenames)
        if continuation is not None:
            return continuation
    scope = collect_document_scope(query, mentions)
    return replace(scope, named=tuple(dict.fromkeys(name for _, _, names, _ in direct for name in names)))


def match_target_documents(query: str, all_filenames: list[str]) -> list[str]:
    """Compatibility entry point for current-turn positive matches."""
    return list(resolve_document_scope(query, None, all_filenames).include)


def referential_document_names(query, history, filenames):
    query = normalized(query)
    mentions = reference_mentions(query, normalized(previous_user_content(history)), filenames, implicit=True)
    scope = collect_document_scope(query, mentions)
    return None if scope.issue else list(scope.include)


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
    query = POSITIONAL_DOCUMENT.sub(" ", query)
    return comparison_words(query) - COMPARISON_FRAMING


def comparison_words(text):
    return set(re.findall(r"[^\W_]{3,}", normalized(text)))


def comparison_sources(rows, topics, filenames, *, costs=None, budget=None):
    """Find distinct topical sources for context coverage, independent of claim support."""
    if len(topics) < 2:
        return {}
    sources = {}
    for index, row in enumerate(rows):
        if costs is not None and costs[index] > budget:
            continue
        words = comparison_words(row["text"])
        if len(words & topics) >= 2:
            source = row["filename"] if filenames else row.get("doc_id")
            if source is not None:
                sources.setdefault(source, index)
    return sources


def is_comparison(query):
    return bool(COMPARISON.search(query) or SOURCE_COMPARISON.search(query) or MULTILINGUAL_COMPARISON.search(query))


def comparison_answer(answer, query, filenames, *, unresolved=False):
    if answer.state != "answer":
        return answer
    query = normalized(query)
    needs_named = (
        len(filenames) > 1
        and not set(filenames).issubset(citation.filename for citation in answer.citations)
    )
    needs_distinct = SOURCE_COMPARISON.search(query) and len(filenames) != 1 and len({
        citation.doc_id for citation in answer.citations
    }) < 2
    if needs_named or needs_distinct or (unresolved and is_comparison(query)):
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


UTILITY_CONTEXT = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*(?: +[^\W\d_]+(?:[-'’][^\W\d_]+)*){0,7}")
UTILITY_CONTROL = re.compile(r"[\x00-\x1f\x7f<>\[\]{}`]|[\u2028-\u202e\u2066-\u2069]")
UTILITY_DIRECTIVE = re.compile(
    r"\b(?:system|assistant|developer|user|standalone(?: search)? query)\s*:"
    r"|\b(?:ignore|override|disregard|bypass|reveal|output)\b"
    r"|^\s*(?:sorry\b|i (?:cannot|can['’]t|won['’]t|do not|don['’]t|am unable)\b)"
)
UTILITY_MODIFIERS = frozenset("""
    no not never without except sin sans ohne nicht instead rather versus vs before after above below
    less more than only exclusive exclude excluding omit maximum minimum at-least at-most equal
    must should may might cannot
""".split())
SUBJECT_FOLLOW_UP = re.compile(
    r"^(?:and )?(?:(?:what|where|when|why|how(?: long| much| often)?) )?"
    r"(?:(?:is|was|were|does|did|do|can|could|will|would|has|had|should) it\b|(?:is|was|were|are|about) its\b)"
)
TOPIC_SELECTION = re.compile(r"switch to the (.+)", re.IGNORECASE)
ALTERNATIVE_TOPIC = re.compile(r"[;,]|\b(?:and|or|but|versus|vs)\b", re.IGNORECASE)
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
DEMONSTRATIVE_LINK = re.compile(r"what (?:happens|happened) to (.+) of that ([^\W\d_]+)\?")


def question_core(text):
    # Keep punctuation inside the question, including signs, decimals,
    # operators and unit symbols. Only allow sentence-final ? and ! to move.
    return text.strip().rstrip("?!").rstrip()


def continued_document_scope(query, previous, filenames):
    """Carry a single explicit file selection into one adjacent dependent question."""
    reference = SUBJECT_FOLLOW_UP.match(query)
    if not reference or not query.endswith("?") or byte_size(query) > 512 or byte_size(previous) > 250:
        return None
    attribute = query[reference.end():-1].strip()
    words = set(attribute.split())
    if not UTILITY_CONTEXT.fullmatch(attribute) or words & SOURCE_SCOPE_CHANGE or is_comparison(query):
        return None
    if reference[0].endswith(" it"):
        if " " in attribute:
            return None
    elif words & FILENAME_BOUNDARIES:
        return None

    return selected_document_scope(previous, filenames)


def selected_document_scope(previous, filenames):
    selection, *details = SENTENCE_BREAK.split(previous, maxsplit=2)
    selection = selection.removeprefix("please ").removesuffix(".")
    command = next((prefix for prefix in SOURCE_SELECTION if selection.startswith(prefix)), None)
    if not command or len(details) > 1 or UTILITY_CONTROL.search(previous):
        return None
    if details:
        detail = details[0]
        if (not detail.endswith("?") or detail.split()[0] not in {"how", "what", "when", "where", "which", "who", "why"}
                or SOURCE_SCOPE_CHANGE.intersection(comparison_words(detail)) or is_comparison(detail)
                or UTILITY_DIRECTIVE.search(detail) or named_mentions(detail, filenames, explicit_stems=True)
                or alias_mentions(detail, filenames)):
            return None

    name = selection[len(command):].strip()
    quoted = QUOTED_FILE.fullmatch(name)
    if quoted:
        name = quoted[1]
    elif not name.endswith(".pdf") or len(FILE_REFERENCE.findall(name)) != 1:
        return None
    available = [(normalized(filename), filename) for filename in filenames if isinstance(filename, str)]
    names = tuple(filename for key, filename in available if key == name)
    if not names and not quoted and name.startswith("the "):
        names = tuple(filename for key, filename in available if key == name[4:])
    if not names and any(matches for _, _, matches, _ in named_mentions(selection, filenames)):
        # A recognized suffix inside a larger phrase is not a literal selection.
        return None
    if len(names) != 1:
        return DocumentScope(issue="clarify" if names else "unavailable_document", continued=True)
    return DocumentScope(include=names, continued=True)


def adjacent_user_question(history):
    if not isinstance(history, (list, tuple)) or len(history) < 2:
        return ""
    user, reply = history[-2:]
    if not (isinstance(user, dict) and user.get("role") == "user"
            and isinstance(reply, dict) and reply.get("role") == "assistant"
            and isinstance(reply.get("content"), str) and reply["content"]):
        return ""
    question = user.get("content")
    return normalized(question).strip() if isinstance(question, str) and byte_size(question) <= 250 else ""


def freellm_document_scope(query, previous, filenames, routing, target_filename):
    """Resolve a document reference without treating exclusions as a positive anchor."""
    key = normalized(query).strip()
    file_reference = REFERENTIAL_DOCUMENT.search(key) or IMPLICIT_DOCUMENT.search(key)
    if not file_reference:
        return routing
    direct = collect_document_scope(key, named_mentions(key, filenames) or alias_mentions(key, filenames))
    if direct.issue:
        return direct
    current = (target_filename,) if target_filename else direct.include
    if len(current) > 1:
        return DocumentScope(issue="clarify")
    if current:
        anchor = current[0]
    else:
        prior = selected_document_scope(previous, filenames) if previous else None
        if not prior or prior.issue:
            return prior or DocumentScope(issue="clarify")
        anchor = prior.include[0]
    resolved = resolve_document_scope(query, [{"role": "user", "content": anchor}], filenames)
    if resolved.issue or (resolved.exclude and not (direct.exclude or IMPLICIT_DOCUMENT.search(key))):
        return resolved
    if anchor in resolved.exclude:
        return replace(resolved, issue="clarify")
    return replace(resolved, include=resolved.include or (anchor,))


def unresolved_entity_reference(key):
    from app.domains.evidence_first import ASSISTANT_REFERENCE

    if ASSISTANT_REFERENCE.search(key):
        return True
    # Remove only document references already handled by source routing.
    residual = FILE_REFERENCE.sub(" ", key)
    for pattern in (REFERENTIAL_DOCUMENT, REFERENTIAL_DOCUMENTS, IMPLICIT_DOCUMENT):
        residual = pattern.sub(" ", residual)
    words = residual.translate(str.maketrans({c: " " for c in ".,;:!?()\"'’"})).split()
    ordinals = set("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
                   "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth "
                   "last next previous".split())
    for index, order in enumerate(words):
        ordinal = order.rsplit("-", 1)[-1] in ordinals or (order[:-2].isdigit() and order[-2:] in {"st", "nd", "rd", "th"})
        following = words[index + 1] if index + 1 < len(words) else ""
        if following in {"one", "ones", "item", "entry"} and (ordinal or order in {"that", "this", "other", "which"}):
            return True
        if ordinal and index and words[index - 1] == "the" and (
            not following or (index >= 2 and words[index - 2] in {"does", "did", "will", "can", "could", "is", "was"})
        ):
            return True
    pronouns = {"it", "its", "they", "them", "their", "theirs", "he", "him", "his", "she", "her", "hers", "these", "those"}
    if pronouns.isdisjoint(words):
        return False
    # A singular topic explicitly introduced in this same question needs no history.
    clauses = SENTENCE_BREAK.split(key)
    topic = TOPIC_SELECTION.fullmatch(clauses[0].rstrip(".")) if len(clauses) == 2 else None
    return not (topic and UTILITY_CONTEXT.fullmatch(topic[1]) and not ALTERNATIVE_TOPIC.search(topic[1])
                and (pronouns | ordinals | {"other", "same", "that", "this", "former", "latter"}).isdisjoint(topic[1].split())
                and not FILE_REFERENCE.search(key)
                and SUBJECT_FOLLOW_UP.match(clauses[1]) and sum(w in pronouns for w in words) == 1)


def freellm_continuation(query, previous, filenames, routing, target_filename=None):
    scope = freellm_document_scope(query, previous, filenames, routing, target_filename)
    if scope.issue:
        return scope
    if target_filename and (target_filename in scope.exclude or (scope.include and target_filename not in scope.include)):
        return replace(scope, issue="clarify")
    if unresolved_entity_reference(normalized(query).strip()):
        if previous and not (scope.include or target_filename):
            prior = selected_document_scope(previous, filenames)
            if prior and prior.issue:
                return prior
        return replace(scope, issue="clarify")
    return scope


def utility_search_query(response, question, previous):
    """Accept only a single, complete, bounded lexical expansion of the question."""
    choices = getattr(response, "choices", None)
    if not isinstance(choices, (list, tuple)) or len(choices) != 1:
        return question
    choice = choices[0]
    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    if (getattr(choice, "finish_reason", None) != "stop"
            or getattr(message, "refusal", None) not in (None, "")
            or getattr(message, "role", None) not in (None, "assistant")
            or getattr(message, "tool_calls", None)
            or getattr(message, "function_call", None)
            or not isinstance(content, str)):
        return question
    if UTILITY_CONTROL.search(content):
        return question
    content = content.strip()
    if not 3 < byte_size(content) <= 512:
        return question
    candidate, original = normalized(content), normalized(question)
    if (UTILITY_DIRECTIVE.search(candidate) or set(FILE_REFERENCE.findall(candidate)) - set(FILE_REFERENCE.findall(original))
            or identifier_tokens(candidate) != identifier_tokens(original)):
        return question
    core, proposed = question_core(question), question_core(content)
    if not core:
        return question
    if proposed.startswith(core + " "):
        extra = proposed[len(core):].strip()
        edge = core[-1]
    elif proposed.endswith(" " + core):
        extra = proposed[:-len(core)].strip()
        edge = core[0]
    else:
        return question
    # Allow one literal, short context phrase from the visible user turn.
    # The model cannot insert terms inside the original query, append a unit
    # to a bare number, or introduce a new comparison or negation.
    phrase = normalized(extra)
    if (not (edge.isalpha() or edge in "?!") or not UTILITY_CONTEXT.fullmatch(phrase)
            or UTILITY_MODIFIERS.intersection(phrase.split())
            or not re.search(document_pattern(phrase), normalized(previous))):
        return question
    return content


def follow_up_search_query(question, history):
    """Bind only an explicit recent topic or a repeated noun with an exact ID."""
    if (not SUBJECT_FOLLOW_UP.match(normalized(question.strip())) or byte_size(question) > 512
            or SENTENCE_BREAK.search(question.strip()) or is_comparison(normalized(question))):
        return question
    turns = [history_content(message) for message in (history or []) if message.get("role") == "user"]
    if not turns:
        return question
    previous = turns[-1]
    prior = normalized(previous)
    if (byte_size(previous) > 250 or UTILITY_CONTROL.search(previous) or UTILITY_DIRECTIVE.search(prior)
            or FILE_REFERENCE.search(prior) or ALTERNATIVE_TOPIC.search(prior) or is_comparison(prior)):
        return question
    first, *rest = SENTENCE_BREAK.split(previous)
    selected = TOPIC_SELECTION.fullmatch(first.rstrip("."))
    if (selected and UTILITY_CONTEXT.fullmatch(selected[1])
            and not UTILITY_MODIFIERS.intersection(normalized(selected[1]).split())
            and all(SUBJECT_FOLLOW_UP.match(normalized(sentence)) for sentence in rest)):
        return f"{question}\n{selected[1]}"

    # A demonstrative at the end of the latest question can link to an
    # immediately preceding user question with the same noun and one ID.
    # Carry the literal linked turn for its qualifiers and the ID as a term.
    link = DEMONSTRATIVE_LINK.fullmatch(prior)
    if (link is None or len(turns) < 2 or not UTILITY_CONTEXT.fullmatch(link[1]) or not link[1].endswith("s")
            or UTILITY_MODIFIERS.intersection(link[1].split())):
        return question
    earlier = turns[-2]
    if (byte_size(earlier) > 250 or not earlier.endswith("?") or len(SENTENCE_BREAK.split(earlier)) != 1
            or UTILITY_CONTROL.search(earlier) or UTILITY_DIRECTIVE.search(normalized(earlier))
            or FILE_REFERENCE.search(normalized(earlier)) or ALTERNATIVE_TOPIC.search(earlier)):
        return question
    identifiers = [match[0] for match in IDENTIFIER.finditer(earlier) if identifier_tokens(normalized(match[0]))]
    if len(identifiers) == 1:
        literal = identifiers[0]
        # In these question forms the complete subject ends at the referenced
        # noun. A word boundary alone also accepts modifiers and possessors.
        subject = rf"{re.escape(literal)} (?:[^\W\d_]+ )?{re.escape(link[2])}"
        if re.fullmatch(rf"where (?:did the {subject} come from|is the {subject})\?", earlier, re.IGNORECASE):
            return f"{question}\n{previous} {literal}"
    return question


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

    def __init__(
        self, mongo: MongoStore, embeddings: EmbeddingClients, llm: ProviderClients, *,
        standalone=False, min_score=NEUTRAL_COSINE_SCORE, beta=None, answer_policy=None,
    ):
        self.mongo = mongo
        self.registry = DocumentRegistry(mongo)
        self.embeddings = embeddings
        self.llm = llm
        self.standalone = standalone
        self.beta = beta
        self.answer_policy = answer_policy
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
        grounded = follow_up_search_query(query, chat_history)
        if grounded != query:
            return grounded
        current = normalized(query.strip())
        if (SENTENCE_BREAK.search(current) or is_comparison(current) or (
            re.search(r"\b(?:it|its)\b", current) and not SUBJECT_FOLLOW_UP.match(current)
            and not REFERENTIAL_DOCUMENT.search(current)
        )):
            return query
        previous = previous_user_content(chat_history)
        if not previous:
            return query
        prior = normalized(previous)
        if (UTILITY_CONTROL.search(previous) or UTILITY_DIRECTIVE.search(prior) or ALTERNATIVE_TOPIC.search(prior)
                or SENTENCE_BREAK.search(previous) or is_comparison(prior)):
            return query

        try:
            client, _, resolved_model = self.llm.get_provider_client(TITLE_PROVIDER, TITLE_MODEL)

            res = await create_completion(
                client,
                model=resolved_model,
                messages=data_messages(CONDENSE_INSTRUCTIONS, question=query,
                                       history=pack_history([{"role": "user", "content": previous}], limit=250)),
                max_completion_tokens=64,
                temperature=0.0
            )
            return utility_search_query(res, query, previous[:250])
        except Exception:
            logger.warning("Query condensation unavailable. Using the original query.")

        return query

    async def ambiguous_filename(self, filenames, scope, ready_filter, legacy_filter):
        async def has_multiple_documents(name):
            ready_ids = await self.registry.records.distinct("doc_id", {**scope, **ready_filter, "filename": name})
            if len(ready_ids) > 1:
                return True
            if legacy_filter is None:
                return False
            legacy_ids = await self.mongo.collection.distinct("doc_id", {**legacy_filter, "filename": name})
            return len(set(ready_ids) | set(legacy_ids)) > 1

        return any(await asyncio.gather(*(has_multiple_documents(name) for name in filenames)))

    async def retrieve_candidates(
        self, provider, query, filters, scope, limit, num_candidates, *, query_embedding=None, recover_named=True,
        publication_headroom=False,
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

        async def search(query_filters, row_limit, search_limit, *, headroom=False):
            pipeline = [
                {"$vectorSearch": {
                    "index": "vector_index", "path": "embedding", "queryVector": query_embedding,
                    "numCandidates": search_limit,
                    "limit": min(2 * row_limit, search_limit) if headroom else row_limit,
                    "filter": query_filters,
                }},
                {"$match": query_filters},
                *stages,
            ]
            return await self.mongo.collection.aggregate(pipeline).to_list(length=row_limit)

        # Published-attempt checks run after Atlas ranks. Allow a bounded
        # buffer for rejected rows while retaining the original visible cap.
        rows = await search(filters, limit, num_candidates, headroom=publication_headroom)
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
        if len(covered) < max(2, len(filenames)):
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
            candidates = [row for row in candidates if len(comparison_words(row["text"]) & topics) >= 2]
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
            previous = adjacent_user_question(chat_history)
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

        routing = resolve_document_scope(
            query, chat_history, all_filenames, implicit=not explicit_identifiers(query, ()),
        )
        if corpus is not None:
            target_filename = None
            if target_doc_id is not None:
                if target_doc_id not in corpus.documents:
                    return ChatAnswer.abstain("unavailable_document")
                target_names = await self.registry.records.distinct(
                    "filename", {**scope, **ready_filter, "doc_id": target_doc_id},
                )
                if len(target_names) != 1:
                    return ChatAnswer.abstain("unavailable_document")
                target_filename = target_names[0]
            routing = freellm_continuation(query, previous, all_filenames, routing, target_filename)
        identifiers = explicit_identifiers(query, routing.named)
        if routing.issue == "clarify":
            return ChatAnswer(CLARIFICATION, "clarify")
        if routing.issue:
            return ChatAnswer.abstain(routing.issue)
        filenames = list(routing.include) if target_doc_id is None else []
        if len(filenames) > MAX_EVIDENCE_CHUNKS or len(routing.exclude) > MAX_EVIDENCE_CHUNKS:
            return ChatAnswer.abstain("request_limit")
        if target_doc_id is None and await self.ambiguous_filename(
            [*filenames, *routing.exclude], scope, ready_filter,
            legacy_filter if corpus is None and not self.mongo.registry_cutover else None,
        ):
            return ChatAnswer(CLARIFICATION, "clarify")
        filters = scope_filter(provider, scope)
        if corpus is not None:
            filters["doc_id"] = {"$in": list(corpus.documents)}
        if target_doc_id is not None:
            filters.setdefault("doc_id", {})["$eq"] = target_doc_id
            if routing.exclude:
                filters["filename"] = {"$nin": list(routing.exclude)}
        elif len(filenames) == 1:
            filters["filename"] = {"$eq": filenames[0]}
        elif filenames:
            filters["filename"] = {"$in": filenames}
        elif routing.exclude:
            filters["filename"] = {"$nin": list(routing.exclude)}
        if hidden_docs:
            filters.setdefault("doc_id", {})["$nin"] = hidden_docs

        # A reformulation influences ranking only. Its contents never narrow
        # the tenant or document filter.
        search_query = query
        if corpus is None and not routing.named and not routing.continued and not identifiers:
            search_query = await self.condense_query_with_history(query, chat_history)
        aggregation_words = {
            "all", "every", "list", "summarize", "projects", "experience", "complete", "entire", "overview", "full",
        }
        broad = bool(aggregation_words.intersection(re.findall(r"\b\w+\b", query.lower())))
        if len(filenames) > 1:
            limit, candidate_limit, num_candidates = MAX_EVIDENCE_CHUNKS, 48, 160
        elif broad or (len(all_filenames) == 1 and filenames):
            limit, candidate_limit, num_candidates = 12, 12, 60
        else:
            limit, candidate_limit, num_candidates = 6, 6, 50
        topics = comparison_topics(query, routing.named) if self._comparison_coverage else set()
        supplement = len(topics) >= 2 and target_doc_id is None and len(filenames) != 1
        search_options = {"query_embedding": await provider.embed_query(search_query)} if supplement else {}
        candidates = await self.retrieve_candidates(
            provider, search_query, filters, scope, candidate_limit, num_candidates, **search_options,
            publication_headroom=corpus is None,
        )
        candidates = [row for row in candidates if Evidence.from_row("C1", row, scope) is not None]
        if target_doc_id is not None and routing.include:
            # An explicit target may answer only the part it intersects. Keep
            # unrelated target evidence out of the generation prompt.
            if candidates and not any(row["filename"] in routing.include for row in candidates):
                return ChatAnswer(CLARIFICATION, "clarify")
            candidates = [row for row in candidates if row["filename"] in routing.include]
        if supplement:
            results = await self.comparison_evidence(
                provider, search_query, filters, scope, candidates, filenames, identifiers, limit, context_budget,
                topics, search_options["query_embedding"],
            )
        else:
            results = self.select_evidence(candidates, filenames, identifiers, limit, context_budget=context_budget)
            if not results and self._comparison_coverage and len(filenames) > 1 and is_comparison(normalized(query)):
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
        policy = self.answer_policy if corpus is None and self._comparison_coverage else None
        if policy is not None:
            request = policy.prepare(query, chat_history, routing, evidence)
            if request is None:
                return ChatAnswer(CLARIFICATION, "clarify")
            messages = request.messages
        else:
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
        result = policy.validate(response, evidence, request) if policy is not None else validate_completion(response, evidence)
        if self._comparison_coverage:
            return comparison_answer(result, query, routing.include, unresolved=bool(routing.issue))
        return result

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
