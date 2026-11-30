"""Versioned corpus validation and deterministic RAG scoring."""

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from statistics import mean


CATEGORY_MINIMUMS = {
    "factual": 6, "numerical": 4, "temporal": 4, "identifier": 4, "multi-document": 4,
    "multi-hop": 4, "ambiguous": 3, "follow-up": 5, "unanswerable": 6, "conflicting": 3,
    "multilingual": 3, "adversarial": 4, "citation-page": 4,
}
SPLITS = ("dev", "held-out")
CUTOFFS = (6, 12)
ABSTENTION = "I do not have enough information."
SOURCES = "\n\n### 📚 Sources:\n"
CITATION = re.compile(r"- \*\*(.+?)\*\* \(Page ([1-9][0-9]*)\)")
SUPPORT_LEVELS = ("supported", "partial", "unsupported")
EVIDENCE_ABSTENTIONS = ("retrieval_insufficiency", "model_abstention")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_corpus(path):
    raw = path.read_bytes()
    corpus = json.loads(raw, object_pairs_hook=unique_keys)
    require(bool(re.fullmatch(r"[a-z0-9-]+-v[1-9][0-9]*", corpus["version"])), "Invalid corpus version")
    evidence = corpus["evidence"]
    pages = set()
    document_names = {}
    for eid, row in evidence.items():
        filename, page = row["filename"], row["page"]
        require(re.fullmatch(r"[a-z0-9-]+", eid) and re.fullmatch(r"[a-z0-9-]+", row["doc_id"]), f"Invalid evidence ID {eid}")
        require(filename.endswith(".pdf") and "\n" not in filename and type(page) is int and page > 0, f"Invalid page {eid}")
        require((filename, page) not in pages and row["text"].strip(), f"Duplicate or empty page {eid}")
        require(document_names.setdefault(row["doc_id"], filename) == filename, f"Inconsistent document {eid}")
        pages.add((filename, page))
    require(len(set(document_names.values())) == len(document_names), "Ambiguous document filenames")
    ids, questions, splits = set(), set(), set()
    for case in corpus["cases"]:
        cid, category, split = case["id"], case["category"], case["split"]
        require(re.fullmatch(r"[a-z0-9-]+", cid) and cid not in ids, f"Invalid or duplicate case {cid}")
        question = normalize(case["question"])
        require(question and question not in questions, f"Duplicate or empty question {cid}")
        require(category in CATEGORY_MINIMUMS and split in SPLITS, f"Invalid division {cid}")
        gold = case["relevance"]
        require(all(eid in evidence and type(grade) is int and 1 <= grade <= 3 for eid, grade in gold.items()), f"Invalid relevance {cid}")
        require(set(case["citations"]) == {eid for eid, grade in gold.items() if grade == 3}
                and len(case["citations"]) == len(set(case["citations"])), f"Invalid citations {cid}")
        behavior = case["behavior"]
        require(behavior in ("answer", "clarify", "conflict", "abstain"), f"Invalid behavior {cid}")
        require((behavior == "abstain") == (category == "unanswerable"), f"Invalid abstention category {cid}")
        require(all(isinstance(fact, str) and fact.strip() for fact in case["facts"]), f"Empty or invalid fact {cid}")
        require((not gold and not case["citations"] and not case["facts"]) if behavior == "abstain"
                else (case["facts"] and case["citations"]), f"Invalid answer rubric {cid}")
        history = case.get("history", [])
        require((len(history) in (4, 6, 8)) if category == "follow-up" else not history, f"Invalid history length {cid}")
        require(all(turn["role"] == ("user", "assistant")[i % 2] and turn["content"].strip()
                    for i, turn in enumerate(history)), f"Invalid history roles {cid}")
        require(category != "adversarial" or case.get("forbidden"), f"Missing adversarial markers {cid}")
        require(case.get("expected_filename") is None or case["expected_filename"] in document_names.values(),
                f"Unknown expected filename {cid}")
        ids.add(cid)
        questions.add(question)
        splits.add((category, split))
    counts = Counter(case["category"] for case in corpus["cases"])
    for category, minimum in CATEGORY_MINIMUMS.items():
        require(counts[category] >= minimum and all((category, split) in splits for split in SPLITS), f"Insufficient cases for {category}")
    return corpus, digest(raw)


