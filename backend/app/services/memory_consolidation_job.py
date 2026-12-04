"""A user-started, resumable pass over the local memory store."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from app.services.memory_consolidation import MemoryConsolidation, source_changed_sql
from app.services.memory_temporal_store import due_rows


class JobConflict(ValueError):
    pass


def _has_pending_suggestion(db, now):
    # Both probes can seek the expiry index, including when many old pending
    # suggestions belong to sources whose retention times have already passed.
    return db.execute(
        """SELECT EXISTS (SELECT 1 FROM consolidation_proposals INDEXED BY memory_pending_suggestion_expiry
                WHERE status='pending' AND expires_at IS NULL LIMIT 1)
           OR EXISTS (SELECT 1 FROM consolidation_proposals INDEXED BY memory_pending_suggestion_expiry
                WHERE status='pending' AND expires_at>? LIMIT 1)""",
        (now,),
    ).fetchone()[0]


class MemoryConsolidationJob:
    batch_size = 32
    batch_budget = 128

    def __init__(self, path: Path, ledger=None):
        self.path = path
        self.engine = MemoryConsolidation(path)
        self.ledger = ledger
        with self._transaction() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS memory_review_jobs (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL,
                    cursor TEXT NOT NULL DEFAULT '', scanned INTEGER NOT NULL DEFAULT 0,
                    proposed INTEGER NOT NULL DEFAULT 0, pass_number INTEGER NOT NULL DEFAULT 1,
                    eligible INTEGER NOT NULL DEFAULT 0,
                    remaining INTEGER NOT NULL, started_at REAL NOT NULL, updated_at REAL NOT NULL,
                    receipt_due INTEGER NOT NULL DEFAULT 1, resume_state TEXT NOT NULL DEFAULT 'running'
                )"""
            )
            columns = {
                col["name"]
                for col in db.execute("PRAGMA table_info(memory_review_jobs)")
            }
            if "resume_state" not in columns:
                db.execute(
                    "ALTER TABLE memory_review_jobs ADD COLUMN resume_state TEXT NOT NULL DEFAULT 'running'"
                )
            if "eligible" not in columns:
                db.execute(
                    "ALTER TABLE memory_review_jobs ADD COLUMN eligible INTEGER NOT NULL DEFAULT 0"
                )
            if "origin" not in columns:
                db.execute(
                    "ALTER TABLE memory_review_jobs ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'"
                )
            if "sources_changed" not in columns:
                db.execute(
                    "ALTER TABLE memory_review_jobs ADD COLUMN sources_changed INTEGER NOT NULL DEFAULT 0"
                )
            db.execute(
                """CREATE INDEX IF NOT EXISTS memory_pending_suggestion_expiry
                       ON consolidation_proposals(expires_at) WHERE status='pending'"""
            )
            db.execute(
                """CREATE INDEX IF NOT EXISTS memory_pending_receipts
                       ON memory_review_jobs(receipt_due) WHERE receipt_due=1"""
            )
            mark_dirty = """UPDATE memory_review_jobs SET sources_changed=1
                WHERE rowid=(SELECT MAX(rowid) FROM memory_review_jobs) AND sources_changed=0
                AND state IN ('running','awaiting_review','paused','budget_reached','error');"""
            for name, operation in (
                ("added", "INSERT"),
                ("removed", "DELETE"),
                ("edited", "UPDATE OF key,payload"),
            ):
                condition = (
                    f"WHEN {source_changed_sql(include_wording_date=True)}"
                    if name == "edited"
                    else ""
                )
                db.execute(
                    f"""CREATE TRIGGER IF NOT EXISTS memory_job_source_{name} AFTER {operation}
                           ON memories {condition} BEGIN {mark_dirty} END"""
                )

    @staticmethod
    def needs_tick(path, *, publish_receipts):
        """An idle installation only needs a read, including on process restart."""
        if not path.is_file():
            return False
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            installed = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_review_jobs'"
            ).fetchone()
            if installed is None:
                return False
            current = MemoryConsolidationJob._latest(db)
            if current is None:
                return False
            state = current["state"]
            if state == "running":
                return True
            now = time.time()
            if state == "awaiting_review":
                # Open an older active job through the normal migration path once.
                if (
                    "sources_changed" not in current.keys()
                    or current["sources_changed"]
                    or not db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='memory_pending_suggestion_expiry'"
                    ).fetchone()
                ):
                    return True
                if not _has_pending_suggestion(db, now):
                    return True
            if (
                state in {"complete", "awaiting_review"}
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name='temporal_review_dates'"
                ).fetchone()
                and due_rows(db, now, 1)
            ):
                return True
            return bool(
                publish_receipts
                and db.execute(
                    "SELECT 1 FROM memory_review_jobs WHERE receipt_due=1 LIMIT 1"
                ).fetchone()
            )

    @contextmanager
    def _transaction(self, *, write=True):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _latest(db):
        return db.execute(
            "SELECT * FROM memory_review_jobs ORDER BY rowid DESC LIMIT 1"
        ).fetchone()

    @staticmethod
    def _public(row):
        if row is None:
            return {"state": "idle"}
        return {
            key: row[key]
            for key in (
                "id",
                "state",
                "scanned",
                "eligible",
                "proposed",
                "pass_number",
                "started_at",
                "updated_at",
                "origin",
            )
        }

    def status(self):
        with self._transaction(write=False) as db:
            return self._public(self._latest(db))

    @classmethod
    def console_record(cls, path):
        """Read the most recent check without initializing a store on console open."""
        if path is None or not path.is_file():
            return None
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            db.row_factory = sqlite3.Row
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_review_jobs'"
            ).fetchone()
            row = cls._latest(db) if table else None
        if row is None:
            return None
        return {
            "id": f"task:memory-consolidation-{row['id']}",
            "label": "Memory consolidation",
            "status": row["state"],
            "summary": (
                "A reviewed memory relationship is due for reassessment."
                if "origin" in row.keys()
                and row["origin"] == "review_date"
                and row["state"] == "awaiting_review"
                else f"{row['scanned']} source checks. {row['proposed']} suggestions prepared."
            ),
            "updated_at": row["updated_at"],
            "provenance": {
                "kind": "memory_consolidation",
                "task_id": row["id"],
                "state": row["state"],
            },
            "controls": {"available": [], "modes": {}},
            "events": [],
        }

    def start(self):
        with self._transaction() as db:
            current = self._latest(db)
            if current is None or current["state"] == "complete":
                now = time.time()
                db.execute(
                    """INSERT INTO memory_review_jobs
                    (id, state, remaining, started_at, updated_at) VALUES (?, 'running', ?, ?, ?)""",
                    (str(uuid4()), self.batch_budget, now, now),
                )
            return self._public(self._latest(db))

    def control(self, job_id, action):
        with self._transaction() as db:
            row = self._latest(db)
            if row is None or row["id"] != job_id:
                raise JobConflict(
                    "This check is no longer current. Refresh to see the latest check."
                )
            state = row["state"]
            if action == "pause" and state in {"running", "awaiting_review"}:
                db.execute(
                    "UPDATE memory_review_jobs SET resume_state=state,state='paused', updated_at=?, receipt_due=1 WHERE id=?",
                    (time.time(), job_id),
                )
            elif action == "resume" and state in {"paused", "budget_reached", "error"}:
                db.execute(
                    """UPDATE memory_review_jobs SET state=?, remaining=?,
                       updated_at=?, receipt_due=1 WHERE id=?""",
                    (
                        row["resume_state"] if state == "paused" else "running",
                        self.batch_budget,
                        time.time(),
                        job_id,
                    ),
                )
            elif (action, state) not in {("resume", "running"), ("pause", "paused")}:
                raise JobConflict("That action is unavailable in the current state.")
            return self._public(self._latest(db))

    def step(self):
        """Commit proposals and the next cursor together, including after restart."""
        with self._transaction() as db:
            row = self._latest(db)
            if row is None or row["state"] not in {
                "running",
                "awaiting_review",
                "complete",
            }:
                return False
            if row["state"] in {"complete", "awaiting_review"}:
                now = time.time()
                due = self.engine.release_due(db, now, self.batch_size)
                if row["state"] == "complete":
                    if due:
                        db.execute(
                            """INSERT INTO memory_review_jobs
                               (id,state,origin,proposed,remaining,started_at,updated_at)
                               VALUES(?,'awaiting_review','review_date',?,?,?,?)""",
                            (str(uuid4()), due, self.batch_budget, now, now),
                        )
                    return False
                if due:
                    db.execute(
                        "UPDATE memory_review_jobs SET proposed=proposed+?,updated_at=?,receipt_due=1 WHERE id=?",
                        (due, now, row["id"]),
                    )
            if row["state"] == "awaiting_review":
                if not row["sources_changed"] and _has_pending_suggestion(
                    db, time.time()
                ):
                    return False
                db.execute(
                    """UPDATE memory_review_jobs SET state='running', cursor='', sources_changed=0,
                       pass_number=pass_number+1, updated_at=?, receipt_due=1 WHERE id=?""",
                    (time.time(), row["id"]),
                )
                return True

            if row["remaining"] <= 0:
                db.execute(
                    "UPDATE memory_review_jobs SET state='budget_reached', updated_at=?, receipt_due=1 WHERE id=?",
                    (time.time(), row["id"]),
                )
                return False
            # On failure roll back partial proposals before recording a retryable stop.
            db.execute("SAVEPOINT scan")
            try:
                batch = self.engine.scan_batch(
                    cursor="" if row["sources_changed"] else row["cursor"],
                    limit=self.batch_size,
                    connection=db,
                )
            except (sqlite3.OperationalError, sqlite3.DatabaseError):
                db.execute("ROLLBACK TO scan")
                raise
            except Exception:
                db.execute("ROLLBACK TO scan")
                db.execute(
                    "UPDATE memory_review_jobs SET state='error', updated_at=?, receipt_due=1 WHERE id=?",
                    (time.time(), row["id"]),
                )
                return False
            state = "running"
            if batch["done"]:
                state = "awaiting_review" if batch["pending"] else "complete"
            db.execute(
                """UPDATE memory_review_jobs SET state=?, cursor=?, scanned=scanned+?, eligible=eligible+?,
                   proposed=proposed+?, remaining=remaining-1, pass_number=pass_number+?,
                   sources_changed=0, updated_at=?, receipt_due=1 WHERE id=?""",
                (
                    state,
                    batch["next_cursor"] or "",
                    batch["scanned"],
                    batch["eligible"],
                    batch["created"],
                    int(bool(row["sources_changed"] and row["cursor"])),
                    time.time(),
                    row["id"],
                ),
            )
            return state == "running"

    def publish_receipts(self):
        """Reconcile the metadata-only Activity view from committed checkpoints."""
        if self.ledger is None:
            return
        with self._transaction() as db:
            rows = db.execute(
                "SELECT * FROM memory_review_jobs WHERE receipt_due=1 ORDER BY rowid LIMIT 8"
            ).fetchall()
            for row in rows:
                state = row["state"]
                self.ledger.upsert(
                    {
                        "id": f"memory-review-{row['id']}",
                        "source": "memory",
                        "job_id": row["id"],
                        "run_id": row["id"],
                        "event_title": "Memory consolidation",
                        "action_name": "Memory consolidation",
                        "status": state,
                        "phase": state,
                        "started_at": row["started_at"],
                        "finished_at": row["updated_at"]
                        if state == "complete"
                        else None,
                        "summary": f"{row['eligible']} eligible of {row['scanned']} source checks. {row['proposed']} suggestions prepared.",
                        "ownership": {
                            "owner_kind": "manual"
                            if row["origin"] == "manual"
                            else "review_date"
                        },
                    }
                )
                db.execute(
                    "UPDATE memory_review_jobs SET receipt_due=0 WHERE id=?",
                    (row["id"],),
                )
