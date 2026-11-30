"""All ratings here are synthetic test data. No human review is represented."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import review_custody as custody
import review_forms as forms

CLAIM_ID = "c-" + "1" * 24
QUESTION_ID = "q-" + "2" * 24
CLAIM_TEXT = "The glass carts stop at 5 p.m."
PASSAGE = {"id": "C1", "filename": "Practice Cart Notice.pdf", "page_start": 1, "page_end": 1, "text": CLAIM_TEXT}
CLAIM = {"review_id": CLAIM_ID, "claim_block": CLAIM_TEXT, "assigned_passages": [PASSAGE]}
QUESTION = {"review_id": QUESTION_ID, "context_passages": [PASSAGE], "cited_handles": ["C1"],
            "rendered_response": CLAIM_TEXT, "response_state": "answer"}
QUEST_RATING = {
    "review_id": QUESTION_ID, "shown_context_result": "correct_complete", "state_appropriate": True,
    "appropriate_states": ["answer"], "requested_parts": [
        {"part": "stop time", "result": "fulfilled", "handles": ["C1"], "rationale": "Synthetic regulation."}
    ], "material_errors": [], "extra_content": [],
    "citation_findings": [{"handle": "C1", "relevance": "supporting", "rationale": "Synthetic exact evidence."}],
    "flags": [], "rationale": "Synthetic test judgment.",
}
SOURCE_RATING = {"review_id": QUESTION_ID, "expected_states": ["answer"], "missing_pages": [],
                 "complete_against_source": True, "state_appropriate": True, "flags": [],
                 "rationale": "Synthetic test judgment."}
ATOMIZE = {"review_id": CLAIM_ID, "atoms": [{"quote": CLAIM_TEXT, "proposition": "Stops at 5 p.m."}],
           "nonfactual_reason": None}


class ReviewFormsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.packet = self.folder / "packet"
        self.packet.mkdir()
        forms.write_rows(self.packet / "claim-packet.jsonl", [CLAIM])
        forms.write_rows(self.packet / "question-packet.jsonl", [QUESTION])
        self.note = self.folder / "note.txt"
        self.note.write_text("SYNTHETIC TEST ONLY. No human attestation.")
        self.canon = self.folder / "canonical.jsonl"
        forms.write_rows(self.canon, [{**ATOMIZE, "basis": "Identical reviewer atomization",
                                       "atoms": [{"atom_id": "a1", **ATOMIZE["atoms"][0]}]}])
        self.library = self.folder / "source-library.jsonl"
        forms.write_rows(self.library, [{"filename": PASSAGE["filename"], "page": 1, "text": CLAIM_TEXT}])

    def submit(self, parent, phase, reviewer, rows, extra=None, prior=None):
        path = parent / f"{phase}.jsonl"
        forms.write_rows(path, rows)
        return forms.seal(parent / phase, phase, self.packet, extra, path, reviewer, self.note, prior)

    def test_complete_lock_hash_and_duplicate_export(self):
        lock = self.submit(self.folder, "question", "synthetic-a", [QUEST_RATING])
        self.assertEqual(lock["ratings_sha256"], forms.sha((self.folder / "question.jsonl").read_bytes()))
        manifest, rows = forms.verify_seal(self.folder / "question", "question", self.packet)
        self.assertEqual((manifest, rows), (lock, {QUESTION_ID: QUEST_RATING}))
        with self.assertRaises(FileExistsError):
            forms.seal(self.folder / "question", "question", self.packet, None, self.folder / "question.jsonl",
                       "synthetic-a", self.note)

    def test_hash_rejects_modified_rating_and_attestation(self):
        self.submit(self.folder, "question", "synthetic-a", [QUEST_RATING])
        orig = (self.folder / "question/ratings.jsonl").read_bytes()
        for filename, data in (("ratings.jsonl", orig + b" "), ("attestation.txt", b"Changed")):
            with self.subTest(asset=filename):
                path = self.folder / "question" / filename
                before = path.read_bytes()
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "content hash mismatch"):
                    forms.verify_seal(self.folder / "question", "question", self.packet)
                path.write_bytes(before)

    def test_hash_rejects_changed_packet(self):
        self.submit(self.folder, "question", "synthetic-a", [QUEST_RATING])
        with (self.packet / "question-packet.jsonl").open("ab") as fd:
            fd.write(b" ")
        with self.assertRaisesRegex(ValueError, "Review inputs changed"):
            forms.verify_seal(self.folder / "question", "question", self.packet)

    def test_requires_coverage_unique_ids_and_excludes_practice(self):
        inputs = forms.phase_data("question", self.packet)
        for ratings in ([], [QUEST_RATING] * 2, [{**QUEST_RATING, "review_id": "practice-1"}],
                        [QUEST_RATING, {**QUEST_RATING, "review_id": "practice-2"}]):
            with self.subTest(ratings=len(ratings)), self.assertRaises(ValueError):
                forms.validate("question", ratings, *inputs)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            forms.decode('{"review_id":"first","review_id":"second"}')
        with self.assertRaisesRegex(ValueError, "Invalid numeric constant"):
            forms.decode('{"rating":NaN}')

    def test_bool_state_citations_and_missing_pages(self):
        for record in ({**QUEST_RATING, "state_appropriate": 1}, {**QUEST_RATING, "appropriate_states": []},
                       {**QUEST_RATING, "citation_findings": []}):
            with self.assertRaises(ValueError):
                forms.validate("question", [record], *forms.phase_data("question", self.packet))
        with self.assertRaisesRegex(ValueError, "unshown authorized"):
            forms.validate("source", [{**SOURCE_RATING, "missing_pages":
                                       [{"filename": PASSAGE["filename"], "page": 1, "rationale": "Synthetic."}]}],
                           *forms.phase_data("source", self.packet, self.library))

    def test_canonical_quotes_and_assigned_evidence(self):
        data = forms.phase_data("claim", self.packet, self.canon)
        entry = {"atom_id": "a1", "grade": "supported", "evidence": [{"handle": "C1", "quote": "5 p.m."}],
                 "rationale": "Synthetic exact time."}
        forms.validate("claim", [{"review_id": CLAIM_ID, "ratings": [entry]}], *data)
        for invalid in ([{**entry, "evidence": []}], [{**entry, "evidence": [{"handle": "C19", "quote": "5 p.m."}]}],
                        [{**entry, "evidence": [{"handle": "C1", "quote": "9 p.m."}]}], []):
            with self.assertRaises(ValueError):
                forms.validate("claim", [{"review_id": CLAIM_ID, "ratings": invalid}], *data)
        with self.assertRaisesRegex(ValueError, "Atom quote is absent"):
            forms.validate("atomize", [{**ATOMIZE, "atoms": [{"quote": "Unseen", "proposition": "Test."}]}],
                           *forms.phase_data("atomize", self.packet))

    def test_source_requires_matching_first_pass(self):
        self.submit(self.folder, "question", "synthetic-a", [QUEST_RATING])
        source = self.folder / "source.jsonl"
        forms.write_rows(source, [SOURCE_RATING])
        with self.assertRaisesRegex(ValueError, "prior question seal"):
            forms.seal(self.folder / "source", "source", self.packet, self.library, source, "synthetic-a", self.note)
        with self.assertRaisesRegex(ValueError, "Reviewer changed"):
            forms.seal(self.folder / "source", "source", self.packet, self.library, source, "synthetic-b",
                       self.note, self.folder / "question")
        forms.seal(self.folder / "source", "source", self.packet, self.library, source, "synthetic-a", self.note,
                   self.folder / "question")
        lock, data = forms.verify_seal(self.folder / "source", "source", self.packet, self.library,
                                       self.folder / "question")
        self.assertEqual(data[QUESTION_ID], SOURCE_RATING)
        self.assertEqual(lock["prior_seal_sha256"], forms.sha((self.folder / "question/seal.json").read_bytes()))

    def test_complete_pair_uses_unchanged_canonical_and_sealed_source(self):
        paths = self.folder / "a", self.folder / "b"
        for reviewer, directory in zip(("synthetic-a", "synthetic-b"), paths, strict=True):
            directory.mkdir()
            self.submit(directory, "atomize", reviewer, [ATOMIZE])
            self.submit(directory, "question", reviewer, [QUEST_RATING])
            entry = {"atom_id": "a1", "grade": "supported", "evidence": [{"handle": "C1", "quote": "5 p.m."}],
                     "rationale": "Synthetic exact time."}
            self.submit(directory, "claim", reviewer, [{"review_id": CLAIM_ID, "ratings": [entry]}], self.canon)
            self.submit(directory, "source", reviewer, [SOURCE_RATING], self.library, directory / "question")
        self.assertEqual(list(custody.canonical_form(self.packet, *paths)), forms.read_rows(self.canon))
        joined, boundary, _, hashes, reviewers = custody.load_pair(self.packet, *paths, self.canon, self.library)
        self.assertEqual(reviewers, {"synthetic-a", "synthetic-b"})
        self.assertFalse(boundary)
        *_, scores, exposure = custody.build_plan(joined, boundary)
        self.assertFalse(exposure)
        self.assertTrue(scores["claim"]["reliability_floor_met"])
        self.assertEqual(set(hashes["synthetic-a"]), {"atomize", "claim", "question", "source"})


class CustodyMathTests(unittest.TestCase):
    def test_known_agreement(self):
        result = custody.agreement([(True, True), (False, False), (True, False), (False, False)], (False, True))
        self.assertEqual(result["table"], [[2, 0], [1, 1]])
        self.assertEqual(result["raw_agreement"], 0.75)
        self.assertAlmostEqual(result["cohen_kappa"], 0.5)
        self.assertAlmostEqual(result["gwet_ac1"], 9 / 17)
        self.assertFalse(result["reliability_floor_met"])
        constant = custody.agreement([("supported", "supported")] * 3, forms.GRADES)
        self.assertIsNone(constant["cohen_kappa"])
        self.assertEqual(constant["gwet_ac1"], 1.0)

    def test_preregistered_audit_all_disagreements_and_flags(self):
        a, b = [{"claim": {}, "source": {}, "question": {}} for _ in range(2)]
        for number in range(21):
            key = f"q-{number:024x}"
            a["source"][key] = {**SOURCE_RATING, "flags": ["exposure"] if number == 1 else []}
            b["source"][key] = {**SOURCE_RATING, "complete_against_source": number != 0}
            a["question"][key] = b["question"][key] = QUEST_RATING
        _, scope, scores, exposure = custody.build_plan((a, b), set())
        self.assertIn(("correct", f"q-{0:024x}"), scope)
        self.assertIn(("state", f"q-{1:024x}"), scope)
        self.assertEqual(exposure, {f"q-{1:024x}"})
        self.assertEqual(scores["correct"]["sampled_agreements"], 2)
        self.assertEqual(scores["state"]["sampled_agreements"], 3)
        self.assertEqual(scope, custody.build_plan((a, b), set())[1])

    def test_adjudication_preserves_unresolved_denominator(self):
        key = ("claim", f"{CLAIM_ID}/a1")
        pairs = {"claim": {key[1]: ("supported", "unsupported")}, "correct": {}, "state": {}}
        scope = {key: {"axis": key[0], "item_id": key[1]}}
        third = {key: {"rating": "partial", "rationale": "Synthetic rating."}}
        row = {**scope[key], "resolution": "unresolved", "final_rating": None,
               "evidence": [], "rationale": "Synthetic unresolved discrepancy."}
        final = custody.adjudicate(pairs, scope, third, [row], {CLAIM_ID: CLAIM}, {})
        stats = custody.summary(forms.GRADES, list(final["claim"].values()), "supported")
        self.assertEqual((stats["denominator"], stats["unresolved"], stats["rate"]), (1, 1, None))
        with self.assertRaisesRegex(ValueError, "Missing adjudications"):
            custody.adjudicate(pairs, scope, third, [], {CLAIM_ID: CLAIM}, {})
        with self.assertRaisesRegex(ValueError, "must have a majority"):
            custody.adjudicate(pairs, scope, third, [{
                **row, "resolution": "upheld", "final_rating": "unsupported"
            }], {CLAIM_ID: CLAIM}, {})

    def test_adjudication_assigned_quote_and_majority(self):
        key = ("claim", f"{CLAIM_ID}/a1")
        pairs = {"claim": {key[1]: ("supported", "unsupported")}, "correct": {}, "state": {}}
        scope = {key: {"axis": key[0], "item_id": key[1]}}
        third = {key: {"rating": "supported", "rationale": "Synthetic exact support."}}
        base = {**scope[key], "resolution": "upheld", "final_rating": "supported",
                "evidence": [{"filename": PASSAGE["filename"], "page": 1, "quote": "5 p.m."}],
                "rationale": "Synthetic majority verified."}
        outcome = custody.adjudicate(pairs, scope, third, [base], {CLAIM_ID: CLAIM}, {})
        self.assertEqual(outcome["claim"], {key[1]: "supported"})
        invalid = copy.deepcopy(base)
        invalid["evidence"][0]["page"] = 2
        with self.assertRaisesRegex(ValueError, "outside the allowed passage"):
            custody.adjudicate(pairs, scope, third, [invalid], {CLAIM_ID: CLAIM}, {})

    def test_clustered_interval_complete_only(self):
        self.assertEqual(custody.clustered_interval({"a": [True, True], "b": [True]}, True), [1.0, 1.0])
        self.assertIsNone(custody.clustered_interval({"a": [True], "b": [None]}, True))

    def test_standalone_package_allowlist_and_disjoint_calibration(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest = custody.make_bundles(Path(folder) / "delivery")
            path = Path(folder) / "delivery"
            with ZipFile(path / "01-blinded-review.zip") as archive:
                self.assertEqual(set(archive.namelist()), {*custody.BLIND_PACKET_FILES, "INSTRUCTIONS.md",
                                                          "QUICKSTART.md", "review_forms.py"})
                self.assertEqual(
                    [len(forms.jsonl(archive.read(name))) for name in custody.BLIND_PACKET_FILES], [106, 108]
                )
                for name in custody.BLIND_PACKET_FILES:
                    self.assertEqual(manifest["01-blinded-review.zip"]["files"][name],
                                     forms.sha(archive.read(name)))
            with ZipFile(path / "02-staged-source.zip") as archive:
                self.assertEqual(archive.namelist(), ["source-library.jsonl"])
            with ZipFile(path / "00-calibration.zip") as archive:
                examples = forms.exact_index(forms.jsonl(archive.read("calibration-examples.jsonl")), "practice_id")
                grades = forms.exact_index(forms.jsonl(archive.read("calibration-key.jsonl")), "practice_id", examples)
                self.assertTrue(all(key.startswith("practice-") for key in grades))
                self.assertEqual(len(grades), 17)
                self.assertEqual({a["grade"] for e in grades.values() for a in e.get("atoms", [])}, set(forms.GRADES))


if __name__ == "__main__":
    unittest.main()
