"""Reads an invoice from its text with label patterns. No AI, no cost.

It is the fallback when AI is off, and the baseline the AI reader is measured against.
It only understands layouts whose labels and columns it knows.
"""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .models import Invoice, Line

MONEY = r"(?:₹|Rs\.?|INR)?\s*([\d,]+\.\d{2})"
LABELS = {
    "invoice_number": r"(?:Invoice|Bill)\s*(?:No\.?|Number|#)\s*:?\s*([A-Z0-9][\w/-]+)",
    "invoice_date": r"(?:Invoice |Bill )?Dated?\s*:?\s*(\d{1,4}[-/. ](?:\d{1,2}|[A-Za-z]{3,9})[-/. ]\d{2,4})",
    "supplier_gstin": r"GSTIN\s*:?\s*(\d{2}[A-Z0-9]{13})",
    "po_number": r"(?:PO|P\.O\.|Purchase Order|Order Ref)\s*(?:No\.?|Number|#)?\s*:?\s*(PO-\d+)",
    "bank_account": r"(?:A/c|Account)\s*(?:No\.?|Number)?\s*:?\s*(\d{9,18})",
    "subtotal": rf"(?:Sub\s?total|Taxable value)\s*:?\s*{MONEY}",
    "tax_total": rf"(?:Total GST|GST total|GST)\s*:?\s*{MONEY}",
    "total": rf"(?:Grand total|Amount payable|Total due)\s*:?\s*{MONEY}",
}
# code, description, quantity, price, GST rate, amount
ROW = re.compile(r"^(?:\d+\s+)?([A-Z]{2,4}-\d{2,4})\s+(.+?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+\.\d{2})\s+(\d+)%\s+([\d,]+\.\d{2})$", re.M)


def to_number(text: str) -> Decimal | None:
    try:
        value = Decimal(text.replace(",", ""))
        return value if value < 10**11 else None
    except InvalidOperation:
        return None


def to_date(text: str) -> date | None:
    text = re.sub(r"[/. ]", "-", text.strip())
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def read(text: str) -> Invoice:
    values: dict = {}
    for name, pattern in LABELS.items():
        if found := re.search(pattern, text, re.I):
            raw = found[1]
            values[name] = (to_date(raw) if name == "invoice_date"
                            else to_number(raw) if name in ("subtotal", "tax_total", "total") else raw)
    first = next((line.strip() for line in text.split("\n") if re.search(r"[a-z]", line, re.I)), None)
    values["supplier_name"] = re.sub(r"\s*(TAX )?INVOICE$", "", first or "") or None
    values["lines"] = [Line(item_code=code, description=name, quantity=to_number(qty), unit_price=to_number(price),
                            gst_rate=to_number(rate), amount=to_number(amount))
                       for code, name, qty, price, rate, amount in ROW.findall(text)][:60]
    return Invoice(**values)
