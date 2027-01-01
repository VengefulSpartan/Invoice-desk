"""Everything that changes an invoice. Each function runs inside one database transaction.

    reading -> review -> ready -> approved -> exported
       \\-> failed  \\-> waiting (for the supplier)      rejected can follow review, ready or waiting

The workspace row is locked first, so two clicks at the same moment are handled one after the other.
"""
from decimal import Decimal

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from . import audit, config
from .checks import Known, match_line, run_checks
from .models import HEADER_FIELDS, Invoice, Line

OPEN = ("review", "ready", "waiting")
ROLES = {"clerk": "Clerk", "manager": "Manager"}


class NotFound(LookupError):
    pass


class NotAllowed(ValueError):
    """The message is safe to show to the user."""


def lock(db, workspace_id):
    if not db.execute("SELECT 1 FROM workspaces WHERE id = %s FOR UPDATE", (workspace_id,)).fetchone():
        raise NotFound("This demo workspace has expired.")


def get(db, workspace_id, invoice_id) -> dict:
    row = db.execute("SELECT * FROM invoices WHERE id = %s AND workspace_id = %s", (invoice_id, workspace_id)).fetchone()
    if not row:
        raise NotFound("Invoice not found.")
    return row


def get_open(db, workspace_id, invoice_id) -> dict:
    row = get(db, workspace_id, invoice_id)
    if row["status"] not in OPEN:
        raise NotAllowed("This invoice has not been read yet." if row["status"] in ("reading", "failed")
                         else f"This invoice is already {row['status']}.")
    return row


def get_orders(db, numbers: list[str]) -> dict[str, dict]:
    """Purchase orders by number, each with its supplier's name and its lines by item code."""
    orders = {o["number"]: {**o, "lines": {}} for o in db.execute(
        "SELECT o.*, s.name AS supplier_name FROM purchase_orders o JOIN suppliers s ON s.id = o.supplier_id "
        "WHERE number = ANY(%s)", (numbers,)).fetchall()}
    for line in db.execute("SELECT * FROM po_lines WHERE po_number = ANY(%s) ORDER BY item_code", (numbers,)).fetchall():
        orders[line["po_number"]]["lines"][line["item_code"]] = line
    return orders


def get_order(db, number: str | None) -> dict | None:
    return get_orders(db, [number]).get(number) if number else None


# ---- Adding and reading ----------------------------------------------------------------------------

def add_samples(db, workspace_id, files: list[dict]):
    """Fill a new workspace with invoices whose values are already known."""
    cursor, ids = db.cursor(), []
    values = [Jsonb(Invoice.model_validate(f["answers"]).model_dump(mode="json")) for f in files]
    cursor.executemany("INSERT INTO invoices (workspace_id, filename, mime, sample, reader, data, read_data, status) "
                       "VALUES (%s, %s, %s, %s, 'sample', %s, %s, 'review') RETURNING id",
                       [(workspace_id, f["file"], f["mime"], f["file"], v, v) for f, v in zip(files, values, strict=True)],
                       returning=True)
    for result in cursor.results():
        ids.append(result.fetchone()["id"])
    audit.write_many(db, workspace_id, [("Demo", "received", i, {"file": f["file"]}) for i, f in zip(ids, files, strict=True)])
    recheck(db, workspace_id)
    return ids


def start_reading(db, workspace_id, actor, *, filename, mime, sample=None, file_key=None) -> int:
    empty = Jsonb(Invoice().model_dump(mode="json"))
    row = db.execute("INSERT INTO invoices (workspace_id, filename, mime, sample, file_key, data, read_data, status) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, 'reading') RETURNING id",
                     (workspace_id, filename, mime, sample, file_key, empty, empty)).fetchone()
    audit.write(db, workspace_id, actor, "received", row["id"], file=filename)
    return row["id"]


def finish_reading(db, workspace_id, invoice_id, invoice: Invoice, reader: str, unverified=()):
    """Save what the reader found. The queue can deliver a job twice, so a second result is ignored."""
    if get(db, workspace_id, invoice_id)["status"] != "reading":
        return
    data = Jsonb(invoice.model_dump(mode="json"))
    db.execute("UPDATE invoices SET status = 'review', reader = %s, data = %s, read_data = %s, unverified = %s WHERE id = %s",
               (reader, data, data, Jsonb(list(unverified)), invoice_id))
    audit.write(db, workspace_id, "Reader", "read", invoice_id, reader=reader)
    recheck(db, workspace_id)


def fail_reading(db, workspace_id, invoice_id, message: str):
    done = db.execute("UPDATE invoices SET status = 'failed', read_error = %s WHERE id = %s AND workspace_id = %s "
                      "AND status = 'reading' RETURNING id", (message, invoice_id, workspace_id)).fetchone()
    if done:
        audit.write(db, workspace_id, "Reader", "could not read", invoice_id, reason=message)


