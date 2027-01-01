"""The AWS path: S3, SQS and both Lambda handlers, against a pretend AWS (moto)."""
import json
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from backend.app import ai, config, db, lambdas
from backend.app.aws import client

from .test_api import READING, FakeGemini, picture


@pytest.fixture
def aws(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.delenv("AWS_CA_BUNDLE", raising=False)
    client.cache_clear()
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket="bills", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        sqs = boto3.client("sqs")
        failed = sqs.create_queue(QueueName="failed")["QueueUrl"]
        arn = sqs.get_queue_attributes(QueueUrl=failed, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        queue = sqs.create_queue(QueueName="jobs", Attributes={
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn, "maxReceiveCount": config.READ_ATTEMPTS})})["QueueUrl"]
        monkeypatch.setattr(config, "UPLOADS_BUCKET", "bills")
        monkeypatch.setattr(config, "QUEUE_URL", queue)
        yield sqs, queue
    client.cache_clear()


def event(body: str, attempt=1, handle="x"):
    return {"Records": [{"body": body, "receiptHandle": handle, "attributes": {"ApproximateReceiveCount": str(attempt)}}]}


def take(sqs, queue):
    message = sqs.receive_message(QueueUrl=queue)["Messages"][0]
    return message["Body"], message["ReceiptHandle"]


def status_of(visitor, invoice_id):
    return visitor.get(f"/api/invoices/{invoice_id}").json()


def use_gemini(monkeypatch, *replies):
    fake = FakeGemini(*replies)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test")
    monkeypatch.setattr(ai, "_client", fake)
    return fake


def test_upload_waits_in_the_queue_and_the_worker_reads_it_once(visitor, aws, monkeypatch):
    fake = use_gemini(monkeypatch, (json.dumps(READING), []))
    invoice_id = visitor.post("/api/invoices", files=picture()).json()["id"]
    assert status_of(visitor, invoice_id)["status"] == "reading" and fake.requests == []
    assert visitor.get(f"/api/invoices/{invoice_id}/preview.png").content.startswith(b"\x89PNG")     # from S3
    body, handle = take(*aws)
    lambdas.worker(event(body, handle=handle), None)
    lambdas.worker(event(body, attempt=2, handle=handle), None)                                       # delivered twice
    after = status_of(visitor, invoice_id)
    assert after["reader"] == "gemini" and Decimal(after["data"]["total"]) == 1180
    assert len(fake.requests) == 1


def test_failed_reading_is_retried_then_reported_and_can_be_started_again(visitor, aws, monkeypatch):
    use_gemini(monkeypatch, *[("not json", [])] * config.READ_ATTEMPTS, (json.dumps(READING), []))
    invoice_id = visitor.post("/api/invoices", files=picture()).json()["id"]
    body, handle = take(*aws)
    for attempt in range(1, config.READ_ATTEMPTS + 1):
        with pytest.raises(ai.AIUnavailable):       # tells SQS that the job is not finished
            lambdas.worker(event(body, attempt, handle), None)
        assert status_of(visitor, invoice_id)["status"] == ("failed" if attempt == config.READ_ATTEMPTS else "reading")
    assert visitor.post(f"/api/invoices/{invoice_id}/read-again").status_code == 202
    assert visitor.post(f"/api/invoices/{invoice_id}/read-again").status_code == 400                  # already in line
    lambdas.worker(event(body, 1, handle), None)
    assert status_of(visitor, invoice_id)["status"] == "review"


def test_expired_workspace_and_broken_queue(visitor, aws, monkeypatch):
    sqs, queue = aws
    lambdas.worker(event(json.dumps({"workspace": "00000000-0000-0000-0000-000000000000", "invoice": 1})), None)
    sqs.delete_queue(QueueUrl=queue)
    invoice_id = visitor.post("/api/samples/try-1.pdf").json()["id"]
    assert status_of(visitor, invoice_id)["status"] == "failed"


def test_web_lambda_answers_an_api_gateway_request(server):
    request = {"version": "2.0", "routeKey": "$default", "rawPath": "/api/session", "rawQueryString": "", "headers": {"host": "x"},
               "requestContext": {"http": {"method": "POST", "path": "/api/session", "sourceIp": "1.1.1.1", "protocol": "HTTP/1.1"},
                                  "stage": "$default"}, "isBase64Encoded": False}
    reply = lambdas.web(request, None)
    assert reply["statusCode"] == 200 and reply["cookies"][0].startswith("workspace=")


def test_secrets_come_from_parameter_store(aws, monkeypatch):
    boto3.client("ssm").put_parameter(Name="/invoice-desk/GEMINI_API_KEY", Value="abc", Type="SecureString")
    monkeypatch.setattr(config, "SECRETS_PATH", "/invoice-desk")
    assert config._secrets() == {"GEMINI_API_KEY": "abc"}
    with db.connect() as conn:      # the release script calls this after every change
        conn.execute("SELECT 1")
    assert lambdas.worker({"task": "migrate"}, None) == {"ok": True}
