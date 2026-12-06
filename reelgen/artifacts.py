"""Content-addressed artifacts, atomic writes and dependency-keyed cache."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .models import now_iso, stable_digest
from .store import Store


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: str | Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def atomic_write_text(path: str | Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: str | Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def atomic_copy(src: str | Path, dst: str | Path) -> None:
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".tmp-", suffix=dst.suffix)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ArtifactStore:
    """Objects live under ``<store dir>/objects`` keyed by their SHA-256."""

    def __init__(self, store: Store):
        self.store = store
        self.root = store.path.parent / "objects"
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, digest: str) -> Path | None:
        row = self.store.one("SELECT path FROM artifacts WHERE digest=?", digest)
        return Path(row["path"]) if row else None

    def put_file(self, src: str | Path, kind: str) -> str:
        src = Path(src)
        digest = sha256_file(src)
        dst = self.root / digest[:2] / f"{digest}{src.suffix.lower()}"
        if not dst.exists() or sha256_file(dst) != digest:
            atomic_copy(src, dst)
        self.store.db.execute(
            "INSERT OR REPLACE INTO artifacts(digest, path, kind, bytes, created_at) VALUES (?,?,?,?,?)",
            (digest, str(dst), kind, dst.stat().st_size, now_iso()),
        )
        return digest

    def put_bytes(self, data: bytes, suffix: str, kind: str) -> str:
        digest = hashlib.sha256(data).hexdigest()
        dst = self.root / digest[:2] / f"{digest}{suffix}"
        if not dst.exists() or sha256_file(dst) != digest:
            atomic_write_bytes(dst, data)
        self.store.db.execute(
            "INSERT OR REPLACE INTO artifacts(digest, path, kind, bytes, created_at) VALUES (?,?,?,?,?)",
            (digest, str(dst), kind, len(data), now_iso()),
        )
        return digest

    def verified(self, digest: str) -> Path | None:
        """Return the path only if the file exists and still hashes to ``digest``."""
        p = self.path_for(digest)
        if p is None or not p.exists():
            return None
        if sha256_file(p) != digest:
            return None
        return p

    def require(self, digest: str) -> Path:
        p = self.verified(digest)
        if p is None:
            from .errors import RenderError

            raise RenderError(f"Artifact {digest[:12]} is missing or corrupted.", hint="Re-run the stage; it will regenerate.")
        return p

    # ------------------------------------------------------------- dependency cache
    @staticmethod
    def key(kind: str, deps: dict[str, Any]) -> str:
        return f"{kind}:{stable_digest(deps)}"

    def cache_get(self, key: str) -> tuple[str, dict] | None:
        row = self.store.one("SELECT artifact_digest, meta_json FROM cache WHERE key=?", key)
        if row is None:
            return None
        if self.verified(row["artifact_digest"]) is None:
            return None
        return row["artifact_digest"], json.loads(row["meta_json"])

    def cache_put(self, key: str, digest: str, kind: str, meta: dict | None = None) -> None:
        self.store.db.execute(
            "INSERT OR REPLACE INTO cache(key, artifact_digest, kind, meta_json, created_at) VALUES (?,?,?,?,?)",
            (key, digest, kind, json.dumps(meta or {}, ensure_ascii=False), now_iso()),
        )
