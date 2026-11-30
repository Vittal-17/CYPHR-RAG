import pytest

from app.domains.ingestion import _chunk_spans, _prepare_pdf, chunk_text, detect_section_header
from config import IngestionSettings
from tests.evals.m08_chunking import evaluate_chunks
from tests.test_m04_ingestion import pdf_bytes


@pytest.mark.parametrize("line", ["HTTP 500", "API KEY", "Q1 2025", "US-CERT", "NOTE 1", "API KEY:"])
def test_unfamiliar_codes_are_not_section_headers(line):
    assert detect_section_header(line, separated=True) is None


def test_structural_section_headers_and_blank_pages():
    pdf = pdf_bytes(page_texts=["1. Service Notes\nThe lamp stays lit", "", "after the switch opens."])
    chunks, page_count = _prepare_pdf(pdf, IngestionSettings(5, 10))
    assert page_count == 3
    assert [(row["page"], row["page_start"], row["page_end"], row["section"]) for row in chunks] == [
        (1, 1, 1, "1. SERVICE NOTES"), (3, 3, 3, "1. SERVICE NOTES"),
    ]
    assert detect_section_header("Service Notes:", separated=False) is None
    assert detect_section_header("Service Notes:", separated=True) == "SERVICE NOTES"


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (-1, 0), (10, -1), (10, 10), (10, 11)])
def test_invalid_overlap_raises_even_for_empty_text(size, overlap):
    with pytest.raises(ValueError, match="overlap"):
        chunk_text("", size, overlap)


@pytest.mark.parametrize(("size", "overlap"), [(4, 3), (12, 0), (19, 8), (30, 29)])
def test_bounded_monotonic_chunk_windows(size, overlap):
    text = "Short. A very long unbrokenword.\nNext.\n\nFinal sentence"
    spans = list(_chunk_spans(text, size, overlap))
    assert spans[0][0] == 0 and spans[-1][-1] == len(text)
    assert all(0 < end - start <= size for start, end in spans)
    assert all(next_start == end - overlap and next_start > start and next_end > end
               for (start, end), (next_start, next_end) in zip(spans, spans[1:]))
    assert chunk_text(text, size, overlap) == [text[start:end] for start, end in spans]


def test_ingestion_scorecard_covers_real_pdf_seams():
    scores = evaluate_chunks(_prepare_pdf)
    assert all(row["correct_page_span_found"] and row["recall@3"] == 1 for row in scores)
    assert all(row["max_chunk_characters"] <= 1000 for row in scores)
    assert scores[1]["sections"] == ["OVERVIEW"]
