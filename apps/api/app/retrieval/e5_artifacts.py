"""Pinned multilingual E5 Small ONNX artifact records.

The full-precision model and tokenizer are pinned to intfloat. The Docker
deployment uses a pinned quantized export of the same model from Xenova.
Provisioned files stay in the ignored ``.onnx`` directory.
CPU requirement: x86-64 with AVX2 for the prebuilt ONNX Runtime wheels.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from app.retrieval.errors import RetrievalError

REPO = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
QUANTIZED_REPO = "Xenova/multilingual-e5-small"
QUANTIZED_REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
QUANTIZED_FILENAME = "model_quantized.onnx"

EXPECTED_FILES = {
    "model.onnx": {
        "bytes": 470268510,
        "sha256": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
    },
    "tokenizer.json": {
        "bytes": 17082730,
        "sha256": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    },
    "tokenizer_config.json": {
        "bytes": 443,
        "sha256": "a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b",
    },
    "config.json": {
        "bytes": 655,
        "sha256": "69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959",
    },
}

_MISSING_MESSAGE = (
    "Embedding weights are missing. Run the provision command from the repo root: "
    "uv run --directory apps/api python -m scripts.provision_e5_onnx"
)
_MISMATCH_MESSAGE = (
    "Embedding weights do not match the pinned revision. Re-run the provision command: "
    "uv run --directory apps/api python -m scripts.provision_e5_onnx"
)


def artifacts_dir() -> Path:
    """Return the weights directory, honoring the ``E5_ONNX_DIR`` override."""
    override = os.getenv("E5_ONNX_DIR")
    if override:
        return Path(override)
    folder = "e5-small-quantized" if model_filename() == QUANTIZED_FILENAME else "e5-small"
    return Path(__file__).resolve().parents[2] / ".onnx" / folder


def model_filename() -> str:
    return QUANTIZED_FILENAME if os.getenv("E5_ONNX_QUANTIZED") == "1" else "model.onnx"


def expected_files() -> dict:
    if model_filename() != QUANTIZED_FILENAME:
        return EXPECTED_FILES
    return {
        **{name: info for name, info in EXPECTED_FILES.items() if name != "model.onnx"},
        QUANTIZED_FILENAME: {
            "bytes": 118308185,
            "sha256": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
        },
    }


def verify_artifacts(directory: Path | None = None) -> Path:
    """Verify pinned sizes and digests; return the directory or raise."""
    resolved = Path(directory) if directory is not None else artifacts_dir()
    for name, expected in expected_files().items():
        path = resolved / name
        if not path.is_file():
            raise RetrievalError("model_unavailable", _MISSING_MESSAGE)
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        if path.stat().st_size != expected["bytes"] or digest.hexdigest() != expected["sha256"]:
            raise RetrievalError("model_unavailable", _MISMATCH_MESSAGE)
    return resolved
