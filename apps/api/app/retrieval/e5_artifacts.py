"""Pinned multilingual E5 Small ONNX artifact records.

Source: ``intfloat/multilingual-e5-small`` at the pinned revision below. Only
``onnx/model.onnx``, ``tokenizer.json``, ``tokenizer_config.json``, and
``config.json`` are provisioned (see ``scripts/provision_e5_onnx.py``); the
470 MB weights stay in the git-ignored ``.onnx`` directory, never in Git.
CPU requirement: x86-64 with AVX2 for the prebuilt ONNX Runtime wheels.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from app.retrieval.errors import RetrievalError

REPO = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"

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
    return Path(__file__).resolve().parents[2] / ".onnx" / "e5-small"


def verify_artifacts(directory: Path | None = None) -> Path:
    """Verify pinned sizes and digests; return the directory or raise."""
    resolved = Path(directory) if directory is not None else artifacts_dir()
    for name, expected in EXPECTED_FILES.items():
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
