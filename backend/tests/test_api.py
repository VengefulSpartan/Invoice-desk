"""The whole app through its web API."""
import io
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.app import ai, assistant, config, db, seed, workflow
from backend.app.checks import rupees

from .conftest import MANAGER, find


def test_new_visitor_gets_a_queue_with_each_story(visitor):
    codes = {p["code"] for row in visitor.get("/api/invoices").json() for p in row["problems"]}
    assert {"PRICE_TOO_HIGH", "BANK_CHANGED", "NOT_RECEIVED", "DUPLICATE", "WRONG_TAX", "NO_ORDER", "MANAGER_APPROVAL",
            "NOT_ORDERED", "ORDER_NOT_APPROVED"} <= codes
    assert find(visitor, status="ready")


def test_visitors_cannot_see_or_change_each_others_invoices(visitor, server):
    other = TestClient(server)
    other.post("/api/session")
    mine = find(visitor)["id"]
    assert other.get(f"/api/invoices/{mine}").status_code == 404
    assert other.get(f"/api/invoices/{mine}/preview.png").status_code == 404
    assert other.post(f"/api/invoices/{mine}/approve").status_code == 404
    assert TestClient(server).get("/api/invoices").status_code == 401


def test_approve_and_export_once(visitor):
    inv = find(visitor)
    assert visitor.post(f"/api/invoices/{inv['id']}/export").status_code == 400
    assert visitor.post(f"/api/invoices/{inv['id']}/approve").status_code == 200
    first, second = (visitor.post(f"/api/invoices/{inv['id']}/export").json() for _ in range(2))
    assert first == second and len(visitor.get("/api/export").json()) == 1
    side = lambda s: sum(Decimal(e.get(s, 0)) for e in first["entries"])  # noqa: E731
    assert side("debit") == side("credit") == Decimal(inv["data"]["total"])
    assert "Purchases" in visitor.get("/api/export?format=csv").text


def test_problem_must_be_resolved_before_approval(visitor):
    inv = find(visitor, "PRICE_TOO_HIGH")
    problem = inv["problems"][0]["id"]
    accept = f"/api/invoices/{inv['id']}/problems/{problem}/accept"
    assert visitor.post(f"/api/invoices/{inv['id']}/approve").status_code == 409
    assert visitor.post(accept, json={"reason": "agreed by phone"}).status_code == 400          # clerk
    assert visitor.post(accept, json={"reason": ""}, headers=MANAGER).status_code == 400
    assert visitor.post(accept, json={"reason": "agreed by phone"}, headers=MANAGER).status_code == 200
    assert visitor.post(f"/api/invoices/{inv['id']}/approve").status_code == 200


def test_duplicate_cannot_be_accepted_but_clears_when_the_first_is_rejected(visitor):
    inv = find(visitor, "DUPLICATE")
    url = f"/api/invoices/{inv['id']}"
    assert visitor.post(f"{url}/problems/{inv['problems'][0]['id']}/accept", json={"reason": "fine"}, headers=MANAGER).status_code == 400
    first = min(r["id"] for r in visitor.get("/api/invoices").json())
    assert visitor.post(f"/api/invoices/{first}/reject", json={"reason": "wrong copy"}).status_code == 200
    assert visitor.get(url).json()["status"] == "ready"


def test_correction_reruns_checks_and_keeps_the_original_reading(visitor):
    inv = find(visitor, "WRONG_TAX")
    url = f"/api/invoices/{inv['id']}"
    right = str(Decimal(inv["data"]["tax_total"]) - 250)
    assert visitor.post(f"{url}/correct", json={"field": "tax_total", "value": right}).status_code == 200
    assert [p["code"] for p in visitor.get(url).json()["problems"]] == ["WRONG_AMOUNT"]        # total no longer adds up
    visitor.post(f"{url}/correct", json={"field": "total", "value": str(Decimal(inv["data"]["total"]) - 250)})
    after = visitor.get(url).json()
    assert after["status"] == "ready" and after["read_data"] == inv["read_data"]


@pytest.mark.parametrize("field,value", [("total", "abc"), ("total", "1e999999"), ("total", "NaN"), ("invoice_date", "yesterday"),
                                         ("status", "approved"), ("lines.99.amount", "1"), ("lines.0.nope", "1"), ("lines", "x")])
def test_bad_corrections_are_refused(visitor, field, value):
    inv = find(visitor)
    assert visitor.post(f"/api/invoices/{inv['id']}/correct", json={"field": field, "value": value}).status_code == 400


