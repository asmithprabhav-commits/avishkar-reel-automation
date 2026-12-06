"""Single local SQLite job store with versioned migrations.

Keep the DB on a local (non-synced) disk. Default location:
``%LOCALAPPDATA%\\reelgen\\reelgen.db`` on Windows, ``~/.local/share/reelgen`` elsewhere,
override with ``--store`` or ``REELGEN_STORE``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .models import now_iso

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE jobs (
        id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        out_dir TEXT NOT NULL,
        mode TEXT NOT NULL,
        source_json TEXT NOT NULL,
        source_digest TEXT NOT NULL,
        options_json TEXT NOT NULL DEFAULT '{}',
        current_revision INTEGER NOT NULL DEFAULT 1,
        state TEXT NOT NULL,
        cap_cents INTEGER NOT NULL DEFAULT 0,
        shot_cap_cents INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE revisions (
        job_id TEXT NOT NULL REFERENCES jobs(id),
        revision INTEGER NOT NULL,
        status TEXT NOT NULL,
        body_json TEXT NOT NULL,
        digest TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (job_id, revision)
    );
    CREATE TABLE plans (
        job_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        plan_json TEXT NOT NULL,
        digest TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (job_id, revision)
    );
    CREATE TABLE overrides (
        job_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        value_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (job_id, kind, target)
    );
    CREATE TABLE artifacts (
        digest TEXT PRIMARY KEY,
        path TEXT NOT NULL,
        kind TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE cache (
        key TEXT PRIMARY KEY,
        artifact_digest TEXT NOT NULL,
        kind TEXT NOT NULL,
        meta_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE attempts (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        cache_key TEXT NOT NULL,
        scope TEXT NOT NULL,
        provider TEXT NOT NULL,
        take INTEGER NOT NULL,
        state TEXT NOT NULL,
        task_id TEXT,
        reservation_id TEXT,
        error_class TEXT,
        error_detail TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (job_id, cache_key, take)
    );
    CREATE TABLE ledger (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        attempt_id TEXT,
        scope TEXT NOT NULL,
        stage TEXT NOT NULL,
        provider TEXT NOT NULL,
        estimate_cents INTEGER NOT NULL,
        settled_cents INTEGER,
        state TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE renders (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        kind TEXT NOT NULL,
        digest TEXT NOT NULL,
        video_path TEXT NOT NULL,
        srt_path TEXT NOT NULL,
        manifest_path TEXT NOT NULL,
        state_digest TEXT NOT NULL,
        current INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    );
    CREATE TABLE approvals (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        render_digest TEXT NOT NULL,
        reviewer TEXT NOT NULL,
        decision TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        checklist_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        revoked_at TEXT,
        revoked_reason TEXT
    );
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT,
        ts TEXT NOT NULL,
        kind TEXT NOT NULL,
        detail TEXT NOT NULL
    );
    """,
]


def default_store_path() -> Path:
    env = os.environ.get("REELGEN_STORE")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "reelgen" if base else Path.home() / ".local" / "share" / "reelgen"
    return root / "reelgen.db"


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_store_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.migrate()

    # ---------------------------------------------------------------- schema
    @property
    def schema_version(self) -> int:
        return int(self.db.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        v = self.schema_version
        if v > len(MIGRATIONS):
            raise RuntimeError(f"Job store {self.path} is schema v{v}; this reelgen understands v{len(MIGRATIONS)}. Upgrade reelgen.")
        for i in range(v, len(MIGRATIONS)):
            with self.tx():
                # executescript() would commit mid-transaction, so run statements one by one
                for stmt in [s.strip() for s in MIGRATIONS[i].split(";") if s.strip()]:
                    self.db.execute(stmt)
                self.db.execute(f"PRAGMA user_version={i + 1}")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE so budget checks and inserts are serialised across processes."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def close(self) -> None:
        self.db.close()

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def new_id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:12]}"

    def q(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        return self.db.execute(sql, args).fetchone()

    def event(self, job_id: str | None, kind: str, detail: str | dict) -> None:
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        from .config import redact

        self.db.execute(
            "INSERT INTO events(job_id, ts, kind, detail) VALUES (?,?,?,?)", (job_id, now_iso(), kind, redact(detail))
        )

    # ---------------------------------------------------------------- jobs
    def job(self, job_id: str) -> sqlite3.Row:
        row = self.one("SELECT * FROM jobs WHERE id=?", job_id)
        if row is None:
            # allow unique prefix
            rows = self.q("SELECT * FROM jobs WHERE id LIKE ?", job_id + "%")
            if len(rows) == 1:
                return rows[0]
            from .errors import ReelgenError

            raise ReelgenError(f"No job '{job_id}' in {self.path}.", hint="List jobs with: python -m reelgen inspect --all")
        return row

    def resolve_job(self, ref: str) -> sqlite3.Row:
        """A job may be referenced by ID or by its output directory."""
        p = Path(ref)
        if p.exists() and (p / "job.json").exists():
            ref = json.loads((p / "job.json").read_text(encoding="utf-8"))["job_id"]
        return self.job(ref)

    def set_override(self, job_id: str, kind: str, target: str, value: Any) -> None:
        self.db.execute(
            "INSERT INTO overrides(job_id, kind, target, value_json, created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(job_id, kind, target) DO UPDATE SET value_json=excluded.value_json, created_at=excluded.created_at",
            (job_id, kind, target, json.dumps(value, ensure_ascii=False), now_iso()),
        )

    def overrides(self, job_id: str, kind: str) -> dict[str, Any]:
        return {
            r["target"]: json.loads(r["value_json"])
            for r in self.q("SELECT target, value_json FROM overrides WHERE job_id=? AND kind=?", job_id, kind)
        }
