"""Provision the pinned multilingual E5 Small ONNX artifacts.

Downloads the selected pinned ONNX model and tokenizer assets. Records their
sources, sizes, and checksums in the ignored artifact directory.

Run from the repo root::

    uv run --directory apps/api python -m scripts.provision_e5_onnx
"""

import hashlib
import json
from pathlib import Path

import httpx

from app.retrieval.e5_artifacts import (
    QUANTIZED_FILENAME,
    QUANTIZED_REPO,
    QUANTIZED_REVISION,
    REPO,
    REVISION,
    artifacts_dir,
    expected_files,
    model_filename,
)


def download(client: httpx.Client, repo: str, revision: str, remote: str, target: Path) -> dict:
    url = f"https://huggingface.co/{repo}/resolve/{revision}/{remote}"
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
    return {"repo": repo, "revision": revision, "remote": remote, "bytes": size, "sha256": digest.hexdigest()}


def main() -> int:
    directory = artifacts_dir()
    manifest = {"files": {}}
    with httpx.Client(follow_redirects=True) as client:
        for name, expected in expected_files().items():
            remote = f"onnx/{name}" if name == model_filename() else name
            repo, revision = (QUANTIZED_REPO, QUANTIZED_REVISION) if name == QUANTIZED_FILENAME else (REPO, REVISION)
            entry = download(client, repo, revision, remote, directory / name)
            manifest["files"][name] = entry
            assert entry["bytes"] == expected["bytes"], f"{name} size changed"
            assert entry["sha256"] == expected["sha256"], f"{name} digest changed"
    with open(directory / "manifest.json", "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)
    print(f"wrote {directory / 'manifest.json'}")
    print("PASS: E5 ONNX artifacts provisioned and hashed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
