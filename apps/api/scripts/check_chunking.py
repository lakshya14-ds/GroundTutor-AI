"""Gate 1: real-tokenizer chunking windows, citations, and stable IDs.

Builds PDF, notes, and article fixtures through real ingestion, windows them
with the pinned E5 tokenizer, and asserts window sizes, 50-token overlap, no
cross-page windows, preserved page/paragraph citations, exact quote
round-trips through verified offsets, deterministic output, stable citation
IDs, and that every window fits the 512-token E5 input with its prefix.

Needs provisioned artifacts. Run from the repo root::

    uv run --directory apps/api python -m scripts.check_chunking
"""

from itertools import pairwise
from uuid import UUID

from app.ingestion.fixtures import HTML_ARTICLE, build_text_pdf
from app.ingestion.notes import extract_notes
from app.ingestion.pdf import extract_pdf
from app.ingestion.web import extract_article
from app.retrieval.chunking import E5_INPUT_LIMIT, build_windows, stable_chunk_id
from app.retrieval.tokenizer import E5WindowTokenizer

DOC = UUID("66666666-6666-4666-8666-666666666666")

SENTENCES = [
    "Photosynthesis converts light into chemical energy in chloroplasts.",
    "Light-dependent reactions run in the thylakoid membranes of the chloroplast.",
    "The Calvin cycle fixes carbon dioxide into sugar in the stroma.",
    "Chlorophyll absorbs red and blue light and reflects green light.",
    "Water molecules split to release oxygen as a byproduct.",
    "प्रकाश संश्लेषण में पौधे सूर्य के प्रकाश का उपयोग करते हैं।",
    "माइटोकॉन्ड्रिया कोशिकीय श्वसन द्वारा एटीपी बनाता है।",
]


def long_notes(paragraphs=6, repeats=14, sentences=SENTENCES):
    blocks = []
    for index in range(paragraphs):
        lines = [sentences[(index + offset) % len(sentences)] for offset in range(repeats)]
        blocks.append(" ".join(lines))
    return "\n\n".join(blocks)


ENGLISH_SENTENCES = [sentence for sentence in SENTENCES if sentence.isascii()]


def main() -> None:
    tokenizer = E5WindowTokenizer()
    pdf_units = list(
        extract_pdf(
            build_text_pdf(
                ["Short page one.", None, long_notes(1, 60, ENGLISH_SENTENCES), "Final page."]
            )
        ).chunks
    )
    notes_units = list(extract_notes(long_notes()).chunks)
    web_units = list(extract_article(HTML_ARTICLE).chunks)
    cases = {"pdf": pdf_units, "notes": notes_units, "web": web_units}

    total_windows = 0
    multi_window_units = 0
    for name, units in cases.items():
        first = build_windows(units, tokenizer)
        assert build_windows(units, tokenizer) == first, f"{name}: nondeterministic"
        total_windows += len(first)
        assert len(first) >= len(units), f"{name}: a unit produced no window"
        assert [window.ordinal for window in first] == list(range(len(first))), name
        for window in first:
            assert window.token_count <= 500, f"{name}: window exceeds 500 tokens"
            source = units[window.unit_ordinal]
            assert source.content[window.char_start : window.char_end] == window.content
            assert window.content in source.content
            encoded = tokenizer.tokenizer.encode("passage: " + window.content)
            assert len(encoded.ids) <= E5_INPUT_LIMIT, f"{name}: window exceeds E5 input"
            if source.page_number is not None:
                assert window.page_number == source.page_number
                assert window.paragraph_number is None
            else:
                assert window.paragraph_number == source.paragraph_number
                assert window.page_number is None
        by_unit: dict[int, list] = {}
        for window in first:
            by_unit.setdefault(window.unit_ordinal, []).append(window)
        for unit_ordinal, group in by_unit.items():
            if len(group) > 1:
                multi_window_units += 1
            spans = tokenizer.token_spans(units[unit_ordinal].content)
            for current, following in pairwise(group):
                assert following.token_start - current.token_start == 450, name
                assert current.token_end - following.token_start == 50, name
                assert (
                    spans[current.token_start + 450 : current.token_end]
                    == spans[following.token_start : following.token_start + 50]
                ), f"{name}: overlap tokens differ"

    assert multi_window_units >= 1, "no multi-window unit exercised overlap"
    pdf_windows = build_windows(pdf_units, tokenizer)
    assert [w.page_number for w in pdf_windows if w.unit_ordinal == 0] == [1]
    assert {w.page_number for w in pdf_windows if w.unit_ordinal == 1} == {3}
    assert [w.page_number for w in pdf_windows if w.unit_ordinal == 2] == [4]
    notes_windows = build_windows(notes_units, tokenizer)
    seen: dict[int, int] = {}
    for window in notes_windows:
        seen.setdefault(window.unit_ordinal, window.paragraph_number)
    assert [seen[index] for index in range(len(notes_units))] == [1, 2, 3, 4, 5, 6]

    sample = pdf_windows[0]
    assert stable_chunk_id(DOC, sample.ordinal, sample.content) == stable_chunk_id(
        DOC, sample.ordinal, sample.content
    )
    assert stable_chunk_id(DOC, sample.ordinal, sample.content) != stable_chunk_id(
        DOC, sample.ordinal, sample.content + "!"
    )
    print(
        "PASS: real-tokenizer windows verified "
        f"({total_windows} windows across pdf/notes/web; overlap 50; E5 input fits)."
    )


if __name__ == "__main__":
    main()