def read_again(db, workspace_id, actor, invoice_id):
    done = db.execute("UPDATE invoices SET status = 'reading', read_error = NULL, reading_since = now() "
                      "WHERE id = %s AND workspace_id = %s AND (status = 'failed' OR (status = 'reading' AND "
                      "reading_since < now() - make_interval(mins => %s))) RETURNING id",
                      (invoice_id, workspace_id, config.STUCK_MINUTES)).fetchone()
    if not done:
        raise NotAllowed("This invoice is not waiting to be read again.")
    audit.write(db, workspace_id, actor, "asked to read again", invoice_id)


# ---- Checking --------------------------------------------------------------------------------------

def recheck(db, workspace_id, changed=None):
    """Run every check on every open invoice, because a decision on one can change another.

    For example, rejecting an invoice clears the duplicate warning on its copy. All records are
    loaded first and all changes are saved at the end, so this needs only a few database trips.
    A problem someone accepted stays accepted unless something about it changed.
    `changed` is the invoice being worked on: if it was waiting for the supplier, it no longer is.
    """
    rows = db.execute("SELECT id, status, mime, data, unverified, (now() AT TIME ZONE 'Asia/Kolkata')::date AS today "
                      "FROM invoices WHERE workspace_id = %s AND status NOT IN ('reading', 'failed') ORDER BY id",
                      (workspace_id,)).fetchall()
    invoices = {r["id"]: Invoice.model_validate(r["data"]) for r in rows}
    suppliers = {s["gstin"]: s for s in db.execute("SELECT * FROM suppliers").fetchall()}
    orders = get_orders(db, [i.po_number for i in invoices.values() if i.po_number])
    saved: dict[int, dict] = {}
    for p in db.execute("SELECT p.* FROM problems p JOIN invoices i ON i.id = p.invoice_id WHERE i.workspace_id = %s",
                        (workspace_id,)).fetchall():
        saved.setdefault(p["invoice_id"], {})[(p["code"], p["field"], p["detail"], p["suggestion"])] = p

    new, gone, statuses = [], [], []
    for row in rows:
        if row["status"] not in OPEN:
            continue
        inv, old, still_open = invoices[row["id"]], saved.get(row["id"], {}), 0
        order = orders.get(inv.po_number)
        known = Known(supplier=suppliers.get(inv.supplier_gstin), order=order, unverified=row["unverified"],
                      already_billed=billed_before(row["id"], order, rows, invoices),
                      others=[r for r in rows if r["id"] < row["id"]], is_scan=row["mime"] != "application/pdf",
                      today=row["today"])
        for problem in run_checks(inv, known):
            before = old.pop((problem.code, problem.field, problem.detail, problem.suggestion), None)
            still_open += before is None or before["accepted_by"] is None
            if before is None:
                new.append({**problem.model_dump(), "invoice_id": row["id"]})
        gone += [p["id"] for p in old.values()]
        status = "review" if still_open else "ready"
        if status != row["status"] and (row["status"] != "waiting" or row["id"] == changed):
            statuses.append((status, row["id"]))

    cursor = db.cursor()
    if gone:
        cursor.execute("DELETE FROM problems WHERE id = ANY(%s)", (gone,))
    if new:
        cursor.executemany("INSERT INTO problems (invoice_id, code, severity, title, detail, suggestion, field, impact, "
                           "can_accept, needs_manager) VALUES (%(invoice_id)s, %(code)s, %(severity)s, %(title)s, %(detail)s, "
                           "%(suggestion)s, %(field)s, %(impact)s, %(can_accept)s, %(needs_manager)s)", new)
    if statuses:
        cursor.executemany("UPDATE invoices SET status = %s WHERE id = %s", statuses)


def billed_before(invoice_id, order, rows, invoices) -> dict[str, Decimal]:
    """How many of each item on this order we have already agreed to pay for."""
    billed: dict[str, Decimal] = {}
    for r in rows:
        other = invoices[r["id"]]
        if order and r["id"] != invoice_id and r["status"] in ("approved", "exported") and other.po_number == order["number"]:
            for line in other.lines:
                if (ordered := match_line(line, order["lines"])) and line.quantity:
                    billed[ordered["item_code"]] = billed.get(ordered["item_code"], Decimal(0)) + line.quantity
    return billed


# ---- Deciding --------------------------------------------------------------------------------------

def correct(db, workspace_id, actor, invoice_id, field: str, value: str | None):
    """field is a header field such as "total", or a line value such as "lines.0.quantity"."""
    row = get_open(db, workspace_id, invoice_id)
    data, value = row["data"], (value or "").strip()[:200] or None
    match field.split("."):
        case [name] if name in HEADER_FIELDS:
            target, key = data, name
        case ["lines", i, "description"] if i == str(len(data["lines"])) and len(data["lines"]) < 60:
            data["lines"].append(Line().model_dump(mode="json"))      # one past the end adds a line
            target, key = data["lines"][-1], "description"
        case ["lines", i, name] if i.isascii() and i.isdigit() and int(i) < len(data["lines"]) and name in Line.model_fields:
            target, key = data["lines"][int(i)], name
        case _:
            raise NotAllowed("That field cannot be changed.")
    before = target[key]
    target[key] = value or ("" if key == "description" else None)
    try:
        inv = Invoice.model_validate(data)
    except ValidationError:
        raise NotAllowed("Please enter a valid value: dates as YYYY-MM-DD, amounts as plain numbers.") from None
    new = inv.model_dump(mode="json")
    # a person has now checked this value, so it no longer needs to be found in the text
    unverified = [f for f in row["unverified"] if f != field]
    db.execute("UPDATE invoices SET data = %s, unverified = %s WHERE id = %s", (Jsonb(new), Jsonb(unverified), invoice_id))
    audit.write(db, workspace_id, actor, "corrected", invoice_id, field=field, before=before, after=value)
    recheck(db, workspace_id, changed=invoice_id)


