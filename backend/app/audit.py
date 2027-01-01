"""The audit log. Each row's hash covers the row before it, so changing an old row breaks the chain.

This shows accidental or careless edits. Someone who can rewrite the whole table could rebuild the
chain, so a real system would also copy the latest hash somewhere they cannot reach.
"""
import hashlib
import json
from datetime import UTC, datetime

from psycopg.types.json import Jsonb


def _hash(prev: str, at: datetime, actor: str, action: str, invoice_id, detail: dict) -> str:
    row = json.dumps([prev, at.astimezone(UTC).isoformat(), actor, action, invoice_id, detail],
                     sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(row.encode()).hexdigest()


def write(db, workspace_id, actor: str, action: str, invoice_id=None, **detail):
    write_many(db, workspace_id, [(actor, action, invoice_id, detail)])


def write_many(db, workspace_id, events: list[tuple]):
    """Call only while the workspace is locked, so two rows cannot follow the same row."""
    last = db.execute("SELECT hash FROM audit_log WHERE workspace_id = %s ORDER BY id DESC LIMIT 1",
                      (workspace_id,)).fetchone()
    prev, at, rows = last["hash"] if last else "start", datetime.now(UTC), []
    for actor, action, invoice_id, detail in events:
        new = _hash(prev, at, actor, action, invoice_id, detail)
        rows.append((workspace_id, invoice_id, at, actor, action, Jsonb(detail), prev, new))
        prev = new
    db.cursor().executemany("INSERT INTO audit_log (workspace_id, invoice_id, at, actor, action, detail, prev_hash, hash) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", rows)


def read(db, workspace_id) -> dict:
    rows = db.execute("SELECT * FROM audit_log WHERE workspace_id = %s ORDER BY id", (workspace_id,)).fetchall()
    prev, intact = "start", True
    for r in rows:
        expected = _hash(prev, r["at"], r["actor"], r["action"], r["invoice_id"], r["detail"])
        intact = intact and r["prev_hash"] == prev and r["hash"] == expected
        prev = r["hash"]
    keep = ("id", "at", "actor", "action", "invoice_id", "detail")
    return {"intact": intact, "rows": [{k: r[k] for k in keep} for r in reversed(rows)]}
