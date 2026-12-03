"""SQLite catalog plus immutable raw store: what exists, when it was public, where its bytes are."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import sqlite3
from pathlib import Path
from typing import NamedTuple

from .timeutil import UTC

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw(sha TEXT PRIMARY KEY, path TEXT NOT NULL, url TEXT NOT NULL,
  fetched_at TEXT NOT NULL, bytes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS fetches(sha TEXT NOT NULL, url TEXT NOT NULL, fetched_at TEXT NOT NULL,
  PRIMARY KEY(sha, url, fetched_at));
CREATE TABLE IF NOT EXISTS docs(doc_id INTEGER PRIMARY KEY, emil_id TEXT NOT NULL, name TEXT NOT NULL,
  posted_at TEXT NOT NULL, published_at TEXT, sha TEXT, member TEXT, fetched_at TEXT, part TEXT);
CREATE INDEX IF NOT EXISTS docs_emil ON docs(emil_id, posted_at);
"""


class Doc(NamedTuple):
    """A catalogued document."""

    doc_id: int
    emil_id: str
    name: str
    posted_at: str
    published_at: str | None
    sha: str | None
    member: str | None
    fetched_at: str | None


class ImmutableError(RuntimeError):
    """An attempt was made to change something that must never change."""


def iso(t: dt.datetime) -> str:
    """Canonical sortable UTC text."""
    if t.tzinfo is None:
        raise ValueError("naive datetime")
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


class Catalog:
    """Raw bytes and document metadata."""

    COLS = "doc_id,emil_id,name,posted_at,published_at,sha,member,fetched_at"

    def __init__(self, data_dir: Path) -> None:
        self.root = data_dir
        (data_dir / "raw").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(data_dir / "catalog.sqlite", timeout=60)
        self.db.executescript(SCHEMA)

    def put_raw(self, group: str, body: bytes, url: str, fetched_at: dt.datetime, suffix: str) -> str:
        """Store bytes content-addressed; identical bytes are stored once, fetches are all logged."""
        sha = hashlib.sha256(body).hexdigest()
        rel = f"raw/{group}/{fetched_at:%Y-%m}/{sha}{suffix}"
        with self.db:
            if not self.db.execute("SELECT 1 FROM raw WHERE sha=?", (sha,)).fetchone():
                p = self.root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(p.suffix + ".tmp")
                tmp.write_bytes(body)
                os.replace(tmp, p)
                p.chmod(0o444)
                self.db.execute(
                    "INSERT INTO raw VALUES(?,?,?,?,?)", (sha, rel, url, iso(fetched_at), len(body))
                )
            self.db.execute("INSERT OR IGNORE INTO fetches VALUES(?,?,?)", (sha, url, iso(fetched_at)))
        return sha

    def read_raw(self, sha: str) -> bytes:
        """Read stored bytes and verify their hash."""
        row = self.db.execute("SELECT path FROM raw WHERE sha=?", (sha,)).fetchone()
        body = (self.root / str(row[0])).read_bytes()
        if hashlib.sha256(body).hexdigest() != sha:
            raise ImmutableError(f"raw object changed on disk: {row[0]}")
        return body

    def add_docs(self, rows: list[tuple[int, str, str, dt.datetime]]) -> int:
        """Register listed documents; a changed post time for a known document is an error."""
        new = 0
        with self.db:
            for doc_id, emil, name, posted in rows:
                old = self.db.execute("SELECT posted_at FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
                if old is None:
                    self.db.execute(
                        "INSERT INTO docs(doc_id,emil_id,name,posted_at) VALUES(?,?,?,?)",
                        (doc_id, emil, name, iso(posted)),
                    )
                    new += 1
                elif old[0] != iso(posted):
                    raise ImmutableError(f"doc {doc_id} post time changed: {old[0]} -> {iso(posted)}")
        return new

    def assign_availability(self, max_lift_hours: float) -> int:
        """Set published_at for new documents; returns how many were lifted above their post time.

        ERCOT document ids are issued as files are loaded, so a document cannot have been public
        before one with a lower id. Where a file's stated post time is earlier than that of a
        lower id, the later time is used. Once set, published_at never changes.
        """
        lifted = 0
        high = ""
        limit = dt.timedelta(hours=max_lift_hours)
        with self.db:
            rows = self.db.execute(
                "SELECT doc_id,posted_at,published_at FROM docs ORDER BY doc_id"
            ).fetchall()
            for doc_id, posted, published in rows:
                eff = max(high, posted)
                if published is None:
                    if dt.datetime.fromisoformat(eff) - dt.datetime.fromisoformat(posted) > limit:
                        raise ImmutableError(f"implausible availability lift for doc {doc_id}")
                    lifted += eff != posted
                    self.db.execute("UPDATE docs SET published_at=? WHERE doc_id=?", (eff, doc_id))
                high = eff
        return lifted

    def unfetched(self, emil_id: str) -> list[Doc]:
        """Documents listed but not yet downloaded."""
        return self._docs("emil_id=? AND sha IS NULL", emil_id)

    def unnormalised(self, emil_id: str) -> list[Doc]:
        """Documents downloaded but not yet normalised."""
        return self._docs(
            "emil_id=? AND sha IS NOT NULL AND published_at IS NOT NULL AND part IS NULL", emil_id
        )

    def _docs(self, where: str, *args: object) -> list[Doc]:
        q = f"SELECT {self.COLS} FROM docs WHERE {where} ORDER BY doc_id"
        return [Doc(*r) for r in self.db.execute(q, args)]

    def mark_fetched(self, members: dict[int, str], sha: str, at: dt.datetime) -> None:
        """Record where each document's bytes live."""
        with self.db:
            self.db.executemany(
                "UPDATE docs SET sha=?, member=?, fetched_at=? WHERE doc_id=? AND sha IS NULL",
                [(sha, m, iso(at), d) for d, m in members.items()],
            )

    def mark_normalised(self, doc_ids: list[int], part: str) -> None:
        """Record that documents are in the vintage store."""
        with self.db:
            self.db.executemany("UPDATE docs SET part=? WHERE doc_id=?", [(part, d) for d in doc_ids])

    def reset_normalised(self, emil_ids: list[str]) -> None:
        """Forget normalisation of products so they are rebuilt from raw; publish times are kept."""
        with self.db:
            self.db.executemany("UPDATE docs SET part=NULL WHERE emil_id=?", [(e,) for e in emil_ids])

    def last_posted(self, emil_id: str) -> str | None:
        """Newest known post time for a product."""
        r = self.db.execute("SELECT max(posted_at) FROM docs WHERE emil_id=?", (emil_id,)).fetchone()
        return r[0] if r else None
