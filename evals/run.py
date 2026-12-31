"""Scores the reader and the checks on 68 made-up invoices with known answers.

    python -m tools.make_data evals     first, make the files
    python -m evals.run rules           no AI (the baseline)
    python -m evals.run gemini          needs GEMINI_API_KEY and DATABASE_URL, costs a few cents
    python -m evals.run answers         checks only, given perfect reading

Results are printed and saved to evals/results-<reader>.json.
"""
import json
import sys
import time
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

from backend.app import ai, documents, read_rules
from backend.app.checks import Known, run_checks
from backend.app.models import HEADER_FIELDS, Invoice

HERE = Path(__file__).parent
MIME = {".pdf": "application/pdf", ".jpg": "image/jpeg"}


def read(reader: str, case: dict) -> Invoice:
    path = HERE / "files" / case["file"]
    content, mime = path.read_bytes(), MIME[path.suffix]
    if reader == "answers":
        return Invoice.model_validate(case["answers"])
    if reader == "rules":
        text = documents.text_of(content, mime)
        return read_rules.read(text) if text else Invoice()
    return ai.read_invoice(content, mime)


def known_for(case: dict, suppliers: list) -> Known:
    order = case["order"]
    lines = {x["item_code"]: {k: v if k in ("item_code", "description") else Decimal(v) for k, v in x.items()}
             for x in order["lines"]}
    names = {s["id"]: s["name"] for s in suppliers}
    gstin = case["answers"]["supplier_gstin"]
    return Known(supplier=next((s for s in suppliers if s["gstin"] == gstin), None),
                 order=None if case["answers"]["po_number"] is None else
                 dict(order, lines=lines, supplier_name=names[order["supplier_id"]]),
                 others=case["earlier"], today=date(2026, 12, 31))


def score_fields(got: Invoice, want: Invoice):
    """Yield (field, correct?) for each header value and each value on each line."""
    for name in HEADER_FIELDS:
        yield name, getattr(got, name) == getattr(want, name)
    for i, line in enumerate(want.lines):
        mine = got.lines[i] if i < len(got.lines) else None
        for name in type(line).model_fields:
            yield f"line {name}", mine is not None and getattr(mine, name) == getattr(line, name)
    for _ in got.lines[len(want.lines):]:
        yield "extra line", False


def main(reader: str):
    cases = json.loads((HERE / "files" / "answers.json").read_text())
    suppliers = json.loads((HERE.parent / "data" / "reference.json").read_text())["suppliers"]
    groups, by_field, wrong = {"digital": Counter(), "scan": Counter()}, {}, []
    tp = fp = fn = perfect = failed = 0
    started = time.time()
    for case in cases:
        want = Invoice.model_validate(case["answers"])
        try:
            got = read(reader, case)
        except ai.AIUnavailable as error:
            failed += 1
            print(f"{case['file']}: {error}")
            got = Invoice()
        marks = list(score_fields(got, want))
        for name, ok in marks:
            groups["scan" if case["scan"] else "digital"][ok] += 1
            by_field.setdefault(name, Counter())[ok] += 1
        perfect += all(ok for _, ok in marks)
        found = {p.code for p in run_checks(got, known_for(case, suppliers))}
        expected = set(case["expected"])
        tp, fp, fn = tp + len(found & expected), fp + len(found - expected), fn + len(expected - found)
        if found != expected:
            wrong.append(dict(file=case["file"], expected=sorted(expected), found=sorted(found)))
    rate = lambda c: round(100 * c[True] / max(c.total(), 1), 1)  # noqa: E731
    result = dict(
        reader=reader, model=ai.config.GEMINI_MODEL if reader == "gemini" else None, invoices=len(cases),
        failed_reads=failed, field_accuracy=rate(groups["digital"] + groups["scan"]),
        field_accuracy_digital=rate(groups["digital"]), field_accuracy_scan=rate(groups["scan"]),
        invoices_fully_correct=perfect, seconds_per_invoice=round((time.time() - started) / len(cases), 2),
        exceptions=dict(planted=tp + fn, found=tp, missed=fn, false_alarms=fp),
        accuracy_by_field={k: rate(v) for k, v in by_field.items()}, wrong_exceptions=wrong)
    (HERE / f"results-{reader}.json").write_text(json.dumps(result, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != "wrong_exceptions"}, indent=1))


if __name__ == "__main__":
    if sys.argv[1:] not in (["rules"], ["gemini"], ["answers"]):
        sys.exit(__doc__)
    main(sys.argv[1])