def test_a_line_the_reader_missed_can_be_added(visitor):
    inv = find(visitor)
    url, n = f"/api/invoices/{inv['id']}", len(inv["data"]["lines"])
    assert visitor.post(f"{url}/correct", json={"field": f"lines.{n}.description", "value": "New item"}).status_code == 200
    after = visitor.get(url).json()
    assert len(after["data"]["lines"]) == n + 1 and "MISSING_FIELD" in {p["code"] for p in after["problems"]}


def test_acceptance_is_dropped_when_the_facts_change(visitor):
    inv = find(visitor, "BANK_CHANGED")
    url = f"/api/invoices/{inv['id']}"
    visitor.post(f"{url}/problems/{inv['problems'][0]['id']}/accept", json={"reason": "called them"}, headers=MANAGER)
    assert visitor.get(url).json()["status"] == "ready"
    visitor.post(f"{url}/correct", json={"field": "bank_account", "value": "123456789012"})
    assert visitor.get(url).json()["status"] == "review"


def test_two_approvals_at_once_cannot_pay_for_the_same_delivery(visitor):
    """Two invoices for one delivery are both "ready". Only one may be approved."""
    workspace = visitor.cookies["workspace"]
    first = next(s for s in seed.samples() if s["file"] == "queue-05.pdf")["answers"]
    with db.connect() as conn:
        workflow.lock(conn, workspace)
        ids = workflow.add_samples(conn, workspace, [
            {"file": "queue-05.pdf", "mime": "application/pdf",
             "answers": {**first, "invoice_number": f"X-{n}", "invoice_date": f"2026-{n}-01"}} for n in (10, 11)])
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda i: visitor.post(f"/api/invoices/{i}/approve").status_code, ids))
    assert sorted(codes) == [200, 409]


def test_audit_log_detects_an_edit(visitor):
    inv = find(visitor)
    visitor.post(f"/api/invoices/{inv['id']}/approve")
    log = visitor.get("/api/audit").json()
    assert log["intact"] and log["rows"][0]["action"] == "approved"
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET actor = 'Manager' WHERE id = %s", (log["rows"][0]["id"],))
    assert visitor.get("/api/audit").json()["intact"] is False


# ---- Reading files ------------------------------------------------------------------------------------

def test_without_ai_a_known_layout_is_read_by_rules_and_a_scan_is_refused(visitor):
    done = visitor.post("/api/samples/try-1.pdf")
    inv = visitor.get(f"/api/invoices/{done.json()['id']}").json()
    assert inv["reader"] == "rules" and inv["status"] == "ready" and "total" in inv["boxes"]
    scan = visitor.get(f"/api/invoices/{visitor.post('/api/samples/try-3.jpg').json()['id']}").json()
    assert scan["status"] == "failed" and "not switched on" in scan["read_error"]
    assert visitor.post(f"/api/invoices/{scan['id']}/approve").status_code == 400
    assert visitor.post("/api/samples/reference.json").status_code == 404


@pytest.mark.parametrize("name,content", [("a.pdf", b"hello"), ("a.pdf", b"%PDF-1.7 broken"), ("a.svg", b"<svg/>"),
                                          ("big.pdf", b"%PDF-" + b"0" * (3 * 1024 * 1024))])
def test_bad_files_are_refused(visitor, name, content):
    assert visitor.post("/api/invoices", files={"file": (name, content)}).status_code == 400


def test_upload_limit(visitor, monkeypatch):
    monkeypatch.setattr(config, "UPLOADS_PER_WORKSPACE", 1)
    assert visitor.post("/api/samples/try-1.pdf").status_code == 202
    assert visitor.post("/api/samples/try-1.pdf").status_code == 400


