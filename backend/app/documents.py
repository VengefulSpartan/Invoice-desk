"""Everything that opens a file: type and size checks, text, page pictures and highlight boxes."""
import io
import re
import threading
from datetime import date
from decimal import Decimal

import pypdfium2 as pdfium
from PIL import Image

from . import config
from .checks import rupees
from .models import HEADER_FIELDS, Invoice

_pdfium = threading.Lock()   # the PDF library must only be used by one thread at a time
Image.MAX_IMAGE_PIXELS = 25_000_000
SCALE = 1.6                  # preview pixels per PDF point


class BadFile(ValueError):
    """The message is safe to show to the user."""


def check_file(content: bytes) -> str:
    """Return the real file type, judged by the content and not by the file name."""
    if len(content) > config.MAX_FILE_BYTES:
        raise BadFile("That file is larger than 3 MB.")
    if content.startswith(b"%PDF-"):
        try:
            with _pdfium:
                pdf = pdfium.PdfDocument(content)
                pages = len(pdf)
                pdf.close()
        except pdfium.PdfiumError:
            raise BadFile("That PDF could not be opened. It may be damaged or password protected.") from None
        if not 1 <= pages <= config.MAX_PAGES:
            raise BadFile(f"Please upload an invoice of at most {config.MAX_PAGES} pages.")
        return "application/pdf"
    try:
        with Image.open(io.BytesIO(content), formats=["PNG", "JPEG"]) as img:
            kind = img.format
            img.load()
    except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise BadFile("Please upload a PDF, PNG or JPG file.") from None
    return f"image/{kind.lower()}"


def text_of(content: bytes, mime: str) -> str:
    """The text inside a PDF. Pictures and scanned PDFs return an empty string."""
    if mime != "application/pdf":
        return ""
    with _pdfium:
        pdf = pdfium.PdfDocument(content)
        try:
            text = "\n".join(page.get_textpage().get_text_range() for page in pdf)
        finally:
            pdf.close()
    return text.replace("\r\n", "\n").strip()


def written_forms(value) -> list[str]:
    """The ways a value may be printed: 123456.5 can appear as 1,23,456.50 or 123,456.50."""
    if isinstance(value, Decimal):
        forms = [rupees(value).replace("₹", ""), f"{value:,.2f}", f"{value:.2f}"]
        return list(dict.fromkeys(forms + ([f"{value:.0f}"] if value == value.to_integral() else [])))
    if isinstance(value, date):
        return [value.strftime(f) for f in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%d-%b-%Y")]
    return [str(value)]


def appears(value, text: str) -> bool:
    squash = lambda s: re.sub(r"\s+", " ", s).lower()  # noqa: E731
    return any(re.search(rf"(?<![\w.,]){re.escape(squash(form))}(?![\w]|[.,]\d)", squash(text))
               for form in written_forms(value))


def unverified_fields(inv: Invoice, text: str) -> list[str]:
    """Header values that the reader returned but the document text does not contain."""
    if not text:
        return []
    return [f for f in HEADER_FIELDS if getattr(inv, f) not in (None, "") and not appears(getattr(inv, f), text)]


def preview(content: bytes, mime: str) -> bytes:
    """All pages as one PNG, stacked from top to bottom."""
    if mime != "application/pdf":
        with Image.open(io.BytesIO(content)) as img:
            pages = [img.convert("RGB")]
    else:
        with _pdfium:
            pdf = pdfium.PdfDocument(content)
            try:
                # very large pages are drawn smaller, so one file cannot use up the memory
                pages = [page.render(scale=min(SCALE, 2000 / max(page.get_size()))).to_pil().convert("RGB")
                         for page in pdf]
            finally:
                pdf.close()
    sheet = Image.new("RGB", (max(p.width for p in pages), sum(p.height for p in pages)), "white")
    y = 0
    for page in pages:
        sheet.paste(page, (0, y))
        y += page.height
    sheet.thumbnail((1400, 6000))
    out = io.BytesIO()
    sheet.save(out, "PNG", optimize=False)
    return out.getvalue()


def highlight_boxes(content: bytes, mime: str, inv: Invoice) -> dict[str, dict]:
    """Where each value sits on the preview, as fractions of its size. Digital PDFs only."""
    if mime != "application/pdf":
        return {}
    wanted = {f: written_forms(getattr(inv, f)) for f in HEADER_FIELDS if getattr(inv, f) not in (None, "")}
    boxes: dict[str, dict] = {}
    with _pdfium:
        pdf = pdfium.PdfDocument(content)
        try:
            sizes = [page.get_size() for page in pdf]
            width, height = max(w for w, _ in sizes), sum(h for _, h in sizes)
            top = 0.0
            for page, (_, page_height) in zip(pdf, sizes, strict=True):
                text = page.get_textpage()

                def find(forms, last=False, text=text, top=top, page_height=page_height):
                    for form in forms:
                        search, hit, found = text.search(form, match_whole_word=True), None, None
                        while hit := search.get_next():
                            found = hit
                            if not last:
                                break
                        if found:
                            chars = [text.get_charbox(i) for i in range(found[0], found[0] + found[1])]
                            left, right = min(c[0] for c in chars), max(c[2] for c in chars)
                            low, high = min(c[1] for c in chars), max(c[3] for c in chars)
                            return {"x": left / width, "y": (top + page_height - high) / height,
                                    "w": (right - left) / width, "h": (high - low) / height}
                    return None

                for name, forms in wanted.items():
                    if name not in boxes and (box := find(forms, last=name == "total")):
                        boxes[name] = box
                for i, line in enumerate(inv.lines):
                    if f"lines.{i}" not in boxes and line.description and (box := find([line.description])):
                        boxes[f"lines.{i}"] = {**box, "x": 0.05, "w": 0.9}   # the whole row
                top += page_height
        finally:
            pdf.close()
    return boxes
