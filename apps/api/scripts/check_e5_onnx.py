"""Opt-in smoke check using the actual pinned ONNX weights.

Verifies the graph contract (token states out, pooling applied once in
Python), exactly 384 finite normalized dimensions, nonzero pre-norm vectors,
batch order preservation, passage/query prefix behavior including Hindi, and
explicit bounds (no silent truncation). Prints prefix token costs and timing.

Needs provisioned artifacts. Run from the repo root::

    uv run --directory apps/api python -m scripts.check_e5_onnx
"""

import math
import time

from app.retrieval.e5_artifacts import (
    QUANTIZED_FILENAME,
    QUANTIZED_REVISION,
    REVISION,
    model_filename,
    verify_artifacts,
)
from app.retrieval.embeddings import MAX_QUERY_TOKENS, E5OnnxEncoder
from app.retrieval.errors import RetrievalError

PASSAGES = [
    "Photosynthesis converts light into chemical energy in chloroplasts.",
    "प्रकाश संश्लेषण में पौधे सूर्य के प्रकाश का उपयोग करते हैं।",
    "Mixed scripts stay intact: light plus प्रकाश in one sentence.",
]


def check_vector(vector, label):
    assert len(vector) == 384, f"{label}: expected 384 dims"
    assert all(math.isfinite(value) for value in vector), f"{label}: non-finite value"
    norm = math.sqrt(sum(value * value for value in vector))
    assert abs(norm - 1.0) < 1e-3, f"{label}: norm {norm} is not 1"


def cosine(left, right):
    return sum(a * b for a, b in zip(left, right, strict=True))


def main() -> None:
    directory = verify_artifacts()
    compact = model_filename() == QUANTIZED_FILENAME
    encoder = E5OnnxEncoder(directory=directory, batch_size=None if compact else 2)
    assert encoder.pooled_in_graph() is False, "expected token states from the graph"
    probe = encoder.tokenizer.encode("passage: x", add_special_tokens=True)
    base = encoder.tokenizer.encode("x", add_special_tokens=True)
    revision = QUANTIZED_REVISION if compact else REVISION
    print(f"revision: {revision[:12]}... pooled-in-graph: False")
    print(f"prefix cost: {len(probe.ids) - len(base.ids)} tokens; specials included in 512")

    started = time.monotonic()
    batched = encoder.embed_passages(PASSAGES)
    singles = [encoder.embed_passages([text])[0] for text in PASSAGES]
    elapsed = time.monotonic() - started
    for label, vector in zip(("en", "hi", "mixed"), batched, strict=True):
        check_vector(vector, f"passage/{label}")
    for batch_vector, single_vector in zip(batched, singles, strict=True):
        assert cosine(batch_vector, single_vector) > 1 - 1e-6, "batch changed results"

    english = encoder.embed_query("Where does photosynthesis happen?")
    hindi = encoder.embed_query("प्रकाश संश्लेषण कहाँ होता है?")
    check_vector(english, "query/en")
    check_vector(hindi, "query/hi")
    passage_form = encoder.embed_passages(["Where does photosynthesis happen?"])[0]
    assert cosine(english, passage_form) < 0.999, "prefix had no effect"

    for bad, code in (
        ("", "query_empty"),
        ("word " * (MAX_QUERY_TOKENS + 50), "query_too_long"),
    ):
        try:
            encoder.embed_query(bad)
        except RetrievalError as error:
            assert error.code == code, error.code
        else:
            raise AssertionError(f"query bound not enforced: {code}")
    try:
        encoder.embed_passages(["word " * 600])
    except RetrievalError as error:
        assert error.code == "text_too_long", error.code
    else:
        raise AssertionError("passage bound not enforced")

    print(f"encoded {len(PASSAGES)} passages + 3 queries in {elapsed:.1f}s")
    print("PASS: real ONNX E5 weights verified (384 dims, normalized, bounded).")


if __name__ == "__main__":
    main()
