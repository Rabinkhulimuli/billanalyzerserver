"""Hashing helpers (SHA-256 for files, SHA-1 for fingerprints)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha1_of(*parts: Any) -> str:
    """Deterministic SHA-1 over stringified parts.

    ``None`` is encoded distinctly from an empty string so fingerprints remain
    stable and unambiguous.
    """
    payload = "\x1f".join("∅" if part is None else str(part) for part in parts)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()
