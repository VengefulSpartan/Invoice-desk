"""The web API. Routes only check the request and call workflow, documents or ai."""
import csv
import io
import logging
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ai, assistant, audit, config, db, documents, read_rules, seed, workflow
from .models import Invoice

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.pool.open()
    db.create_tables()
    with db.connect() as conn:
        seed.load_reference(conn)
    yield
    db.pool.close()


app = FastAPI(title="Invoice Desk", lifespan=lifespan)


@app.exception_handler(workflow.NotFound)
def not_found(_: Request, error):
    return JSONResponse({"detail": str(error)}, 404)


@app.exception_handler(workflow.NotAllowed)
@app.exception_handler(documents.BadFile)
def not_allowed(_: Request, error):
    return JSONResponse({"detail": str(error)}, 400)


@app.exception_handler(ai.AIUnavailable)
def ai_unavailable(_: Request, error):
    return JSONResponse({"detail": str(error)}, 503)


@app.middleware("http")
async def safe_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/docs"):
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
    return response


# ---- Who is asking ----------------------------------------------------------------------------

def current_workspace(workspace: Annotated[UUID | None, Cookie()] = None) -> UUID:
    if workspace:
        with db.connect() as conn:
            if conn.execute("SELECT 1 FROM workspaces WHERE id = %s AND created_at > now() - make_interval(hours => %s)",
                            (workspace, config.WORKSPACE_HOURS)).fetchone():
                return workspace
    raise HTTPException(401, "Start a demo workspace first.")


def current_actor(x_role: Annotated[Literal["clerk", "manager"], Header()] = "clerk") -> str:
    """Demo only: the visitor picks the role. A real system would take it from the login."""
    return workflow.ROLES[x_role]


Workspace = Annotated[UUID, Depends(current_workspace)]
Actor = Annotated[str, Depends(current_actor)]


@app.get("/api/health")
def health():
    """Does not touch the database: a check every minute would keep a free Neon database awake all month."""
    return {"ok": True}


@app.post("/api/session")
def start_session(response: Response, fresh: bool = False, workspace: Annotated[str | None, Cookie()] = None):
    """Return the visitor's workspace, or make a new one. fresh=true starts the demo again."""
    if not fresh:
        try:
            return {"workspace": current_workspace(UUID(workspace or "")), "ai": ai.status()}
        except (ValueError, HTTPException):
            pass
    with db.connect() as conn:
        workspace_id = seed.new_workspace(conn)
    response.set_cookie("workspace", str(workspace_id), max_age=config.WORKSPACE_HOURS * 3600,
                        httponly=True, samesite="lax", secure=config.SECURE_COOKIE)
    return {"workspace": workspace_id, "ai": ai.status()}


# ---- Looking ------------------------------------------------------------------------------------

@app.get("/api/invoices")
def list_invoices(workspace: Workspace):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT i.id, i.status, i.filename, i.data->>'supplier_name' AS supplier, i.data->>'invoice_number' AS number, "
            "i.data->>'invoice_date' AS date, (i.data->>'total')::numeric AS total, "
            "coalesce(jsonb_agg(jsonb_build_object('code', p.code, 'title', p.title, 'severity', p.severity) ORDER BY p.severity, p.id) "
            " FILTER (WHERE p.id IS NOT NULL AND p.accepted_by IS NULL), '[]') AS problems, "
            "coalesce(max(p.impact) FILTER (WHERE p.accepted_by IS NULL), 0) AS impact "
            "FROM invoices i LEFT JOIN problems p ON p.invoice_id = i.id WHERE i.workspace_id = %s "
            "GROUP BY i.id ORDER BY i.id DESC", (workspace,)).fetchall()
    return rows


@app.get("/api/invoices/{invoice_id}")
def show_invoice(invoice_id: int, workspace: Workspace):
    with db.connect() as conn:
        row = workflow.get(conn, workspace, invoice_id)
        problems = conn.execute("SELECT * FROM problems WHERE invoice_id = %s ORDER BY severity, impact DESC, id", (invoice_id,)).fetchall()
        order = workflow.get_order(conn, row["data"]["po_number"])
        posting = conn.execute("SELECT voucher FROM erp_postings WHERE invoice_id = %s", (invoice_id,)).fetchone()
    content, mime = file_of(row)
    return {"id": row["id"], "status": row["status"], "filename": row["filename"], "reader": row["reader"],
            "data": row["data"], "read_data": row["read_data"], "problems": problems,
            "boxes": documents.highlight_boxes(content, mime, Invoice.model_validate(row["read_data"])),
            "order": order and {**order, "lines": list(order["lines"].values())},
            "voucher": posting and posting["voucher"]}


