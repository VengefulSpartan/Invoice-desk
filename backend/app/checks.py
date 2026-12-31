"""The checks. Plain code only: the same invoice always gives the same answer.

`run_checks` takes the invoice plus what we know about it and returns the problems found.
It never touches the database, which keeps it easy to test.
"""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

from .config import MANAGER_LIMIT, MONEY_TOLERANCE, PRICE_TOLERANCE
from .models import Invoice, Problem

REQUIRED = {"invoice_number": "invoice number", "invoice_date": "invoice date",
            "supplier_gstin": "supplier GSTIN", "total": "total"}
LABELS = {**REQUIRED, "supplier_name": "supplier name", "po_number": "purchase order number",
          "bank_account": "bank account", "subtotal": "subtotal", "tax_total": "GST total"}


@dataclass
class Known:
    """What our own records say."""
    supplier: dict | None = None             # matched by GSTIN
    order: dict | None = None                # the purchase order, with "lines" by item code
    already_billed: dict = field(default_factory=dict)   # item code -> quantity approved earlier
    others: list = field(default_factory=list)           # earlier invoices: id, status, data
    unverified: list = field(default_factory=list)
    is_scan: bool = False
    today: date = field(default_factory=date.today)


def rupees(value: Decimal) -> str:
    """12345678.5 -> ₹1,23,45,678.50 (Indian digit grouping)."""
    whole, paise = f"{abs(value):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{'-' if value < 0 else ''}₹{','.join([*groups, tail])}.{paise}"


def number(value: Decimal) -> str:
    return f"{value.normalize():f}"


def same_number(a: str | None, b: str | None) -> bool:
    """INV-0042, inv 0042 and INV/0042 are the same invoice number."""
    clean = lambda s: re.sub(r"[^A-Z0-9]", "", (s or "").upper())  # noqa: E731
    return bool(clean(a)) and clean(a) == clean(b)


def differs(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) > MONEY_TOLERANCE


def match_line(line, ordered: dict) -> dict | None:
    """Find the order line for an invoice line: by item code, or by a very similar description."""
    if line.item_code in ordered:
        return ordered[line.item_code]
    alike = lambda o: SequenceMatcher(None, line.description.lower(), o["description"].lower()).ratio()  # noqa: E731
    best = max(ordered.values(), key=alike, default=None)
    return best if best and line.description and alike(best) >= 0.8 else None


def run_checks(inv: Invoice, known: Known) -> list[Problem]:
    return [*check_reading(inv, known), *check_maths(inv), *check_duplicate(inv, known),
            *check_supplier(inv, known), *check_order(inv, known), *check_approval(inv)]


def check_reading(inv: Invoice, known: Known):
    for name, label in REQUIRED.items():
        if getattr(inv, name) in (None, ""):
            yield Problem(code="MISSING_FIELD", severity="block", field=name, can_accept=False,
                          title=f"No {label}", detail=f"The {label} is missing or could not be read.",
                          suggestion=f"Look at the document and type in the {label}. "
                                     "If it is not there, ask the supplier for a corrected invoice.")
    if not inv.lines:
        yield Problem(code="MISSING_FIELD", severity="block", field="lines", can_accept=False,
                      title="No item lines", detail="No item lines could be read.",
                      suggestion="Add the lines from the document, or reject the invoice.")
    for name in known.unverified:
        if getattr(inv, name, None) is None:
            continue
        yield Problem(code="UNVERIFIED_VALUE", severity="warn", field=name,
                      title=f"Check the {LABELS[name]}",
                      detail=f"The reader returned {getattr(inv, name)}, but that value was not "
                             "found in the text of the document.",
                      suggestion="Compare it with the document, then correct or accept it.")
    if known.is_scan:
        yield Problem(code="SCAN", severity="warn", title="Read from a picture",
                      detail="This file has no text inside it, so the values cannot be "
                             "cross-checked automatically.",
                      suggestion="Compare the invoice number, total and bank account with the picture.")
    if inv.invoice_date and inv.invoice_date > known.today:
        yield Problem(code="FUTURE_DATE", severity="block", field="invoice_date",
                      title="Dated in the future", detail=f"The invoice date is {inv.invoice_date}.",
                      suggestion="Check the date was read correctly. If it was, ask for a corrected invoice.")


