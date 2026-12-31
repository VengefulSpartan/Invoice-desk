"""The rules on their own, without a database."""
import random
from datetime import date
from decimal import Decimal

import pytest

from backend.app.checks import Known, run_checks, rupees, same_number
from backend.app.models import Invoice
from evals.run import known_for
from tools.make_data import SCENARIOS, SUPPLIERS, make_case


def problems_for(case, **changes):
    known = known_for(case, SUPPLIERS)
    for k, v in changes.items():
        setattr(known, k, v)
    return run_checks(Invoice.model_validate(case["answers"]), known)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_each_planted_mistake_is_the_only_one_found(scenario):
    for seed in range(20):
        case = make_case(random.Random(seed), seed, scenario)
        assert {p.code for p in problems_for(case)} == set(case["expected"])


def test_overcharge_is_worked_out_with_gst():
    case = make_case(random.Random(1), 1, "CLEAN")
    line = case["answers"]["lines"][0]
    case["order"]["lines"][0]["unit_price"] = str(Decimal(line["unit_price"]) - 100)
    problem = next(p for p in problems_for(case) if p.code == "PRICE_TOO_HIGH")
    assert problem.impact == 100 * Decimal(line["quantity"]) * (1 + Decimal(line["gst_rate"]) / 100)


def test_quantity_already_billed_counts_against_the_delivery():
    case = make_case(random.Random(2), 2, "CLEAN")
    code = case["order"]["lines"][0]["item_code"]
    assert [p.code for p in problems_for(case, already_billed={code: Decimal(1)})] == ["NOT_RECEIVED"]


def test_lines_without_codes_are_matched_by_description():
    case = make_case(random.Random(3), 3, "CLEAN")
    for line in case["answers"]["lines"]:
        line["item_code"] = None
    assert problems_for(case) == []


def test_rejected_copy_does_not_count_as_duplicate():
    case = make_case(random.Random(4), 4, "DUPLICATE")
    case["earlier"][0]["status"] = "rejected"
    assert problems_for(case) == []


def test_empty_invoice_does_not_crash():
    assert {p.code for p in run_checks(Invoice(), Known())} == {"MISSING_FIELD", "NO_ORDER"}


def test_future_date():
    case = make_case(random.Random(5), 5, "CLEAN")
    assert [p.code for p in problems_for(case, today=date(2026, 1, 1))] == ["FUTURE_DATE"]


def test_formats():
    assert rupees(Decimal("12345678.5")) == "₹1,23,45,678.50"
    assert rupees(Decimal("999")) == "₹999.00"
    assert same_number("INV-0042", "inv 0042") and not same_number("INV-42", "INV-43") and not same_number(None, "")
