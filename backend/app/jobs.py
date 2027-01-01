"""Reading an invoice takes seconds, so it does not happen while the visitor's request is waiting.

On AWS:  web Lambda -> SQS queue -> worker Lambda. If 500 bills arrive together they wait in line.
Locally: there is no queue, so the invoice is read straight away.
"""
import json
import logging
import time

from . import ai, config, documents, read_rules, storage, workflow
from .aws import client
from .db import connect

log = logging.getLogger(__name__)


def send(workspace_id, invoice_id: int):
    if not config.QUEUE_URL:
        try:
            read_invoice(workspace_id, invoice_id, last_attempt=True)
        except ai.AIUnavailable:
            pass                       # already saved on the invoice, where the visitor sees it
        return
    try:
        client("sqs").send_message(QueueUrl=config.QUEUE_URL,
                                   MessageBody=json.dumps({"workspace": str(workspace_id), "invoice": invoice_id}))
    except Exception:
        log.exception("could not queue invoice %s", invoice_id)
        _fail(workspace_id, invoice_id, "The invoice could not be sent for reading. Please try again.")


def read_invoice(workspace_id, invoice_id: int, last_attempt: bool):
    """Read one invoice and save the result. An error that leaves here means: put it back in the queue."""
    started = time.monotonic()
    try:
        reader = _read(workspace_id, invoice_id, last_attempt)
        log.info("invoice read", extra={"invoice": invoice_id, "reader": reader, "seconds": round(time.monotonic() - started, 2)})
    except ai.AIUnavailable as error:
        if error.temporary and not last_attempt:
            raise
        _fail(workspace_id, invoice_id, str(error))
        if error.temporary:
            raise                      # out of attempts: the job goes to the failed-jobs queue, which sends an alert
    except workflow.NotFound:
        log.info("workspace expired while invoice %s was being read", invoice_id)
    except Exception:
        if last_attempt:
            _fail(workspace_id, invoice_id, "Something went wrong while reading this invoice. Please try again.")
        raise


def _read(workspace_id, invoice_id, last_attempt) -> str:
    try:
        with connect() as db:
            row = workflow.get(db, workspace_id, invoice_id)
    except workflow.NotFound:
        return "expired"               # the visitor's workspace is gone, so there is nothing to do
    if row["status"] != "reading":
        return "already done"          # SQS can deliver the same job twice
    content, mime = storage.file_of(row)
    text = documents.text_of(content, mime)
    try:
        invoice, reader = ai.read_invoice(content, mime, workspace_id), "gemini"
    except ai.AIUnavailable as error:
        if not text or (error.temporary and not last_attempt):
            raise
        invoice, reader = read_rules.read(text), "rules"
    with connect() as db:
        workflow.lock(db, workspace_id)
        workflow.finish_reading(db, workspace_id, invoice_id, invoice, reader, documents.unverified_fields(invoice, text))
    return reader


def _fail(workspace_id, invoice_id, message: str):
    with connect() as db:
        workflow.lock(db, workspace_id)
        workflow.fail_reading(db, workspace_id, invoice_id, message)
