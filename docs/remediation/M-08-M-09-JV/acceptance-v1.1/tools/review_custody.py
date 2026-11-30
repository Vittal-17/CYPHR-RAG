"""Custodian-only tooling for blind review on local, synthetic materials."""

import argparse
import math
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from review_forms import (
    AXES, VERSION, canonical_rows, choice, decode, encode, exact_index, items, packet_rows,
    read_rows, require, sha, shape, text, verify_seal, write_rows,
)

REVISION = Path(__file__).resolve().parents[1]
JV = REVISION.parent
ORIGINAL = JV / "acceptance-v1"
ORIGINAL_INTEGRITY_SHA = "c4b9ffbde171681b0f617379d689cde0a173e0c03a7095b0059cac8b7d273a2d"
AUDIT_SEED = "cyphr-independent-review-v1.1-agreement-audit"
BLIND_PACKET_FILES = ("claim-packet.jsonl", "question-packet.jsonl")


def original_material():
    raw = (ORIGINAL / "INTEGRITY.json").read_bytes()
    require(sha(raw) == ORIGINAL_INTEGRITY_SHA, "Original review manifest changed")
    manifest = decode(raw)
    assets = {}
    for name in (*BLIND_PACKET_FILES, "source-library.jsonl"):
        data = (ORIGINAL / "reviewer" / name).read_bytes()
        require(sha(data) == manifest["derived_review_materials"][f"reviewer/{name}"],
                f"Original review asset changed: {name}")
        assets[name] = data
    return assets, manifest


def write_object(path, value):
    with path.open("xb") as fd:
        fd.write(encode(value) + b"\n")