def check_maths(inv: Invoice):
    if inv.total is not None and inv.total <= 0:
        yield Problem(code="WRONG_AMOUNT", severity="block", field="total", can_accept=False, title="Total must be above zero",
                      detail=f"The total is {rupees(inv.total)}.", suggestion="Correct the total, or reject the invoice.")
    ask = "Ask the supplier for a corrected invoice."
    for i, line in enumerate(inv.lines, 1):
        if None in (line.quantity, line.unit_price, line.amount):
            yield Problem(code="MISSING_FIELD", severity="block", field=f"lines.{i - 1}", can_accept=False,
                          title=f"Line {i} is incomplete",
                          detail=f"Line {i} ({line.description}) has no quantity, price or amount.",
                          suggestion="Fill in the missing value from the document.")
            continue
        expected = line.quantity * line.unit_price
        if differs(expected, line.amount):
            yield Problem(code="WRONG_AMOUNT", severity="block", field=f"lines.{i - 1}", needs_manager=True,
                          title=f"Line {i} does not multiply out", impact=max(line.amount - expected, Decimal(0)),
                          detail=f"{number(line.quantity)} × {rupees(line.unit_price)} is {rupees(expected)}, "
                                 f"but the invoice says {rupees(line.amount)}.", suggestion=ask)
    amounts = [line.amount for line in inv.lines]
    if inv.subtotal is not None and amounts and None not in amounts and differs(sum(amounts), inv.subtotal):
        yield Problem(code="WRONG_AMOUNT", severity="block", field="subtotal", needs_manager=True,
                      title="Subtotal is wrong", impact=max(inv.subtotal - sum(amounts), Decimal(0)),
                      detail=f"The lines add up to {rupees(sum(amounts))}, but the subtotal says "
                             f"{rupees(inv.subtotal)}.", suggestion=ask)
    if None not in (inv.subtotal, inv.tax_total, inv.total):
        expected = inv.subtotal + inv.tax_total
        if differs(expected, inv.total):
            yield Problem(code="WRONG_AMOUNT", severity="block", field="total", needs_manager=True,
                          title="Total is wrong", impact=max(inv.total - expected, Decimal(0)),
                          detail=f"Subtotal plus GST is {rupees(expected)}, but the total says "
                                 f"{rupees(inv.total)}.", suggestion=ask)
    rates = [line.gst_rate for line in inv.lines]
    if inv.tax_total is not None and rates and None not in rates and None not in amounts:
        expected = sum(line.amount * line.gst_rate / 100 for line in inv.lines)
        if differs(expected, inv.tax_total):
            yield Problem(code="WRONG_TAX", severity="block", field="tax_total", needs_manager=True,
                          title="GST is wrong", impact=max(inv.tax_total - expected, Decimal(0)),
                          detail=f"GST at the rates shown is {rupees(expected)}, but the invoice charges "
                                 f"{rupees(inv.tax_total)}.", suggestion=ask)


def check_duplicate(inv: Invoice, known: Known):
    for other in known.others:
        old = Invoice.model_validate(other["data"])
        if other["status"] == "rejected" or not inv.supplier_gstin or old.supplier_gstin != inv.supplier_gstin:
            continue
        if same_number(old.invoice_number, inv.invoice_number):
            yield Problem(code="DUPLICATE", severity="block", field="invoice_number", can_accept=False,
                          title="Already received", impact=inv.total or Decimal(0),
                          detail=f"Invoice {old.invoice_number} from this supplier is already here as "
                                 f"#{other['id']} ({other['status']}).",
                          suggestion="Reject this copy so the supplier is not paid twice.")
            return
        if inv.total and old.total == inv.total and old.po_number == inv.po_number \
                and old.invoice_date and inv.invoice_date and abs((old.invoice_date - inv.invoice_date).days) <= 14:
            yield Problem(code="POSSIBLE_DUPLICATE", severity="block", field="total", needs_manager=True,
                          title="Looks like a repeat", impact=inv.total,
                          detail=f"#{other['id']} ({old.invoice_number}) has the same supplier, order and total, "
                                 f"and is dated {old.invoice_date}.",
                          suggestion="Ask the supplier whether this is a second delivery or the same bill again.")
            return


def check_supplier(inv: Invoice, known: Known):
    if not inv.supplier_gstin:
        return
    if not known.supplier:
        yield Problem(code="UNKNOWN_SUPPLIER", severity="block", field="supplier_gstin", can_accept=False,
                      title="Supplier not on file", impact=inv.total or Decimal(0),
                      detail=f"No approved supplier has GSTIN {inv.supplier_gstin}.",
                      suggestion="Check the GSTIN was read correctly. A new supplier must be approved before payment.")
    elif inv.bank_account and inv.bank_account != known.supplier["bank_account"]:
        yield Problem(code="BANK_CHANGED", severity="block", field="bank_account", needs_manager=True,
                      title="Bank account has changed", impact=inv.total or Decimal(0),
                      detail=f"The invoice asks for payment to account {inv.bank_account}, but our records show "
                             f"{known.supplier['bank_account']}. This is a common sign of payment fraud.",
                      suggestion="Do not pay yet. Call the supplier on the phone number already on file, "
                                 "not one printed on the invoice.")