class FakeGemini:
    """Stands in for the Gemini client and replays prepared replies."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.interactions = self

    def create(self, **request):
        self.requests.append(json.loads(json.dumps(request)))
        text, calls = self.replies.pop(0)
        steps = [SimpleNamespace(type="function_call", id=f"c{i}", name=n, arguments=a,
                                 model_dump=lambda n=n, a=a, i=i, **_: {"type": "function_call", "id": f"c{i}", "name": n, "arguments": a})
                 for i, (n, a) in enumerate(calls)]
        return SimpleNamespace(steps=steps, output_text=text, usage=SimpleNamespace(
            total_input_tokens=1000, total_output_tokens=100, total_thought_tokens=0))


@pytest.fixture
def gemini(monkeypatch):
    def install(*replies):
        fake = FakeGemini(*replies)
        monkeypatch.setattr(config, "GEMINI_API_KEY", "test")
        monkeypatch.setattr(ai, "_client", fake)
        return fake
    return install


READING = dict(invoice_number="T-1", invoice_date="2026-12-05", supplier_name="Kaveri Packaging", supplier_gstin="21ZZZZZ0002Z1Z2",
               po_number=None, bank_account=None, subtotal="1,000.00", tax_total="180.00", total="1,180.00",
               lines=[dict(item_code=None, description="Tape", quantity="10", unit_price="100.00", gst_rate="18%", amount="1,000.00")])


def picture():
    out = io.BytesIO()
    Image.new("RGB", (400, 600), "white").save(out, "PNG")
    return {"file": ("photo.png", out.getvalue())}


def test_gemini_reading_is_converted_stored_and_costed(visitor, gemini):
    fake = gemini((json.dumps(READING), []))
    done = visitor.post("/api/invoices", files=picture())
    inv = visitor.get(f"/api/invoices/{done.json()['id']}").json()
    assert inv["reader"] == "gemini" and Decimal(inv["data"]["total"]) == 1180
    assert {p["code"] for p in inv["problems"]} == {"NO_ORDER", "SCAN"}
    assert fake.requests[0]["store"] is False
    with db.connect() as conn:
        assert conn.execute("SELECT cost_usd FROM ai_usage ORDER BY id DESC LIMIT 1").fetchone()["cost_usd"] == Decimal("0.0004")
    assert visitor.get(f"/api/invoices/{inv['id']}/preview.png").content.startswith(b"\x89PNG")


def test_value_that_is_not_on_the_document_is_flagged(visitor, gemini):
    gemini((json.dumps({**READING, "total": "9,999.00"}), []))
    inv = visitor.get(f"/api/invoices/{visitor.post('/api/samples/try-1.pdf').json()['id']}").json()
    assert "total" in {p["field"] for p in inv["problems"] if p["code"] == "UNVERIFIED_VALUE"}


def test_broken_reply_falls_back_to_rules(visitor, gemini):
    gemini(("not json", []))
    inv = visitor.get(f"/api/invoices/{visitor.post('/api/samples/try-1.pdf').json()['id']}").json()
    assert inv["reader"] == "rules"


def test_daily_budget_stops_ai(visitor, gemini, monkeypatch):
    fake = gemini(("hi", []))
    monkeypatch.setattr(config, "DAILY_AI_BUDGET_USD", Decimal(0))
    assert visitor.post("/api/chat", json={"question": "hi"}).status_code == 503
    assert fake.requests == []


# ---- Chat ---------------------------------------------------------------------------------------------

def test_chat_looks_up_records(visitor, gemini):
    inv = find(visitor, "BANK_CHANGED")
    total = rupees(Decimal(inv["data"]["total"]))
    fake = gemini(("", [("get_invoice", {"id": inv["id"]})]), (f"#{inv['id']} for {total} has a changed bank account.", []))
    assert "changed bank account" in visitor.post("/api/chat", json={"question": "what is wrong?"}).json()["reply"]
    assert inv["data"]["bank_account"] in fake.requests[1]["input"][-1]["result"][0]["text"]


def test_chat_blocks_an_invented_amount(visitor, gemini):
    gemini(("You owe ₹4,56,789.00 in total.", []))
    assert "could not find in the records" in visitor.post("/api/chat", json={"question": "what do I owe?"}).json()["reply"]


def test_chat_cannot_reach_another_visitor_or_run_unknown_tools(visitor, server):
    other = TestClient(server)
    other.post("/api/session")
    theirs = find(other)["id"]
    mine = visitor.cookies["workspace"]
    assert "error" in assistant.run_lookup(mine, "get_invoice", {"id": theirs})
    assert "error" in assistant.run_lookup(mine, "approve", {"id": theirs})
    assert "error" in assistant.run_lookup(mine, "get_invoice", {"id": "1; drop table"})
    assert set(assistant.LOOKUPS) == {t["name"] for t in assistant.TOOLS}


def test_supplier_email_never_reveals_the_bank_account_on_file(visitor):
    inv = find(visitor, "BANK_CHANGED")
    draft = visitor.get(f"/api/invoices/{inv['id']}/email").json()
    with db.connect() as conn:
        ours = conn.execute("SELECT bank_account FROM suppliers WHERE gstin = %s", (inv["data"]["supplier_gstin"],)).fetchone()
    assert ours["bank_account"] not in draft["body"] and draft["writer"] == "template"
