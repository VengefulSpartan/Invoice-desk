"""Makes every invoice in this project. All companies, tax numbers and accounts are invented.

    python -m tools.make_data          the demo files in data/
    python -m tools.make_data evals    the 68 test invoices in evals/files/

Each invoice starts correct, then one mistake is planted in it. Because we planted it, we know
the right answer, and evals/run.py can score the reader and the checks against it.
"""
import io
import json
import random
import sys
from copy import deepcopy
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
BUYER = "Sagarika Home Goods Pvt Ltd (demo company)"

# A real GSTIN contains a PAN whose fourth letter shows the owner type. "Z" is not a valid type,
# so these numbers cannot belong to a real business.
SUPPLIERS = [
    dict(id=i, name=n, gstin=f"21ZZZZZ000{i}Z1Z{i}", bank_account=f"00000{i}7731{i}20{i}",
         email=f"accounts@{n.split()[0].lower()}.example")
    for i, n in enumerate(["Nilgiri Paper Works", "Kaveri Packaging", "Brightnest Lighting",
                           "Orbit Office Supplies", "Tamra Metal Craft", "Greenleaf Textiles"], 1)]
ITEMS = [  # code, description, price, GST rate
    ("PPR-101", "A4 copier paper, box of 5 reams", 1450, 18), ("PPR-205", "Kraft wrapping roll 50 m", 620, 18),
    ("PKG-310", "Corrugated box, medium", 38, 5), ("PKG-315", "Bubble wrap roll 100 m", 890, 18),
    ("LGT-120", "LED panel light 18 W", 540, 18), ("LGT-144", "Desk lamp, brass finish", 1290, 18),
    ("OFC-410", "Ergonomic office chair", 7800, 18), ("OFC-433", "Steel filing cabinet", 9650, 18),
    ("MTL-502", "Copper serving tray", 1120, 5), ("MTL-517", "Brass hook set of 6", 345, 18),
    ("TXT-601", "Cotton table runner", 410, 5), ("TXT-618", "Linen cushion cover", 265, 5)]
SCENARIOS = ["CLEAN", "PRICE_TOO_HIGH", "NOT_RECEIVED", "NOT_ORDERED", "WRONG_TAX", "WRONG_TOTAL", "WRONG_LINE",
             "DUPLICATE", "POSSIBLE_DUPLICATE", "BANK_CHANGED", "NO_ORDER", "UNKNOWN_SUPPLIER", "ORDER_NOT_APPROVED",
             "MANAGER_APPROVAL", "GST_RATE", "MISSING_FIELD", "WRONG_SUPPLIER"]


def money(value) -> str:
    return str(Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP))


def indian(value: str) -> str:
    from backend.app.checks import rupees
    return rupees(Decimal(value)).replace("₹", "")


def add_up(inv: dict):
    """Fill in line amounts and totals so that the invoice is arithmetically correct."""
    for line in inv["lines"]:
        line["amount"] = money(Decimal(line["quantity"]) * Decimal(line["unit_price"]))
    inv["subtotal"] = money(sum(Decimal(x["amount"]) for x in inv["lines"]))
    inv["tax_total"] = money(sum(Decimal(x["amount"]) * Decimal(x["gst_rate"]) / 100 for x in inv["lines"]))
    inv["total"] = money(Decimal(inv["subtotal"]) + Decimal(inv["tax_total"]))