def file_of(row) -> tuple[bytes, str]:
    return seed.sample_file(row["sample"]) if row["sample"] else (bytes(row["content"]), row["mime"])


@lru_cache(maxsize=32)
def sample_preview(name: str) -> bytes:
    return documents.preview(*seed.sample_file(name))


@app.get("/api/invoices/{invoice_id}/preview.png")
def preview(invoice_id: int, workspace: Workspace):
    with db.connect() as conn:
        row = workflow.get(conn, workspace, invoice_id)
    png = sample_preview(row["sample"]) if row["sample"] else documents.preview(bytes(row["content"]), row["mime"])
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/audit")
def show_audit(workspace: Workspace):
    with db.connect() as conn:
        return audit.read(conn, workspace)


# ---- Adding an invoice -----------------------------------------------------------------------------

def read_document(content: bytes, mime: str, workspace) -> tuple[Invoice, str, list[str]]:
    """Use Gemini if it is available. Otherwise read digital PDFs with rules."""
    text = documents.text_of(content, mime)
    try:
        invoice, reader = ai.read_invoice(content, mime, workspace), "gemini"
    except ai.AIUnavailable:
        if not text:
            raise
        invoice, reader = read_rules.read(text), "rules"
    return invoice, reader, documents.unverified_fields(invoice, text)


def count_upload(workspace):
    """Counted before reading, so parallel uploads cannot slip past the limit."""
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(3)")
        used = conn.execute("SELECT count(*) FILTER (WHERE workspace_id = %s) AS mine, "
                            "count(*) FILTER (WHERE at > now() - interval '1 day') AS today FROM upload_events",
                            (workspace,)).fetchone()
        if used["mine"] >= config.UPLOADS_PER_WORKSPACE or used["today"] >= config.UPLOADS_PER_DAY:
            raise workflow.NotAllowed("The upload limit for this demo has been reached. Please try again tomorrow.")
        conn.execute("INSERT INTO upload_events (workspace_id) VALUES (%s)", (workspace,))


def add_document(content: bytes, filename: str, workspace, actor, sample=None):
    mime = documents.check_file(content)
    count_upload(workspace)
    invoice, reader, unverified = read_document(content, mime, workspace)   # slow, so not inside a transaction
    with db.connect() as conn:
        workflow.lock(conn, workspace)
        return {"id": workflow.add_invoice(conn, workspace, actor, invoice, filename=filename, mime=mime, reader=reader,
                                           content=None if sample else content, sample=sample, unverified=unverified)}


@app.post("/api/invoices", status_code=201)
def upload(file: UploadFile, workspace: Workspace, actor: Actor):
    name = "".join(c for c in (file.filename or "invoice") if c.isprintable())[-80:]
    return add_document(file.file.read(config.MAX_FILE_BYTES + 1), name, workspace, actor)


@app.get("/api/samples")
def list_samples():
    return [{"file": s["file"], "label": s["label"]} for s in seed.samples() if not s["queue"]]


@app.post("/api/samples/{name}", status_code=201)
def try_sample(name: str, workspace: Workspace, actor: Actor):
    return add_document(seed.sample_file(name)[0], name, workspace, actor, sample=name)


# ---- Deciding ----------------------------------------------------------------------------------------

class Correction(BaseModel):
    field: str = Field(max_length=40)
    value: str | None = Field(None, max_length=200)


class Reason(BaseModel):
    reason: str = Field("", max_length=500)


@app.post("/api/invoices/{invoice_id}/correct")
def correct(invoice_id: int, body: Correction, workspace: Workspace, actor: Actor):
    with db.connect() as conn:
        workflow.lock(conn, workspace)
        workflow.correct(conn, workspace, actor, invoice_id, body.field, body.value)
    return {"ok": True}


@app.post("/api/invoices/{invoice_id}/problems/{problem_id}/accept")
def accept(invoice_id: int, problem_id: int, body: Reason, workspace: Workspace, actor: Actor):
    with db.connect() as conn:
        workflow.lock(conn, workspace)
        workflow.accept(conn, workspace, actor, invoice_id, problem_id, body.reason)
    return {"ok": True}


@app.post("/api/invoices/{invoice_id}/{action}")
def decide(invoice_id: int, action: Literal["approve", "reject", "wait", "export"], workspace: Workspace, actor: Actor,
           body: Reason | None = None):
    stopped = None
    with db.connect() as conn:
        workflow.lock(conn, workspace)
        match action:
            case "approve":
                stopped = workflow.approve(conn, workspace, actor, invoice_id)
            case "reject":
                workflow.reject(conn, workspace, actor, invoice_id, body.reason if body else "")
            case "wait":
                workflow.wait_for_supplier(conn, workspace, actor, invoice_id)
            case "export":
                return workflow.export(conn, workspace, actor, invoice_id)
    if stopped:
        raise HTTPException(409, stopped)
    return {"ok": True}


