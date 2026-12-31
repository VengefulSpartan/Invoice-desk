"""Everything that changes an invoice. Each function runs inside one database transaction.

    review -> ready -> approved -> exported
       \\-> waiting (for the supplier)      rejected can follow review, ready or waiting

The workspace row is locked first, so two clicks at the same moment are handled one after the other.
"""
from decimal import Decimal

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from . import audit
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
        raise NotAllowed(f"This invoice is already {row['status']}.")
    return row


def get_order(db, number: str | None) -> dict | None:
    order = db.execute("SELECT o.*, s.name AS supplier_name FROM purchase_orders o "
                       "JOIN suppliers s ON s.id = o.supplier_id WHERE number = %s", (number,)).fetchone()
    if order:
        rows = db.execute("SELECT * FROM po_lines WHERE po_number = %s ORDER BY item_code", (number,)).fetchall()
        order["lines"] = {r["item_code"]: r for r in rows}
    return order


def add_invoice(db, workspace_id, actor, invoice: Invoice, *, filename, mime, reader,
                content=None, sample=None, unverified=()) -> int:
    data = Jsonb(invoice.model_dump(mode="json"))
    row = db.execute("INSERT INTO invoices (workspace_id, filename, mime, sample, content, reader, data, read_data, unverified) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                     (workspace_id, filename, mime, sample, content, reader, data, data, Jsonb(list(unverified)))).fetchone()
    audit.write(db, workspace_id, actor, "received", row["id"], file=filename, reader=reader)
    recheck(db, workspace_id, row["id"])
    return row["id"]


def recheck(db, workspace_id, invoice_id, keep_waiting=False):
    """Run every check again. A problem someone accepted stays accepted only if nothing about it changed."""
    row = get(db, workspace_id, invoice_id)
    inv = Invoice.model_validate(row["data"])
    order = get_order(db, inv.po_number)
    others = db.execute("SELECT id, status, data FROM invoices WHERE workspace_id = %s AND id <> %s ORDER BY id",
                        (workspace_id, invoice_id)).fetchall()
    billed: dict[str, Decimal] = {}
    for other in others:
        if order and other["status"] in ("approved", "exported") and other["data"]["po_number"] == inv.po_number:
            for line in Invoice.model_validate(other["data"]).lines:
                if (ordered := match_line(line, order["lines"])) and line.quantity:
                    billed[ordered["item_code"]] = billed.get(ordered["item_code"], Decimal(0)) + line.quantity
    known = Known(
        supplier=db.execute("SELECT * FROM suppliers WHERE gstin = %s", (inv.supplier_gstin,)).fetchone(),
        order=order, already_billed=billed, unverified=row["unverified"],
        others=[o for o in others if o["id"] < invoice_id], is_scan=row["mime"] != "application/pdf",
        today=db.execute("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date AS d").fetchone()["d"])

    # Problems that are still exactly the same keep their row, and with it any acceptance.
    same = lambda p: (p["code"], p["field"], p["detail"], p["suggestion"])  # noqa: E731
    old = {same(p): p for p in db.execute("SELECT * FROM problems WHERE invoice_id = %s", (invoice_id,)).fetchall()}
    still_open = 0
    for problem in run_checks(inv, known):
        p = problem.model_dump()
        if before := old.pop(same(p), None):
            still_open += before["accepted_by"] is None
            continue
        still_open += 1
        db.execute("INSERT INTO problems (invoice_id, code, severity, title, detail, suggestion, field, impact, can_accept, "
                   "needs_manager) VALUES (%(invoice_id)s, %(code)s, %(severity)s, %(title)s, %(detail)s, %(suggestion)s, "
                   "%(field)s, %(impact)s, %(can_accept)s, %(needs_manager)s)", {**p, "invoice_id": invoice_id})
    db.execute("DELETE FROM problems WHERE id = ANY(%s)", ([p["id"] for p in old.values()],))
    if row["status"] in OPEN and not (keep_waiting and row["status"] == "waiting"):
        db.execute("UPDATE invoices SET status = %s WHERE id = %s", ("review" if still_open else "ready", invoice_id))


def recheck_others(db, workspace_id, invoice_id):
    """A decision on one invoice can change another, such as a duplicate or a shared order."""
    for row in db.execute("SELECT id FROM invoices WHERE workspace_id = %s AND id <> %s AND status = ANY(%s) ORDER BY id",
                          (workspace_id, invoice_id, list(OPEN))).fetchall():
        recheck(db, workspace_id, row["id"], keep_waiting=True)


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
    recheck(db, workspace_id, invoice_id)
    recheck_others(db, workspace_id, invoice_id)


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
    recheck(db, workspace_id, invoice_id)


def approve(db, workspace_id, actor, invoice_id):
    get_open(db, workspace_id, invoice_id)
    recheck(db, workspace_id, invoice_id)      # records may have changed since the page was opened
    row = get(db, workspace_id, invoice_id)
    if row["status"] != "ready":
        # returned, not raised: raising would undo the fresh check results
        return "Something changed. Please resolve the open problems first."
    db.execute("UPDATE invoices SET status = 'approved' WHERE id = %s", (invoice_id,))
    audit.write(db, workspace_id, actor, "approved", invoice_id, total=row["data"]["total"])
    recheck_others(db, workspace_id, invoice_id)
    return None


def reject(db, workspace_id, actor, invoice_id, reason: str):
    get_open(db, workspace_id, invoice_id)
    if len(reason.strip()) < 3:
        raise NotAllowed("Please give a short reason.")
    db.execute("UPDATE invoices SET status = 'rejected' WHERE id = %s", (invoice_id,))
    audit.write(db, workspace_id, actor, "rejected", invoice_id, reason=reason.strip())
    recheck_others(db, workspace_id, invoice_id)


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