def make_case(rng: random.Random, n: int, scenario: str) -> dict:
    """One order, the invoice for it, and the mistake planted in the invoice."""
    supplier = SUPPLIERS[n % len(SUPPLIERS)]
    big = scenario == "MANAGER_APPROVAL"
    items = rng.sample(ITEMS, 2 if big else rng.randint(1, 4))
    if big:
        items[0] = ITEMS[6]
        items[1] = ITEMS[0]
    lines = [dict(item_code=c, description=d, quantity=str(30 if big and i == 0 else rng.randint(4, 12)),
                  unit_price=money(p), gst_rate=str(g)) for i, (c, d, p, g) in enumerate(items)]
    billed_on = date(2026, 12, 1) + timedelta(days=n % 24)
    order = dict(number=f"PO-{7000 + n}", supplier_id=supplier["id"], ordered_on=str(billed_on - timedelta(days=12)),
                 approved_by=None if scenario == "ORDER_NOT_APPROVED" else "R. Patnaik",
                 lines=[dict(line, received=line["quantity"]) for line in lines])
    inv = dict(invoice_number=f"{supplier['name'][:3].upper()}/26-27/{310 + n}", invoice_date=str(billed_on),
               supplier_name=supplier["name"], supplier_gstin=supplier["gstin"], po_number=order["number"],
               bank_account=supplier["bank_account"], lines=deepcopy(lines))
    add_up(inv)
    earlier = []
    first = inv["lines"][0]
    if scenario == "PRICE_TOO_HIGH":
        first["unit_price"] = money(Decimal(first["unit_price"]) * Decimal("1.12"))
        add_up(inv)
    elif scenario == "NOT_RECEIVED":
        order["lines"][0]["received"] = str(int(first["quantity"]) - 2)
    elif scenario == "NOT_ORDERED":
        code, name, price, gst = next(i for i in ITEMS if i[0] not in {x["item_code"] for x in lines})
        inv["lines"].append(dict(item_code=code, description=name, quantity="2", unit_price=money(price), gst_rate=str(gst)))
        add_up(inv)
    elif scenario == "GST_RATE":
        first["gst_rate"] = "5" if first["gst_rate"] == "18" else "18"
        add_up(inv)
    elif scenario == "WRONG_TAX":
        inv["tax_total"] = money(Decimal(inv["tax_total"]) + 250)
        inv["total"] = money(Decimal(inv["total"]) + 250)
    elif scenario == "WRONG_TOTAL":
        inv["total"] = money(Decimal(inv["total"]) + 900)
    elif scenario == "WRONG_LINE":
        first["amount"] = money(Decimal(first["amount"]) + 500)
        inv["subtotal"] = money(sum(Decimal(x["amount"]) for x in inv["lines"]))
        inv["tax_total"] = money(sum(Decimal(x["amount"]) * Decimal(x["gst_rate"]) / 100 for x in inv["lines"]))
        inv["total"] = money(Decimal(inv["subtotal"]) + Decimal(inv["tax_total"]))
    elif scenario == "DUPLICATE":
        earlier = [dict(id=1, status="ready", data=dict(deepcopy(inv), invoice_number=inv["invoice_number"].replace("/", "-")))]
    elif scenario == "POSSIBLE_DUPLICATE":
        earlier = [dict(id=1, status="ready", data=dict(deepcopy(inv), invoice_number=inv["invoice_number"] + "A"))]
    elif scenario == "BANK_CHANGED":
        inv["bank_account"] = f"9{rng.randint(10**10, 10**11 - 1)}"
    elif scenario == "NO_ORDER":
        inv["po_number"] = None
    elif scenario == "UNKNOWN_SUPPLIER":
        inv.update(supplier_name="Meridian Traders", supplier_gstin="21ZZZZZ0099Z1Z9")
    elif scenario == "MISSING_FIELD":
        inv["invoice_number"] = None
    elif scenario == "WRONG_SUPPLIER":
        order["supplier_id"] = n % len(SUPPLIERS) + 1 if n % len(SUPPLIERS) + 1 != supplier["id"] else supplier["id"] % 6 + 1
    expected = {"WRONG_TOTAL": "WRONG_AMOUNT", "WRONG_LINE": "WRONG_AMOUNT"}.get(scenario, scenario)
    planted = set() if scenario == "CLEAN" else {expected}
    if Decimal(inv["total"]) > 200000:
        planted.add("MANAGER_APPROVAL")
    return dict(scenario=scenario, expected=sorted(planted),
                answers=inv, order=order, earlier=earlier)


# ---- Drawing -----------------------------------------------------------------------------------

LAYOUTS = {
    # labels, accent colour, date format, whether item codes are printed
    "classic": dict(number="Invoice No:", date="Invoice Date:", po="PO Number:", bank="Account No:", sub="Subtotal:",
                    tax="Total GST:", total="Grand Total:", colour="#1f3a5f", fmt="%d-%m-%Y", codes=True),
    "modern": dict(number="Invoice #", date="Date", po="Purchase Order", bank="A/c", sub="Taxable value",
                   tax="GST", total="Amount payable", colour="#0f766e", fmt="%d %b %Y", codes=True),
    "handbill": dict(number="Our ref", date="Dt.", po="Your order", bank="Remit to", sub="Goods",
                     tax="Tax", total="Pay this amount", colour="#7c2d12", fmt="%d/%m/%Y", codes=False)}


def draw(inv: dict, layout: str) -> bytes:
    style = LAYOUTS[layout]
    out = io.BytesIO()
    page = canvas.Canvas(out, pagesize=A4, invariant=True)
    page.setTitle("Demo invoice")
    colour, right = HexColor(style["colour"]), 550

    def text(x, y, value, size=10, bold=False, align="left"):
        page.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        {"left": page.drawString, "right": page.drawRightString}[align](x, y, value)

    if layout == "modern":
        page.setFillColor(colour)
        page.rect(0, 770, 595, 72, fill=1, stroke=0)
        page.setFillColor(HexColor("#ffffff"))
    else:
        page.setFillColor(colour)
    text(45, 795, inv["supplier_name"], 18, True)
    text(right, 795, "INVOICE" if layout == "handbill" else "TAX INVOICE", 11, True, "right")
    page.setFillColor(HexColor("#222222"))
    text(45, 748, f"GSTIN: {inv['supplier_gstin']}")
    text(45, 725, "Billed to", 9, True)
    text(45, 711, BUYER)
    y = 748
    for label, value in [(style["number"], inv["invoice_number"]),
                         (style["date"], date.fromisoformat(inv["invoice_date"]).strftime(style["fmt"])),
                         (style["po"], inv["po_number"])]:
        if value:
            text(360, y, f"{label} {value}")
        y -= 16
    page.setStrokeColor(colour)
    page.line(45, 685, right, 685)
    columns = [(45, "Code", "left"), (110, "Description", "left"), (345, "Qty", "right"), (415, "Rate", "right"),
               (460, "GST", "right"), (right, "Amount", "right")]
    if not style["codes"]:
        columns = [(45, "Particulars", "left")] + columns[2:]
    for x, name, align in columns:
        text(x, 670, name, 9, True, align)
    page.line(45, 663, right, 663)
    y = 645
    for line in inv["lines"]:
        cells = [line["item_code"], line["description"], line["quantity"], indian(line["unit_price"]),
                 f"{line['gst_rate']}%", indian(line["amount"])]
        for (x, _, align), value in zip(columns, cells if style["codes"] else cells[1:], strict=True):
            text(x, y, value, 10, False, align)
        y -= 20
    page.line(45, y + 6, right, y + 6)
    for label, value, bold in [(style["sub"], inv["subtotal"], False), (style["tax"], inv["tax_total"], False),
                               (style["total"], inv["total"], True)]:
        y -= 14
        text(right, y, f"{label} {indian(value)}", 11 if bold else 10, bold, "right")
        y -= 4
    text(45, y - 40, "Payment details", 9, True)
    text(45, y - 55, f"{style['bank']} {inv['bank_account']}")
    text(45, 40, "Made-up invoice for a software demo. Not a request for payment.", 8)
    page.save()
    return out.getvalue()