def check_order(inv: Invoice, known: Known):
    """Compare the invoice with the purchase order and the delivery record."""
    order = known.order
    if not inv.po_number or not order:
        why = f"{inv.po_number} is not in our records." if inv.po_number else "The invoice has no purchase order number."
        yield Problem(code="NO_ORDER", severity="block", field="po_number", needs_manager=True,
                      title="No matching purchase order", detail=why, impact=inv.total or Decimal(0),
                      suggestion="Find out who ordered this. Add the right order number, or have a manager accept it.")
        return
    if known.supplier and order["supplier_id"] != known.supplier["id"]:
        yield Problem(code="WRONG_SUPPLIER", severity="block", field="po_number", can_accept=False,
                      title="Order belongs to another supplier", impact=inv.total or Decimal(0),
                      detail=f"{inv.po_number} was placed with {order['supplier_name']}.",
                      suggestion="Check the order number, or ask the supplier which order this is for.")
        return
    if not order["approved_by"]:
        yield Problem(code="ORDER_NOT_APPROVED", severity="block", field="po_number", needs_manager=True,
                      title="Order was never approved", detail=f"{inv.po_number} has no approval on record.",
                      suggestion="Ask a manager to approve the order before paying.", impact=inv.total or Decimal(0))

    billed_here: dict[str, Decimal] = {}
    for i, line in enumerate(inv.lines):
        where, ordered = f"lines.{i}", match_line(line, order["lines"])
        with_gst = 1 + (line.gst_rate or Decimal(0)) / 100
        if not ordered:
            yield Problem(code="NOT_ORDERED", severity="block", field=where, needs_manager=True,
                          title=f"Line {i + 1} was not ordered", impact=(line.amount or Decimal(0)) * with_gst,
                          detail=f"{line.description or line.item_code} is not on {inv.po_number}.",
                          suggestion="Ask the supplier for a credit note for this line.")
            continue
        if line.unit_price is not None and line.unit_price > ordered["unit_price"] * (1 + PRICE_TOLERANCE):
            extra = (line.unit_price - ordered["unit_price"]) * (line.quantity or 0) * with_gst
            yield Problem(code="PRICE_TOO_HIGH", severity="block", field=where, needs_manager=True, impact=extra,
                          title=f"Line {i + 1} costs more than agreed",
                          detail=f"{ordered['description']}: billed at {rupees(line.unit_price)}, "
                                 f"ordered at {rupees(ordered['unit_price'])}.",
                          suggestion=f"Ask for a credit note of {rupees(extra)} including GST.")
        if line.gst_rate is not None and line.gst_rate != ordered["gst_rate"]:
            yield Problem(code="GST_RATE", severity="block", field=where, needs_manager=True,
                          title=f"Line {i + 1} has a different GST rate",
                          impact=max((line.amount or 0) * (line.gst_rate - ordered["gst_rate"]) / 100, Decimal(0)),
                          detail=f"Billed at {number(line.gst_rate)}%, ordered at {number(ordered['gst_rate'])}%.",
                          suggestion="Confirm the right rate with the supplier.")
        if line.quantity is not None:
            code = ordered["item_code"]
            before = known.already_billed.get(code, Decimal(0)) + billed_here.get(code, Decimal(0))
            left = max(ordered["received"] - before, Decimal(0))
            billed_here[code] = billed_here.get(code, Decimal(0)) + line.quantity
            if line.quantity > left:
                extra = (line.quantity - left) * (line.unit_price or 0) * with_gst
                earlier = f", and {number(before)} already billed" if before else ""
                yield Problem(code="NOT_RECEIVED", severity="block", field=where, needs_manager=True, impact=extra,
                              title=f"Line {i + 1} bills more than was delivered",
                              detail=f"{ordered['description']}: {number(line.quantity)} billed, "
                                     f"{number(ordered['received'])} delivered{earlier}.",
                              suggestion=f"Pay only for {number(left)} and ask for a credit note of "
                                         f"{rupees(extra)} including GST, or wait for the rest to arrive.")


def check_approval(inv: Invoice):
    if inv.total and inv.total > MANAGER_LIMIT:
        yield Problem(code="MANAGER_APPROVAL", severity="block", field="total", needs_manager=True,
                      title="Needs a manager", impact=Decimal(0),
                      detail=f"Invoices above {rupees(MANAGER_LIMIT)} need a manager's approval.",
                      suggestion="Switch to the manager role and accept this if everything else is correct.")
