"""Offline TestEncoder behavior: deterministic hashed lexical vectors."""

import math
from types import SimpleNamespace

import numpy as np
import onnxruntime as ort
import pytest

from app import tutor
from app.contracts import Document
from app.ocr import PagePlan
from app.retrieval import embeddings as emb_mod
from app.retrieval import tokenizer as tok_mod
from app.retrieval.e5_artifacts import QUANTIZED_FILENAME
from app.retrieval.embeddings import (
    MAX_QUERY_TOKENS,
    E5OnnxEncoder,
    TestEncoder,
    _load_session,
)
from app.retrieval.errors import RetrievalError


def norm(vector):
    return math.sqrt(sum(value * value for value in vector))


def cosine(left, right):
    return sum(a * b for a, b in zip(left, right, strict=True))


def test_vectors_are_384_finite_and_normalized():
    vectors = TestEncoder().embed_passages(["Photosynthesis converts light.", "Second passage here."])
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == 384
        assert all(math.isfinite(value) for value in vector)
        assert norm(vector) == pytest.approx(1.0)


def test_encoder_is_deterministic_and_order_preserving():
    texts = ["alpha beta", "gamma delta epsilon"]
    assert TestEncoder().embed_passages(texts) == TestEncoder().embed_passages(texts)
    assert TestEncoder().embed_query("alpha beta") != TestEncoder().embed_query("gamma delta")


def test_similar_text_scores_above_unrelated_text():
    encoder = TestEncoder()
    query = encoder.embed_query("photosynthesis converts light energy")
    close = encoder.embed_query("photosynthesis converts light energy in plants")
    far = encoder.embed_query("quantum banana zebra xylophone quarry")
    assert cosine(query, close) > cosine(query, far)


def test_empty_and_overlong_inputs_fail_clearly():
    encoder = TestEncoder()
    with pytest.raises(RetrievalError) as error:
        encoder.embed_passages(["   "])
    assert error.value.code == "chunk_empty"
    with pytest.raises(RetrievalError) as error:
        encoder.embed_query("  ")
    assert error.value.code == "query_empty"
    with pytest.raises(RetrievalError) as error:
        encoder.embed_query("word " * (MAX_QUERY_TOKENS + 1))
    assert error.value.code == "query_too_long"


def test_quantized_session_disables_prepacking_and_evicts_tokenizers(monkeypatch, tmp_path):
    captured: dict[str, object] = {}
    released = {"tok": 0}
    tok_mod._tokenizers["dummy"] = object()  # type: ignore[assignment]
    monkeypatch.setattr(tok_mod, "release_tokenizers", lambda: released.__setitem__("tok", released["tok"] + 1) or tok_mod._tokenizers.clear())
    monkeypatch.setattr(emb_mod, "release_tokenizers", tok_mod.release_tokenizers)

    class FakeSession:
        pass

    def fake_ort_session(path, *, sess_options, providers):
        captured["path"] = path
        captured["options"] = sess_options
        captured["providers"] = providers
        return FakeSession()

    monkeypatch.setattr(emb_mod.ort, "InferenceSession", fake_ort_session)
    emb_mod._sessions.clear()
    try:
        model_path = tmp_path / QUANTIZED_FILENAME
        _ = _load_session(model_path)
    finally:
        emb_mod._sessions.clear()
        tok_mod._tokenizers.clear()

    opts = captured["options"]
    assert released["tok"] == 1
    assert opts.enable_cpu_mem_arena is False
    assert opts.enable_mem_pattern is False
    assert opts.graph_optimization_level == ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    assert opts.get_session_config_entry("session.disable_prepacking") == "1"


def test_quantized_encode_alternates_tokenizer_and_onnx_session(monkeypatch, tmp_path):
    events: list[str] = []
    monkeypatch.setenv("E5_ONNX_QUANTIZED", "1")
    monkeypatch.setattr(emb_mod, "verify_artifacts", lambda _d=None: tmp_path)

    class FakeTok:
        def encode(self, _text, add_special_tokens=True):
            events.append("tokenize")
            return SimpleNamespace(ids=[0, 10, 2])

    class FakeSess:
        def get_outputs(self):
            return [SimpleNamespace(shape=[None, None, 384])]

        def get_inputs(self):
            return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask"), SimpleNamespace(name="token_type_ids")]

        def run(self, _out, feeds):
            events.append("ort_run")
            b, w = feeds["input_ids"].shape
            return [np.ones((b, w, 384), dtype=np.float32)]

    monkeypatch.setattr(emb_mod, "_load_tokenizer", lambda _p: FakeTok())
    monkeypatch.setattr(emb_mod, "_load_session", lambda _p: FakeSess())
    monkeypatch.setattr(emb_mod, "release_sessions", lambda: events.append("release_sessions"))
    monkeypatch.setattr(emb_mod, "release_tokenizers", lambda: events.append("release_tokenizers"))
    monkeypatch.setattr(emb_mod, "trim_heap", lambda: events.append("trim_heap"))

    enc = E5OnnxEncoder(directory=tmp_path, batch_size=1)
    vecs = enc.embed_passages(["hello", "world"])
    assert len(vecs) == 2
    assert events[:6] == [
        "release_sessions",
        "tokenize",
        "tokenize",
        "release_tokenizers",
        "ort_run",
        "ort_run",
    ]
    assert events[-1] == "trim_heap"


def test_prepare_pdf_source_does_not_reparse_text_pdf_twice(monkeypatch):
    calls = {"plan": 0}

    def fake_plan(_source):
        calls["plan"] += 1
        return [PagePlan(page_number=1, kind="text", text="A" * 80)]

    monkeypatch.setattr(tutor, "plan_pdf_pages", fake_plan)
    doc = Document(
        id="00000000-0000-0000-0000-000000000001",
        title="Sample",
        kind="pdf",
        status="pending",
        created_at="2026-12-13T00:00:00Z",
    )
    result = tutor._prepare_pdf_source(None, "k", "m", doc.id, doc, b"%PDF-1.4")  # type: ignore[arg-type]
    assert calls["plan"] == 1
    assert result is not None
    assert len(result.chunks) == 1
    assert result.chunks[0].page_number == 1