# ---- AI help --------------------------------------------------------------------------------------------

@app.get("/api/invoices/{invoice_id}/email")
def supplier_email(invoice_id: int, workspace: Workspace):
    """A draft for the user to copy. The app never sends email."""
    with db.connect() as conn:
        row = workflow.get(conn, workspace, invoice_id)
        problems = conn.execute("SELECT code, title, detail, suggestion FROM problems WHERE invoice_id = %s AND accepted_by IS NULL "
                                "AND code <> ALL(%s) ORDER BY id",
                                (invoice_id, ["SCAN", "MANAGER_APPROVAL", "UNVERIFIED_VALUE", "ORDER_NOT_APPROVED"])).fetchall()
        supplier = conn.execute("SELECT name, email FROM suppliers WHERE gstin = %s", (row["data"]["supplier_gstin"],)).fetchone()
    if not problems:
        raise workflow.NotAllowed("There is nothing to ask the supplier about.")
    number, name = row["data"]["invoice_number"] or "(no number)", supplier["name"] if supplier else "supplier"
    # The bank account on file must not be sent to whoever wrote a suspicious invoice.
    points = ["The bank account differs from our records. We will call you on the number we already have to confirm it."
              if p["code"] == "BANK_CHANGED" else p["detail"] for p in problems]
    try:
        body, writer = ai.draft_email({"supplier": name, "invoice_number": number, "problems": points}, workspace), "gemini"
        if assistant.amounts(body) - assistant.known_amounts(points):
            raise ai.AIUnavailable("The draft contained an amount that is not in the records.")
    except ai.AIUnavailable:
        writer = "template"
        body = (f"Hello {name},\n\nWe cannot process invoice {number} yet:\n" + "\n".join(f"- {p}" for p in points)
                + "\n\nPlease send a corrected invoice or a credit note, or let us know if we have missed something."
                  "\n\nThank you,\nAccounts Payable")
    return {"to": supplier["email"] if supplier else None, "subject": f"Question about invoice {number}", "body": body, "writer": writer}


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@app.post("/api/chat")
def chat(body: Question, workspace: Workspace):
    if ai.status() != "on":
        ai.client()      # explains that there is no key
        raise ai.AIUnavailable("The demo has used its AI budget for today. Please try again tomorrow.")
    with db.connect() as conn:
        workflow.lock(conn, workspace)
        rows = conn.execute("SELECT role, body FROM chat_messages WHERE workspace_id = %s ORDER BY id", (workspace,)).fetchall()
        if sum(r["role"] == "user" for r in rows) >= config.CHATS_PER_WORKSPACE:
            raise workflow.NotAllowed("The chat limit for this demo has been reached.")
        conn.execute("INSERT INTO chat_messages (workspace_id, role, body) VALUES (%s, 'user', %s)", (workspace, body.question))
    reply = assistant.answer(workspace, body.question, rows[-8:])
    with db.connect() as conn:
        conn.execute("INSERT INTO chat_messages (workspace_id, role, body) VALUES (%s, 'assistant', %s)", (workspace, reply))
    return {"reply": reply}


# ---- For the accounting system ------------------------------------------------------------------------------

@app.get("/api/export")
def export_all(workspace: Workspace, format: Literal["json", "csv"] = "json"):  # noqa: A002
    with db.connect() as conn:
        vouchers = [r["voucher"] for r in conn.execute(
            "SELECT p.voucher FROM erp_postings p JOIN invoices i ON i.id = p.invoice_id WHERE i.workspace_id = %s ORDER BY p.id",
            (workspace,)).fetchall()]
    if format == "json":
        return vouchers
    # A cell starting with = + - @ would run as a formula in Excel, so it gets a leading quote.
    safe = lambda v: f"'{v}" if str(v)[:1] in "=+-@\t\r" and str(v) else v  # noqa: E731
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["reference", "supplier_invoice", "date", "purchase_order", "account", "debit", "credit"])
    for v in vouchers:
        for e in v["entries"]:
            writer.writerow([safe(x or "") for x in (v["reference"], v["supplier_invoice"], v["date"], v["purchase_order"],
                                                      e["account"], e.get("debit", ""), e.get("credit", ""))])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="vouchers.csv"'})


if config.WEB_BUILD.exists():
    app.mount("/", StaticFiles(directory=config.WEB_BUILD, html=True))