def write_bundle(path, files):
    with ZipFile(path, "x", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    with ZipFile(path) as archive:
        require(archive.namelist() == list(files) and archive.testzip() is None
                and all(archive.read(name) == value for name, value in files.items()), "Archive verification failed")
    return {"sha256": sha(path.read_bytes()), "files": {name: sha(data) for name, data in files.items()}}


def make_bundles(out):
    assets, _ = original_material()
    out.mkdir(mode=0o700, exist_ok=False)
    private_assets = {
        "01-blinded-review.zip": {
            **{name: assets[name] for name in BLIND_PACKET_FILES},
            "INSTRUCTIONS.md": (ORIGINAL / "reviewer" / "INSTRUCTIONS.md").read_bytes(),
            "QUICKSTART.md": (REVISION / "QUICKSTART.md").read_bytes(),
            "review_forms.py": Path(__file__).with_name("review_forms.py").read_bytes(),
        },
        "02-staged-source.zip": {"source-library.jsonl": assets["source-library.jsonl"]},
        "00-calibration.zip": {
            "CALIBRATION.md": (REVISION / "CALIBRATION.md").read_bytes(),
            **{name: (REVISION / name).read_bytes() for name in ("calibration-examples.jsonl", "calibration-key.jsonl")},
        },
    }
    manifest = {name: write_bundle(out / name, content) for name, content in private_assets.items()}
    write_object(out / "bundle-manifest.json", manifest)
    return manifest


def agreement(pairs, labels):
    count = len(pairs)
    table = [[sum((a, b) == (left, right) for a, b in pairs) for right in labels] for left in labels]
    matches = sum(table[i][i] for i in range(len(labels)))
    if not count:
        return {"labels": labels, "table": table, "matches": 0, "total": 0, "raw_agreement": None,
                "cohen_kappa": None, "gwet_ac1": None, "reliability_floor_met": False}
    observed = matches / count
    left = Counter(a for a, _ in pairs)
    right = Counter(b for _, b in pairs)
    kappa_chance = sum(left[v] * right[v] for v in labels) / count**2
    pooled = [(left[v] + right[v]) / (2 * count) for v in labels]
    ac1_chance = sum(p * (1 - p) for p in pooled) / (len(labels) - 1)
    kappa = (observed - kappa_chance) / (1 - kappa_chance) if kappa_chance != 1 else None
    ac1 = (observed - ac1_chance) / (1 - ac1_chance)
    return {"labels": labels, "table": table, "matches": matches, "total": count, "raw_agreement": observed,
            "cohen_kappa": kappa, "gwet_ac1": ac1, "reliability_floor_met": observed >= 0.80 and ac1 >= 0.67}


def decomposition_signature(row):
    return bool(row["nonfactual_reason"]), sorted((a["quote"], a["proposition"]) for a in row["atoms"])


def independent_atomization(packet, a, b):
    a_seal, left = verify_seal(a / "atomize", "atomize", packet)
    b_seal, right = verify_seal(b / "atomize", "atomize", packet)
    require(a_seal["reviewer"] != b_seal["reviewer"], "Two distinct reviewer IDs are required")
    return (a_seal["reviewer"], b_seal["reviewer"]), left, right


def canonical_form(packet, a, b):
    _, left, right = independent_atomization(packet, a, b)
    for key, row in left.items():
        same = decomposition_signature(row) == decomposition_signature(right[key])
        entry = {"review_id": key, "basis": None, "atoms": [], "nonfactual_reason": None}
        if same:
            entry.update(basis="Identical reviewer atomization", nonfactual_reason=row["nonfactual_reason"],
                         atoms=[{"atom_id": f"a{i}", **atom} for i, atom in enumerate(row["atoms"], 1)])
        yield entry


def load_pair(packet, a, b, canonical, library):
    identities, left, right = independent_atomization(packet, a, b)
    claims = packet_rows(packet, "claim")
    canon = canonical_rows(canonical, claims)
    boundary = {key for key in claims if decomposition_signature(left[key]) != decomposition_signature(right[key])
                or decomposition_signature(left[key]) != decomposition_signature(canon[key])}
    require(all(canon[key]["basis"] != "Identical reviewer atomization" for key in boundary),
            "Changed atomization requires written boundary adjudication")
    joined = {}
    hashes = {"canonical_atoms_sha256": sha(canonical.read_bytes()), "source_library_sha256": sha(library.read_bytes())}
    for path, identity in zip((a, b), identities, strict=True):
        submitted = {}
        for phase, extra in (("claim", canonical), ("question", None), ("source", library)):
            prior = path / "question" if phase == "source" else None
            manifest, submitted[phase] = verify_seal(path / phase, phase, packet, extra, prior)
            require(manifest["reviewer"] == identity, "Reviewer identity differs across sealed phases")
        joined[identity] = submitted
        hashes[identity] = {phase: sha((path / phase / "seal.json").read_bytes())
                            for phase in ("atomize", "claim", "question", "source")}
    return tuple(joined.values()), boundary, canon, hashes, set(identities)


def build_plan(joined, boundary):
    a, b = joined
    pairs = {key: {} for key in AXES}
    flagged = {key: set() for key in AXES}
    exposed = set()
    for key, row in a["claim"].items():
        other = {rating["atom_id"]: rating["grade"] for rating in b["claim"][key]["ratings"]}
        for rating in row["ratings"]:
            atom = f"{key}/{rating['atom_id']}"
            pairs["claim"][atom] = (rating["grade"], other[rating["atom_id"]])
            if key in boundary:
                flagged["claim"].add(atom)
    for key, row in a["source"].items():
        other = b["source"][key]
        for axis, field in (("correct", "complete_against_source"), ("state", "state_appropriate")):
            pairs[axis][key] = (row[field], other[field])
        flags = (set(row["flags"]) | set(other["flags"])
                 | set(a["question"][key]["flags"]) | set(b["question"][key]["flags"]))
        if flags:
            flagged["correct"].add(key)
            flagged["state"].add(key)
        if "exposure" in flags:
            exposed.add(key)

    scope = {}
    scores = {}
    for axis, labels in AXES.items():
        axis_pairs = pairs[axis]
        same = [key for key, (left, right) in axis_pairs.items() if left == right]
        different = set(axis_pairs) - set(same)
        ordered = sorted(same, key=lambda key: (sha(encode([AUDIT_SEED, axis, key])), key))
        sampled = set(ordered[:math.ceil(len(same) / 10)])
        scores[axis] = {**agreement(list(axis_pairs.values()), labels), "disagreements": len(different),
                        "sampled_agreements": len(sampled), "flagged_items": len(flagged[axis])}
        for key in sorted(different | sampled | flagged[axis]):
            scope[(axis, key)] = {"axis": axis, "item_id": key}
    scores["claim_supported_binary"] = agreement(
        [(left == "supported", right == "supported") for left, right in pairs["claim"].values()], (False, True)
    )
    return pairs, scope, scores, exposed


def span_library(rows):
    return {(row["filename"], row["page"]): row["text"] for row in rows}


def adjudicate(pairs, scope, third, dispositions, claim_packet, library):
    final = {axis: {key: pair[0] for key, pair in found.items()} for axis, found in pairs.items()}
    require(third.keys() == scope.keys(), "Third ratings do not match assignment")
    seen = set()
    for row in dispositions:
        shape(row, "axis item_id resolution final_rating evidence rationale")
        key = choice(row["axis"], tuple(AXES)), text(row["item_id"])
        require(key in scope and key not in seen, "Duplicate or unexpected adjudication")
        seen.add(key)
        axis, item = key
        labels = AXES[axis]
        result = choice(row["resolution"], ("upheld", "adjudicated", "unresolved"))
        text(row["rationale"])
        if axis == "claim":
            assigned = claim_packet[item.split("/")[0]]["assigned_passages"]
            passages = {(p["filename"], page): p["text"]
                        for p in assigned for page in range(p["page_start"], p["page_end"] + 1)}
        else:
            passages = library
        for excerpt in items(row["evidence"]):
            shape(excerpt, "filename page quote")
            require(type(excerpt["page"]) is int, "Page must be an integer")
            local_passage = passages.get((text(excerpt["filename"]), excerpt["page"]))
            require(local_passage and text(excerpt["quote"]) in local_passage,
                    "Adjudication excerpt is outside the allowed passage")
        rating = row["final_rating"]
        if result == "unresolved":
            require(rating is None, "Unresolved adjudication cannot carry a rating")
        else:
            choice(rating, labels)
            if result == "upheld":
                votes = [*pairs[axis][item], third[key]["rating"]]
                require(votes.count(rating) >= 2, "Upheld rating must have a majority")
            if axis == "claim" and rating != "unsupported":
                require(row["evidence"], "Adjudicated factual support requires an assigned evidence excerpt")
        final[axis][item] = rating
    require(seen == set(scope), "Missing adjudications")
    return final


def summary(labels, values, positive):
    bins = Counter(values)
    pending = bins[None]
    successes = bins[positive]
    return {"denominator": len(values), "numerator": successes, "unresolved": pending,
            "counts": [{"rating": label, "count": bins[label]} for label in labels],
            "rate": successes / len(values) if values and not pending else None}


def clustered_interval(values, label):
    if len(values) < 2 or any(None in group for group in values.values()):
        return None
    groups = [(sum(item == label for item in group), len(group)) for _, group in sorted(values.items())]
    rng = random.Random(1909)
    estimates = []
    for _ in range(2000):
        sample = rng.choices(groups, k=len(groups))
        estimates.append(sum(pair[0] for pair in sample) / sum(pair[1] for pair in sample))
    estimates.sort()
    return [estimates[50], estimates[1949]]


def unblind(final, key_path, categories, expected_sha):
    raw = key_path.read_bytes()
    require(sha(raw) == expected_sha, "Custodian key does not match the original")
    key = decode(raw)
    require(set(key["questions"]) == set(final["correct"]) == set(final["state"])
            and all(item.split("/")[0] in key["claims"] for item in final["claim"]),
            "Rating IDs do not match the blind key")
    reports = {}
    for axis, choices in AXES.items():
        positive = "supported" if axis == "claim" else True
        groups = defaultdict(lambda: defaultdict(list))
        for item, value in final[axis].items():
            identifier = item.split("/")[0]
            entry = key["claims" if axis == "claim" else "questions"][identifier]
            case, run = entry["case_id"], f"run-{entry['run']}"
            category = categories[case]
            for label in ("pooled", run, f"category/{category}", f"{run}/{category}"):
                groups[label][case].append(value)
        reports[axis] = {name: {
            **summary(choices, [value for group in by_case.values() for value in group], positive),
            "case_clusters": len(by_case), "cluster_bootstrap_95": clustered_interval(by_case, positive),
        } for name, by_case in sorted(groups.items())}
    return reports


def live_packet_check(packet, library):
    assets, manifest = original_material()
    for name in BLIND_PACKET_FILES:
        require((packet / name).read_bytes() == assets[name], f"Packet differs from finalized material: {name}")
    if library:
        require(library.read_bytes() == assets["source-library.jsonl"], "Source library changed")
    return manifest


def run_custody(args):
    if args.action == "bundle":
        print(f"Verified {len(make_bundles(args.out))} standalone packages")
        return
    require(all((args.packet, args.a, args.b)), "Specify the packet and two reviewer directories")
    integrity = live_packet_check(args.packet, args.library)
    if args.action == "canon-form":
        write_rows(args.out, canonical_form(args.packet, args.a, args.b))
        return
    if args.action == "source-ready":
        identities, _, _ = independent_atomization(args.packet, args.a, args.b)
        locks = {}
        for parent, reviewer in zip((args.a, args.b), identities, strict=True):
            lock = parent / "question"
            question, _ = verify_seal(lock, "question", args.packet)
            require(question["reviewer"] == reviewer, "Question pass reviewer mismatch")
            locks[reviewer] = sha((lock / "seal.json").read_bytes())
        write_object(args.out, {"schema": VERSION, "sealed_first_passes": locks})
        return
    require(all((args.canonical, args.library)), "Specify the canonical atom list and staged source library")
    joined, boundary, _, hashes, identities = load_pair(args.packet, args.a, args.b, args.canonical, args.library)
    pairs, scope, scores, exposed = build_plan(joined, boundary)
    details = {"schema": VERSION, "agreement": scores, "atomization_blocks_requiring_adjudication": len(boundary),
               "exposure_flags": len(exposed), "sampling_seed": AUDIT_SEED, "input_seal_hashes": hashes}
    if args.action == "plan":
        args.out.mkdir(mode=0o700, exist_ok=False)
        write_rows(args.out / "third-assignments.jsonl", scope.values())
        write_object(args.out / "owner-agreement.json", details)
        print(f"Third-review assignments: {len(scope)}")
        return
    require(all((args.assignments, args.third, args.dispositions, args.adjudication_attestation)),
            "Specify third assignments, sealed ratings, dispositions and adjudicator attestation")
    assignment_rows = read_rows(args.assignments)
    require(assignment_rows == list(scope.values()), "Third assignments differ from the preregistered selection")
    third_seal, third = verify_seal(args.third, "third", args.packet, args.assignments)
    require(third_seal["reviewer"] not in identities, "Third reviewer must have a distinct ID")
    adjudication_attestation = args.adjudication_attestation.read_bytes()
    text(adjudication_attestation.decode("utf-8"))
    final = adjudicate(pairs, scope, third, read_rows(args.dispositions),
                       packet_rows(args.packet, "claim"), span_library(read_rows(args.library)))
    rates = {axis: summary(options, list(final[axis].values()), "supported" if axis == "claim" else True)
             for axis, options in AXES.items()}
    blocked = not all(scores[axis]["reliability_floor_met"] for axis in AXES) or bool(exposed) or any(
        data["unresolved"] for data in rates.values()
    )
    details.update({
        "status": "review_blocked" if blocked else "review_calculated_pending_owner_decision",
        "adjudicated_blind_metrics": rates,
        "third_seal_sha256": sha((args.third / "seal.json").read_bytes()),
        "dispositions_sha256": sha(args.dispositions.read_bytes()),
        "adjudication_attestation_sha256": sha(adjudication_attestation),
        "assignments_sha256": sha(args.assignments.read_bytes()),
    })
    if args.key:
        require(not blocked, "Unblind only after review reliability, exposure and disagreements are cleared")
        corpus = JV.parents[2] / "backend/tests/evals/corpus/v1.json"
        raw = corpus.read_bytes()
        require(sha(raw) == integrity["protected_artifact_sha256"]["backend/tests/evals/corpus/v1.json"], "Frozen corpus changed")
        details["unblinded_breakdown"] = unblind(final, args.key, {c["id"]: c["category"] for c in decode(raw)["cases"]},
                                                integrity["review_custodian_key_sha256"])
    write_object(args.out, details)
    print(details["status"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("bundle", "canon-form", "source-ready", "plan", "finalize"))
    parser.add_argument("--out", type=Path, required=True)
    for name in ("packet", "a", "b", "canonical", "library", "assignments", "third", "dispositions",
                 "adjudication-attestation", "key"):
        parser.add_argument(f"--{name}", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        run_custody(args)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"Review custody failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
