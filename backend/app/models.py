"""The shape of an invoice once it has been read. Money is Decimal, never float."""
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field

# The limit stops absurd values such as 1e999999, which would take forever to print.
Number = Annotated[Decimal, Field(max_digits=16, decimal_places=4)]


class Line(BaseModel):
    item_code: str | None = None
    description: str = ""
    quantity: Number | None = None
    unit_price: Number | None = None
    gst_rate: Number | None = None
    amount: Number | None = None      # before GST


class Invoice(BaseModel):
    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    supplier_gstin: str | None = None
    po_number: str | None = None
    bank_account: str | None = None
    lines: list[Line] = Field(default_factory=list, max_length=60)
    subtotal: Number | None = None    # before GST
    tax_total: Number | None = None
    total: Number | None = None


HEADER_FIELDS = [name for name in Invoice.model_fields if name != "lines"]


class Problem(BaseModel):
    """One exception found on an invoice."""
    code: str
    severity: str                      # "block" is a real problem, "warn" only needs a quick look
    title: str
    detail: str
    suggestion: str
    field: str | None = None           # which invoice field to highlight
    impact: Decimal = Decimal(0)       # rupees at risk
    can_accept: bool = True            # False: must be fixed or rejected
    needs_manager: bool = False
