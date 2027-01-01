"""Loads the made-up suppliers and orders, and fills each new visitor's workspace."""
import json
from functools import lru_cache

from . import config, workflow

MIME = {".pdf": "application/pdf", ".jpg": "image/jpeg"}


@lru_cache
def samples() -> list[dict]:
    return json.loads((config.SAMPLES / "index.json").read_text())


def sample_file(name: str) -> tuple[bytes, str]:
    if name not in {s["file"] for s in samples()}:
        raise workflow.NotFound("Sample not found.")
    path = config.SAMPLES / name
    return path.read_bytes(), MIME[path.suffix]


def load_reference(db):
    data = json.loads((config.ROOT / "data" / "reference.json").read_text())
    cursor = db.cursor()
    cursor.executemany("INSERT INTO suppliers VALUES (%(id)s, %(name)s, %(gstin)s, %(bank_account)s, %(email)s) "
                       "ON CONFLICT DO NOTHING", data["suppliers"])
    cursor.executemany("INSERT INTO purchase_orders VALUES (%(number)s, %(supplier_id)s, %(ordered_on)s, %(approved_by)s) "
                       "ON CONFLICT DO NOTHING", data["orders"])
    cursor.executemany("INSERT INTO po_lines VALUES (%(number)s, %(item_code)s, %(description)s, %(quantity)s, "
                       "%(unit_price)s, %(gst_rate)s, %(received)s) ON CONFLICT DO NOTHING",
                       [{**line, "number": o["number"]} for o in data["orders"] for line in o["lines"]])


def new_workspace(db):
    """Old workspaces are removed here, so no separate clean-up job is needed."""
    db.execute("SELECT pg_advisory_xact_lock(2)")
    db.execute("DELETE FROM workspaces WHERE created_at < now() - make_interval(hours => %s)", (config.WORKSPACE_HOURS,))
    db.execute("DELETE FROM upload_events WHERE at < now() - interval '2 days'")
    recent = db.execute("SELECT count(*) AS n FROM workspaces WHERE created_at > now() - interval '1 hour'").fetchone()["n"]
    if recent >= config.WORKSPACES_PER_HOUR:
        raise workflow.NotAllowed("The demo is very busy right now. Please try again in an hour.")
    workspace_id = db.execute("INSERT INTO workspaces DEFAULT VALUES RETURNING id").fetchone()["id"]
    workflow.lock(db, workspace_id)
    workflow.add_samples(db, workspace_id, [{**s, "mime": MIME["." + s["file"].split(".")[-1]]} for s in samples() if s["queue"]])
    return workspace_id
