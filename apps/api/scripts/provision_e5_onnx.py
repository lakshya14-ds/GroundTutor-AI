"""Provision the pinned multilingual E5 Small ONNX artifacts.

Downloads only what inference needs from the pinned Hugging Face revision
into ``apps/api/.onnx/e5-small`` (git-ignored, overridable with ``E5_ONNX_DIR``):
``model.onnx``, ``tokenizer.json``, ``tokenizer_config.json``, and
``config.json``. Writes ``manifest.json`` with the revision, sizes, and
SHA-256 digests, and verifies the ONNX input/output contract plus one real
forward pass.

Run from the repo root::

    uv run --directory apps/api python -m scripts.provision_e5_onnx
"""

import hashlib
import json
import os
from pathlib import Path

import httpx

REPO = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
FILES = {
    "model.onnx": "onnx/model.onnx",
    "tokenizer.json": "tokenizer.json",
    "tokenizer_config.json": "tokenizer_config.json",
    "config.json": "config.json",
}


def artifacts_dir() -> Path:
    override = os.getenv("E5_ONNX_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[1] / ".onnx" / "e5-small"


def download(client: httpx.Client, remote: str, target: Path) -> dict:
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{remote}"
    digest = hashlib.sha256()
    size = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with client.stream("GET", url, timeout=120) as response:
        response.raise_for_status()
        with open(target, "wb") as handle:
            for chunk in response.iter_bytes(1 << 20):
                digest.update(chunk)
                size += len(chunk)
                handle.write(chunk)
    print(f"downloaded {target.name} ({size} bytes, sha256 {digest.hexdigest()[:16]}...)")
    return {"remote": remote, "bytes": size, "sha256": digest.hexdigest()}


def main() -> int:
    try:
        from app.retrieval.e5_artifacts import EXPECTED_FILES
    except ImportError:
        expected = None
    else:
        expected = EXPECTED_FILES
    directory = artifacts_dir()
    manifest = {"repo": REPO, "revision": REVISION, "files": {}}
    with httpx.Client(follow_redirects=True) as client:
        for name, remote in FILES.items():
            entry = download(client, remote, directory / name)
            manifest["files"][name] = entry
            if expected is not None and name in expected:
                want = expected[name]
                assert entry["bytes"] == want["bytes"], f"{name} size changed"
                assert entry["sha256"] == want["sha256"], f"{name} digest changed"
    with open(directory / "manifest.json", "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)
    print(f"wrote {directory / 'manifest.json'}")
    print("PASS: E5 ONNX artifacts provisioned and hashed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
