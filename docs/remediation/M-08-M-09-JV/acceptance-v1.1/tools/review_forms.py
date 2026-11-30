"""Standalone, standard-library JSONL form builder and validator."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

VERSION = "cyphr-review-v1.1"
PHASES = ("atomize", "claim", "question", "source", "third")
STATES = ("answer", "partial_answer", "clarify", "abstain")
GRADES = ("supported", "partial", "unsupported", "contradicted")
RESULTS = ("correct_complete", "correct_partial", "partially_correct", "incorrect",
           "correct_clarification", "correct_abstention")
FLAGS = ("citation_alignment", "scope", "state", "exposure")
AXES = {"claim": GRADES, "correct": (False, True), "state": (False, True)}
ITEM_ID = re.compile(r"(?:q-[0-9a-f]{24}|c-[0-9a-f]{24}/a[1-9][0-9]*)")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON key {key}")
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError(f"Invalid numeric constant {value}")


def decode(data):
    return json.loads(data, object_pairs_hook=unique_object, parse_constant=invalid_constant)


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def jsonl(data):
    return [decode(line) for line in data.splitlines()]


def read_rows(path):
    return jsonl(path.read_bytes())


def write_rows(path, rows):
    with path.open("xb") as file:
        for row in rows:
            file.write(encode(row) + b"\n")


def shape(row, fields):
    require(isinstance(row, dict) and row.keys() == set(fields.split()), f"Expected fields {fields}")


def text(value):
    require(isinstance(value, str) and bool(value.strip()), "Expected nonempty text")
    return value


def choice(value, options):
    require(any(type(value) is type(item) and value == item for item in options), f"Expected one of {options}")
    return value


def items(value):
    require(isinstance(value, list), "Expected a list")
    return value


def checked_list(value, check):
    return [check(item) for item in items(value)]


def distinct_list(value, options):
    checked = checked_list(value, lambda item: choice(item, options))
    require(len(checked) == len(set(checked)), "Repeated list member")
    return checked


def exact_index(rows, field, expected=None):
    result = {}
    for row in rows:
        require(isinstance(row, dict) and field in row, f"Expected an object with {field}")
        key = text(row[field])
        require(key not in result, f"Duplicate ID {key}")
        result[key] = row
    if expected is not None:
        missing, unknown = set(expected) - result.keys(), result.keys() - set(expected)
        require(not (missing or unknown), f"ID mismatch: {len(missing)} missing, {len(unknown)} unknown")
    return result


def packet_rows(packet, family):
    rows = exact_index(read_rows(packet / f"{family}-packet.jsonl"), "review_id")
    require(rows, f"Empty {family} packet")
    prefix = "c" if family == "claim" else "q"
    require(all(re.fullmatch(f"{prefix}-[0-9a-f]{{24}}", key) for key in rows),
            "Only blinded acceptance IDs are allowed")
    return rows


def atom_rows(row, block, canonical=False):
    fields = "review_id nonfactual_reason atoms"
    shape(row, fields + " basis" if canonical else fields)
    require((row["nonfactual_reason"] is None) == bool(row["atoms"]), "Supply atoms or a nonfactual reason")
    if row["nonfactual_reason"] is not None:
        text(row["nonfactual_reason"])
    if canonical:
        text(row["basis"])
    seen = set()
    for index, atom in enumerate(items(row["atoms"]), 1):
        shape(atom, "atom_id quote proposition" if canonical else "quote proposition")
        quote, proposition = text(atom["quote"]), text(atom["proposition"])
        require(quote in block, "Atom quote is absent from its claim block")
        require((quote, proposition) not in seen, "Duplicate atom")
        seen.add((quote, proposition))
        if canonical:
            require(atom["atom_id"] == f"a{index}", "Canonical atom IDs must be consecutive")


def canonical_rows(path, packet):
    grouped = exact_index(read_rows(path), "review_id", packet)
    for key, row in grouped.items():
        atom_rows(row, packet[key]["claim_block"], canonical=True)
    require(any(row["atoms"] for row in grouped.values()), "Canonical list has no factual atoms")
    return grouped


def evidence_quotes(value, passages):
    for item in items(value):
        shape(item, "handle quote")
        handle = choice(item["handle"], tuple(passages))
        require(text(item["quote"]) in passages[handle], "Evidence quote is absent from the referenced passage")


def claim_rating(row, record, canonical):
    shape(row, "review_id ratings")
    passages = {p["id"]: p["text"] for p in record["assigned_passages"]}
    grades = exact_index(items(row["ratings"]), "atom_id", [atom["atom_id"] for atom in canonical["atoms"]])
    for rating in grades.values():
        shape(rating, "atom_id grade evidence rationale")
        grade = choice(rating["grade"], GRADES)
        text(rating["rationale"])
        evidence_quotes(rating["evidence"], passages)
        require(grade == "unsupported" or rating["evidence"], "Grade requires an assigned evidence excerpt")


def question_rating(row, record):
    shape(row, "review_id shown_context_result state_appropriate appropriate_states requested_parts "
               "material_errors extra_content citation_findings flags rationale")
    result = choice(row["shown_context_result"], RESULTS)
    state_ok = choice(row["state_appropriate"], (False, True))
    states = distinct_list(row["appropriate_states"], STATES)
    require(state_ok == (record["response_state"] in states), "State grade disagrees with listed states")
    if result.startswith("correct_"):
        require(state_ok and not row["material_errors"], "Correct judgment requires an appropriate state and no material errors")
    text(row["rationale"])
    distinct_list(row["flags"], FLAGS)
    handles = tuple(p["id"] for p in record["context_passages"])
    require(items(row["requested_parts"]), "List at least one requested part")
    for part in row["requested_parts"]:
        shape(part, "part result handles rationale")
        text(part["part"])
        choice(part["result"], ("fulfilled", "missing", "wrong", "ambiguous"))
        distinct_list(part["handles"], handles)
        text(part["rationale"])
    checked_list(row["material_errors"], text)
    for extra in items(row["extra_content"]):
        shape(extra, "quote relevance rationale")
        require(text(extra["quote"]) in record["rendered_response"], "Extra-content quote is absent from the response")
        choice(extra["relevance"], ("relevant", "irrelevant", "questionable"))
        text(extra["rationale"])
    citations = exact_index(items(row["citation_findings"]), "handle", record["cited_handles"])
    for citation in citations.values():
        shape(citation, "handle relevance rationale")
        choice(citation["relevance"], ("supporting", "distractor", "uncertain"))
        text(citation["rationale"])


def source_rating(row, record, library):
    shape(row, "review_id expected_states missing_pages complete_against_source state_appropriate flags rationale")
    states = distinct_list(row["expected_states"], STATES)
    require(states, "List at least one acceptable state for the authorized source")
    state_ok = choice(row["state_appropriate"], (False, True))
    require(state_ok == (record["response_state"] in states), "End-to-end state grade disagrees with listed states")
    complete = choice(row["complete_against_source"], (False, True))
    require(not complete or state_ok, "Complete end-to-end response requires an appropriate state")
    text(row["rationale"])
    distinct_list(row["flags"], FLAGS)
    context_pages = {(p["filename"], page) for p in record["context_passages"]
                     for page in range(p["page_start"], p["page_end"] + 1)}
    seen = set()
    for page in items(row["missing_pages"]):
        shape(page, "filename page rationale")
        require(type(page["page"]) is int, "Page must be an integer")
        key = text(page["filename"]), page["page"]
        require(key in library and key not in context_pages and key not in seen,
                "Missing page must be a unique, unshown authorized library page")
        seen.add(key)
        text(page["rationale"])


def assignment_rows(path):
    rows = {}
    for item in read_rows(path):
        shape(item, "axis item_id")
        axis = choice(item["axis"], tuple(AXES))
        key = (axis, text(item["item_id"]))
        require(ITEM_ID.fullmatch(key[1]) and key not in rows and (axis == "claim") == key[1].startswith("c-"),
                "Invalid or duplicate third-review assignment")
        rows[key] = item
    require(rows, "Empty third-review scope")
    return rows


def third_ratings(rows, scope):
    ratings = {}
    for row in rows:
        shape(row, "axis item_id rating rationale")
        key = choice(row["axis"], tuple(AXES)), text(row["item_id"])
        require(key in scope and key not in ratings, "Unexpected or duplicate third rating")
        choice(row["rating"], AXES[key[0]])
        text(row["rationale"])
        ratings[key] = row
    require(ratings.keys() == scope.keys(), "Missing third ratings")
    return ratings


def phase_data(phase, packet, extra=None):
    if phase == "third":
        return assignment_rows(extra), {}
    family = "claim" if phase in ("atomize", "claim") else "question"
    records = packet_rows(packet, family)
    if phase == "claim":
        return records, canonical_rows(extra, records)
    if phase == "source":
        return records, {(row["filename"], row["page"]) for row in read_rows(extra)}
    return records, {}


def validate(phase, data, records, context):
    if phase == "third":
        return third_ratings(data, records)
    by_id = exact_index(data, "review_id", records)
    for key, row in by_id.items():
        try:
            if phase == "atomize":
                atom_rows(row, records[key]["claim_block"])
            elif phase == "claim":
                claim_rating(row, records[key], context[key])
            elif phase == "question":
                question_rating(row, records[key])
            elif phase == "source":
                source_rating(row, records[key], context)
        except ValueError as error:
            raise ValueError(f"{key}: {error}") from error
    return by_id


def blank_rows(phase, records, context):
    if phase == "third":
        return [{**record, "rating": None, "rationale": None} for record in records.values()]
    blanks = {
        "atomize": {"nonfactual_reason": None, "atoms": []},
        "question": {"shown_context_result": None, "state_appropriate": None, "appropriate_states": [],
                     "requested_parts": [], "material_errors": [], "extra_content": [], "citation_findings": [],
                     "flags": [], "rationale": None},
        "source": {"expected_states": [], "missing_pages": [], "complete_against_source": None,
                   "state_appropriate": None, "flags": [], "rationale": None},
    }
    rows = []
    for key, record in records.items():
        blank = {"review_id": key, **blanks.get(phase, {})}
        if phase == "question":
            blank["citation_findings"] = [{"handle": handle, "relevance": None, "rationale": None}
                                          for handle in record["cited_handles"]]
        if phase == "claim":
            blank["ratings"] = [{"atom_id": atom["atom_id"], "grade": None, "evidence": [], "rationale": None}
                                for atom in context[key]["atoms"]]
        rows.append(blank)
    return rows


def phase_hashes(phase, packet, extra):
    names = {}
    if phase != "third":
        family = "claim" if phase in ("atomize", "claim") else "question"
        names["packet_sha256"] = sha((packet / f"{family}-packet.jsonl").read_bytes())
    if extra is not None:
        names["phase_input_sha256"] = sha(extra.read_bytes())
    return names


def verify_seal(directory, phase, packet, extra=None, prior=None):
    manifest = decode((directory / "seal.json").read_bytes())
    shape(manifest, "schema phase reviewer inputs prior_seal_sha256 ratings_sha256 attestation_sha256 rows")
    require(manifest["schema"] == VERSION and manifest["phase"] == phase, "Wrong seal version or phase")
    text(manifest["reviewer"])
    ratings = directory / "ratings.jsonl"
    recorded = ratings.read_bytes()
    require(manifest["ratings_sha256"] == sha(recorded)
            and manifest["attestation_sha256"] == sha((directory / "attestation.txt").read_bytes()),
            "Sealed content hash mismatch")
    require(manifest["inputs"] == phase_hashes(phase, packet, extra), "Review inputs changed")
    expected_prior = sha((prior / "seal.json").read_bytes()) if prior else None
    require(manifest["prior_seal_sha256"] == expected_prior, "Prior seal hash mismatch")
    if phase == "source":
        require(prior is not None, "Source review requires the sealed question pass")
        original, _ = verify_seal(prior, "question", packet)
        require(original["reviewer"] == manifest["reviewer"], "Reviewer changed between question and source passes")
    entries = validate(phase, jsonl(recorded), *phase_data(phase, packet, extra))
    require(type(manifest["rows"]) is int and manifest["rows"] == len(entries), "Sealed row count mismatch")
    return manifest, entries


def seal(directory, phase, packet, extra, ratings, reviewer, attestation, prior=None):
    require(phase != "source" or prior is not None, "Source review requires a prior question seal")
    require(prior is None or phase == "source", "Prior seals are used only for the source phase")
    recorded = ratings.read_bytes()
    entries = validate(phase, jsonl(recorded), *phase_data(phase, packet, extra))
    signed = attestation.read_bytes()
    text(signed.decode("utf-8"))
    if prior is not None:
        manifest, _ = verify_seal(prior, "question", packet)
        require(manifest["reviewer"] == reviewer, "Reviewer changed between question and source passes")
    metadata = {
        "schema": VERSION, "phase": phase, "reviewer": text(reviewer), "rows": len(entries),
        "inputs": phase_hashes(phase, packet, extra),
        "prior_seal_sha256": sha((prior / "seal.json").read_bytes()) if prior else None,
        "ratings_sha256": sha(recorded), "attestation_sha256": sha(signed),
    }
    directory.mkdir(mode=0o700, exist_ok=False)
    for name, data in (("ratings.jsonl", recorded), ("attestation.txt", signed), ("seal.json", encode(metadata) + b"\n")):
        (directory / name).write_bytes(data)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("make", "check", "seal"))
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("--packet", type=Path, default=Path("."))
    parser.add_argument("--input", type=Path, help="Canonical atoms, delayed source library, or third assignments")
    parser.add_argument("--ratings", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--reviewer", help="Custodian-assigned reviewer ID")
    parser.add_argument("--attestation", type=Path)
    parser.add_argument("--prior", type=Path, help="Sealed question ratings for the source phase")
    args = parser.parse_args()
    try:
        require((args.input is not None) == (args.phase in ("claim", "source", "third")), "Supply the phase input file when required")
        if args.action == "make":
            require(args.out is not None, "Specify --out")
            write_rows(args.out, blank_rows(args.phase, *phase_data(args.phase, args.packet, args.input)))
        elif args.action == "check":
            require(args.ratings is not None, "Specify --ratings")
            rows = validate(args.phase, read_rows(args.ratings), *phase_data(args.phase, args.packet, args.input))
            print(f"Validated {len(rows)} {args.phase} records")
        else:
            require(all((args.out, args.ratings, args.reviewer, args.attestation)), "Specify output, ratings, reviewer and attestation")
            entry = seal(args.out, args.phase, args.packet, args.input, args.ratings, args.reviewer, args.attestation, args.prior)
            print(f"Sealed {entry['rows']} records, SHA-256 {entry['ratings_sha256']}")
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"Review validation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