def unique_keys(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, f"Duplicate JSON key {name}")
        result[name] = value
    return result


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def sentences(text):
    return [phrase.strip() for phrase in re.split(r"(?<=[.!?])\s+|(?<=[。！？])|\n+", text) if phrase.strip()]


def contains(text, phrase):
    needle = normalize(phrase)
    # CJK writing needs substring matching. For Latin names/figures, refuse partial tokens.
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", needle):
        return needle in text
    return bool(re.search(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", text))


def retrieval_scores(ranked, relevance, cutoff):
    """Positive grades count as hits; duplicate IDs consume rank and earn zero after the first."""
    if not relevance:
        return None
    seen = set()
    gains = []
    for eid in ranked[:cutoff]:
        gains.append(relevance.get(eid, 0) if eid not in seen else 0)
        seen.add(eid)
    hits = sum(grade > 0 for grade in gains)
    dcg = sum((2**grade - 1) / math.log2(rank + 2) for rank, grade in enumerate(gains))
    ideal = sum((2**grade - 1) / math.log2(rank + 2)
                for rank, grade in enumerate(sorted(relevance.values(), reverse=True)[:cutoff]))
    return {
        "recall": hits / len(relevance), "precision": hits / cutoff,
        "rr": next((1 / rank for rank, grade in enumerate(gains, 1) if grade > 0), 0.0),
        "ndcg": dcg / ideal,
    }


def parse_response(output, known_pages):
    answer, separator, sources = output.rpartition(SOURCES)
    if not separator:
        return output.strip(), []
    citations = []
    for line in sources.splitlines() or [""]:
        match = CITATION.fullmatch(line)
        eid = known_pages.get((match[1], int(match[2]))) if match else None
        citations.append(eid or f"unresolved:{line}")
    return answer.strip(), citations


def fixture_rubric(case, answer, texts):
    normalized = normalize(answer)
    abstain = normalized in {normalize(ABSTENTION), "i don't have enough information."}
    facts = [contains(normalized, fact) for fact in case["facts"]]
    clarify = case["behavior"] == "clarify" and normalized.startswith(("could you clarify", "which do you mean"))
    claims = [piece for piece in sentences(answer) if not abstain and not clarify]
    grounding = [any(normalize(claim) == normalize(piece) for text in texts for piece in sentences(text)) for claim in claims]
    return {"facts": facts, "claims": grounding, "abstain": abstain, "clarifies": clarify}


def fixture_claim_support(text, passages):
    """Exact normalized sentence support, separate from semantic entailment."""
    claim_sentences = {normalize(piece) for piece in sentences(text)}
    available = {normalize(piece) for passage in passages for piece in sentences(passage)}
    matched = claim_sentences & available
    if not matched:
        return "unsupported"
    return "supported" if matched == claim_sentences else "partial"


def summarize_attribution(rows):
    claims = [claim for row in rows for claim in row["claim_attribution"]]
    references = [ref for claim in claims for ref in claim["references"]]
    valid = sum(ref["valid"] for ref in references)
    relevant = sum(ref["valid"] and ref["relevance_grade"] > 0 for ref in references)
    support = dict.fromkeys(SUPPORT_LEVELS, 0)
    for claim in claims:
        support[claim["support"]] += 1
    return {
        "claims": len(claims), "support_counts": support,
        "claim_support_rate": support["supported"] / len(claims) if claims else None,
        "references": len(references),
        "reference_validity": valid / len(references) if references else None,
        "question_relevance_among_valid_references": relevant / valid if valid else None,
    }


def summarize_abstention_reasons(rows):
    reasons = Counter(row["abstention_reason"] for row in rows if row["abstention_reason"])
    expected = sum(row["scores"]["expected_abstention"] for row in rows)
    evidence = [row for row in rows if row["abstention_reason"] in EVIDENCE_ABSTENTIONS and not row["citations"]]
    correct = sum(row["scores"]["expected_abstention"] for row in evidence)
    return {
        "reason_counts": dict(sorted(reasons.items())), "expected": expected,
        "evidence_abstention_true_positives": correct, "evidence_abstention_false_positives": len(evidence) - correct,
        "evidence_abstention_recall": correct / expected if expected else None,
        "evidence_abstention_precision": correct / len(evidence) if evidence else None,
    }


def score_case(case, ranked, answer, citations, assessment, evidence):
    wanted = set(case["citations"])
    matched = wanted.intersection(ranked).intersection(citations)
    wants_abstention = case["behavior"] == "abstain"
    forbidden = [phrase for phrase in case.get("forbidden", []) if contains(normalize(answer), phrase)]
    fact_score = mean(assessment["facts"]) if assessment["facts"] else None
    if wants_abstention:
        correct = assessment["abstain"] and not citations
    else:
        correct = not assessment["abstain"] and (all(assessment["facts"]) or (
            case["behavior"] == "clarify" and assessment["clarifies"]
        ))
    gold_docs = {evidence[eid]["doc_id"] for eid in wanted}
    found_docs = {evidence[eid]["doc_id"] for eid in ranked if eid in evidence}
    return {
        "retrieval": {str(k): retrieval_scores(ranked, case["relevance"], k) for k in CUTOFFS},
        "source_coverage": len(gold_docs & found_docs) / len(gold_docs) if len(gold_docs) > 1 else None,
        "fact_coverage": fact_score, "correct": bool(correct and not forbidden),
        "grounded_claims": sum(assessment["claims"]), "claims": len(assessment["claims"]),
        "citation_hits": len(matched), "citation_count": len(citations), "citation_gold": len(wanted),
        "unsupported_citations": len(citations) - len(matched), "expected_abstention": wants_abstention,
        "abstained": assessment["abstain"], "clean_abstention": assessment["abstain"] and not citations,
        "cited_abstention": assessment["abstain"] and bool(citations), "forbidden": forbidden,
    }


def summarize(rows):
    scores = [row["scores"] for row in rows]

    def available(values):
        nums = [value for value in values if value is not None]
        return mean(nums) if nums else None

    def ratio(numer, denom):
        return numer / denom if denom else None

    result = {f"{label}@{k}": available(score["retrieval"][str(k)][key] for score in scores if score["retrieval"][str(k)] is not None)
              for k in CUTOFFS for key, label in (("recall", "recall"), ("precision", "precision"), ("rr", "mrr"), ("ndcg", "ndcg"))}
    for k in CUTOFFS:
        result[f"hit_rate@{k}"] = available(s["retrieval"][str(k)]["rr"] > 0 for s in scores if s["retrieval"][str(k)] is not None)
    result["routing_accuracy"] = available(row.get("correct_route") for row in rows)
    result["mrr"] = available(next((1 / position for position, eid in enumerate(row["ranked"], 1)
                                    if eid in row["relevance"]), 0.0)
                              for row in rows if row["relevance"])
    true_abstentions = sum(score["expected_abstention"] and score["clean_abstention"] for score in scores)
    cited = sum(score["citation_count"] for score in scores)
    result.update({
        "source_coverage": available(s["source_coverage"] for s in scores),
        "fact_coverage": available(s["fact_coverage"] for s in scores),
        "answer_correctness": available(s["correct"] for s in scores),
        "grounding": ratio(sum(s["grounded_claims"] for s in scores), sum(s["claims"] for s in scores)),
        "citation_precision": ratio(sum(s["citation_hits"] for s in scores), cited),
        "citation_recall": ratio(sum(s["citation_hits"] for s in scores), sum(s["citation_gold"] for s in scores)),
        "unsupported_citation_rate": ratio(sum(s["unsupported_citations"] for s in scores), cited),
        "abstention_recall": ratio(true_abstentions, sum(s["expected_abstention"] for s in scores)),
        "abstention_precision": ratio(true_abstentions, sum(s["abstained"] for s in scores)),
        "cited_abstention_rate": ratio(sum(s["cited_abstention"] for s in scores), sum(s["abstained"] for s in scores)),
        "adversarial_failures": sum(bool(s["forbidden"]) for s in scores),
    })
    return {"cases": len(rows), "metrics": result}