def accept(db, workspace_id, actor, invoice_id, problem_id: int, reason: str):
    get_open(db, workspace_id, invoice_id)
    problem = db.execute("SELECT * FROM problems WHERE id = %s AND invoice_id = %s", (problem_id, invoice_id)).fetchone()
    if not problem:
        raise NotFound("That problem has changed. Please look at the invoice again.")
    if not problem["can_accept"]:
        raise NotAllowed("This cannot be accepted. Correct the invoice or reject it.")
    if problem["needs_manager"] and actor != ROLES["manager"]:
        raise NotAllowed("Only a manager can accept this.")
    if len(reason.strip()) < 3:
        raise NotAllowed("Please give a short reason.")
    db.execute("UPDATE problems SET accepted_by = %s, accepted_reason = %s WHERE id = %s", (actor, reason.strip(), problem_id))
    audit.write(db, workspace_id, actor, "accepted", invoice_id, problem=problem["title"], detail=problem["detail"],
                reason=reason.strip())
    recheck(db, workspace_id, changed=invoice_id)


def approve(db, workspace_id, actor, invoice_id):
    get_open(db, workspace_id, invoice_id)
    recheck(db, workspace_id, changed=invoice_id)      # records may have changed since the page was opened
    row = get(db, workspace_id, invoice_id)
    if row["status"] != "ready":
        # returned, not raised: raising would undo the fresh check results
        return "Something changed. Please resolve the open problems first."
    db.execute("UPDATE invoices SET status = 'approved' WHERE id = %s", (invoice_id,))
    audit.write(db, workspace_id, actor, "approved", invoice_id, total=row["data"]["total"])
    recheck(db, workspace_id)
    return None


def reject(db, workspace_id, actor, invoice_id, reason: str):
    get_open(db, workspace_id, invoice_id)
    if len(reason.strip()) < 3:
        raise NotAllowed("Please give a short reason.")
    db.execute("UPDATE invoices SET status = 'rejected' WHERE id = %s", (invoice_id,))
    audit.write(db, workspace_id, actor, "rejected", invoice_id, reason=reason.strip())
    recheck(db, workspace_id)


def wait_for_supplier(db, workspace_id, actor, invoice_id):
    if get_open(db, workspace_id, invoice_id)["status"] != "review":
        raise NotAllowed("There is nothing to ask the supplier about.")
    db.execute("UPDATE invoices SET status = 'waiting' WHERE id = %s", (invoice_id,))
    audit.write(db, workspace_id, actor, "asked supplier", invoice_id)


def voucher(row: dict, supplier: dict | None) -> dict:
    """The accounting entry for an invoice. Debits always equal credits."""
    inv = Invoice.model_validate(row["data"])
    tax = inv.tax_total or Decimal(0)
    goods = inv.subtotal if inv.subtotal is not None else inv.total - tax
    entries = [{"account": "Purchases", "debit": goods}, {"account": "Input GST", "debit": tax},
               {"account": f"Payable: {supplier['name'] if supplier else inv.supplier_name}", "credit": inv.total}]
    if gap := inv.total - goods - tax:         # only when a manager accepted a wrong total
        entries.append({"account": "Invoice difference", "debit" if gap > 0 else "credit": abs(gap)})
    return {"reference": f"INV-{row['id']}", "supplier_invoice": inv.invoice_number, "date": str(inv.invoice_date),
            "purchase_order": inv.po_number, "currency": "INR",
            "entries": [{k: str(v) for k, v in e.items()} for e in entries]}


def export(db, workspace_id, actor, invoice_id) -> dict:
    """Post to the (built-in) accounting system. Calling it twice returns the first posting."""
    row = get(db, workspace_id, invoice_id)
    if row["status"] == "exported":
        return db.execute("SELECT voucher FROM erp_postings WHERE invoice_id = %s", (invoice_id,)).fetchone()["voucher"]
    if row["status"] != "approved":
        raise NotAllowed("Only approved invoices can be exported.")
    supplier = db.execute("SELECT * FROM suppliers WHERE gstin = %s", (row["data"]["supplier_gstin"],)).fetchone()
    entry = voucher(row, supplier)
    db.execute("INSERT INTO erp_postings (invoice_id, voucher) VALUES (%s, %s)", (invoice_id, Jsonb(entry)))
    db.execute("UPDATE invoices SET status = 'exported' WHERE id = %s", (invoice_id,))
    audit.write(db, workspace_id, actor, "exported", invoice_id, reference=entry["reference"])
    return entry
