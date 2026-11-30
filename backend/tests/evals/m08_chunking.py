"""Compare PDF ingestion against the M-07 commit using separate synthetic PDFs."""

import argparse
import json
import subprocess
from types import ModuleType

from app.domains import ingestion
from config import IngestionSettings
from tests.evals.adapters import ROOT, FixtureEmbedding, cosine
from tests.evals.m08 import BASELINE_COMMIT
from tests.evals.scoring import digest, retrieval_scores
from tests.test_m04_ingestion import pdf_bytes

FIXTURES = (
    {
        "id": "paragraph-across-pages",
        "pages": ["The emergency override requires the copper",
                  "jumper before the controller restarts."],
        "query": "What does the emergency override require before restart?",
        "phrase": "copper jumper",
        "span": (1, 2),
    },
    {
        "id": "codes-inside-a-section",
        "pages": ["OVERVIEW\nThe failure indicators are listed below.\nHTTP 500\nAPI KEY\nQ1 2025\n"
                  "The reset switch is beneath the desk."],
        "query": "Where is the reset switch?",
        "phrase": "reset switch is beneath the desk",
        "span": (1, 1),
    },
    {
        "id": "distinct-sections",
        "pages": ["WORK EXPERIENCE\nThe service began in May.",
                  "PROJECTS\nThe rover was an exploration prototype."],
        "query": "What was the rover?",
        "phrase": "rover was an exploration prototype",
        "span": (2, 2),
    },
    {
        "id": "long-paragraph-with-overlap",
        "pages": ["Background information about the installation. " * 36 +
                  "The disposal container is violet."],
        "query": "What color is the disposal container?",
        "phrase": "disposal container is violet",
        "span": (1, 1),
    },
)


def evaluate_chunks(prepare, fixtures=FIXTURES):
    settings = IngestionSettings(max_pdf_pages=10, max_chunks_per_document=50)
    encoder = FixtureEmbedding()
    results = []
    for fixture in fixtures:
        pdf = pdf_bytes(page_texts=fixture["pages"])
        chunks, page_count = prepare(pdf, settings)
        query_vector = encoder.encode(fixture["query"])
        ranked = sorted(chunks, key=lambda chunk: -cosine(query_vector, encoder.encode(chunk["text"], chunk["chunk_index"])))
        relevant = {
            chunk["chunk_index"]: 1 for chunk in chunks
            if fixture["phrase"].lower() in " ".join(chunk["text"].lower().split())
        }
        ranked_ids = [chunk["chunk_index"] for chunk in ranked]
        spans = sorted({(chunk.get("page_start", chunk["page"]), chunk.get("page_end", chunk["page"]))
                        for chunk in chunks if chunk["chunk_index"] in relevant})
        results.append({
            "id": fixture["id"], "pdf_sha256": digest(pdf), "pdf_pages": page_count,
            "chunks": len(chunks), "max_chunk_characters": max(len(chunk["text"]) for chunk in chunks),
            "sections": sorted({chunk["section"] for chunk in chunks if "section" in chunk}),
            "relevant_page_spans": spans, "expected_page_span": fixture["span"],
            "correct_page_span_found": fixture["span"] in spans,
            "recall@3": retrieval_scores(ranked_ids, relevant, 3)["recall"] if relevant else 0.0,
        })
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=argparse.FileType("w", encoding="utf-8"), required=True)
    args = parser.parse_args()
    source = subprocess.check_output(["git", "show", f"{BASELINE_COMMIT}:backend/app/domains/ingestion.py"],
                                     cwd=ROOT, timeout=5)
    baseline = ModuleType("m08_baseline_ingestion")
    exec(compile(source, "baseline-ingestion.py", "exec"), baseline.__dict__)
    report = {
        "baseline_commit": BASELINE_COMMIT, "baseline_source_sha256": digest(source),
        "candidate_source_sha256": digest((ROOT / "backend/app/domains/ingestion.py").read_bytes()),
        "baseline": evaluate_chunks(baseline._prepare_pdf),
        "m08": evaluate_chunks(ingestion._prepare_pdf),
    }
    json.dump(report, args.json, ensure_ascii=False, indent=2)
    args.json.write("\n")


if __name__ == "__main__":
    main()