def scan(pdf_bytes: bytes, rng: random.Random) -> bytes:
    """Turn a clean PDF into something like a phone scan: tilted, grey, slightly blurred, noisy."""
    pdf = pdfium.PdfDocument(pdf_bytes)
    img = pdf[0].render(scale=2).to_pil().convert("L")
    pdf.close()
    img = img.rotate(rng.uniform(-1.5, 1.5), fillcolor=235, resample=Image.Resampling.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(0.8))
    noise = Image.frombytes("L", img.size, rng.randbytes(img.width * img.height))
    img = Image.blend(img, noise, 0.10)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=60)
    return out.getvalue()


def save(folder: Path, name: str, inv: dict, layout: str, as_scan: bool, rng) -> str:
    content = draw(inv, layout)
    path = folder / f"{name}.{'jpg' if as_scan else 'pdf'}"
    path.write_bytes(scan(content, rng) if as_scan else content)
    return path.name


def make_demo():
    """A small, fixed set of stories. Orders for the "try it" files are included too."""
    folder = ROOT / "data" / "samples"
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(11)
    queue = ["CLEAN", "PRICE_TOO_HIGH", "BANK_CHANGED", "NOT_RECEIVED", "CLEAN", "DUPLICATE", "WRONG_TAX", "NO_ORDER",
             "MANAGER_APPROVAL", "NOT_ORDERED", "ORDER_NOT_APPROVED"]
    try_it = [("CLEAN", "A correct invoice", "classic", False),
              ("PRICE_TOO_HIGH", "Overcharged, unusual layout", "handbill", False),
              ("BANK_CHANGED", "A scan with a changed bank account", "modern", True)]
    orders, entries, first = [], [], None
    for n, scenario in enumerate(queue):
        case = make_case(rng, n, scenario)
        if scenario == "DUPLICATE":   # a second copy of the first invoice, with the number typed differently
            case["answers"] = dict(first["answers"], invoice_number=first["answers"]["invoice_number"].replace("/", "-"))
        else:
            orders.append(case["order"])
        first = first or case
        layout = list(LAYOUTS)[n % 3]
        file = save(folder, f"queue-{n + 1:02d}", case["answers"], layout, scenario in ("NOT_RECEIVED", "NO_ORDER"), rng)
        entries.append(dict(file=file, queue=True, answers=case["answers"]))
    for n, (scenario, label, layout, as_scan) in enumerate(try_it):
        case = make_case(rng, 40 + n, scenario)
        orders.append(case["order"])
        entries.append(dict(file=save(folder, f"try-{n + 1}", case["answers"], layout, as_scan, rng), queue=False, label=label))
    (folder / "index.json").write_text(json.dumps(entries, indent=1))
    (ROOT / "data" / "reference.json").write_text(json.dumps(dict(suppliers=SUPPLIERS, orders=orders), indent=1))
    print(f"{len(entries)} demo files, {len(orders)} orders")


def make_evals():
    folder = ROOT / "evals" / "files"
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(2027)
    cases = []
    for n in range(4 * len(SCENARIOS)):
        case = make_case(rng, 100 + n, SCENARIOS[n % len(SCENARIOS)])
        layout, as_scan = rng.choice(list(LAYOUTS)), n % 3 == 2
        case.update(file=save(folder, f"case-{n + 1:02d}", case["answers"], layout, as_scan, rng), layout=layout, scan=as_scan)
        if layout == "handbill":      # codes are not printed, so a perfect reader returns none
            for line in case["answers"]["lines"]:
                line["item_code"] = None
        cases.append(case)
    (folder / "answers.json").write_text(json.dumps(cases, indent=1))
    print(f"{len(cases)} test invoices")


if __name__ == "__main__":
    make_evals() if sys.argv[1:] == ["evals"] else make_demo()
