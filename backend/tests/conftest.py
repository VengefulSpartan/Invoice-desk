"""Tests use a real PostgreSQL database, because locks and constraints are part of what we test."""
import os
import tempfile

os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "postgresql://postgres@localhost:5432/invoice_test")
os.environ["GEMINI_API_KEY"] = ""
os.environ["LOCAL_UPLOADS"] = tempfile.mkdtemp()

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.app import db, migrate  # noqa: E402
from backend.app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def server():
    migrate.run()
    with TestClient(app):
        with db.connect() as conn:
            conn.execute("TRUNCATE workspaces, upload_events, ai_usage CASCADE")
        yield app


@pytest.fixture
def visitor(server):
    """A new visitor with their own workspace."""
    client = TestClient(server)
    assert client.post("/api/session").status_code == 200
    return client


MANAGER = {"X-Role": "manager"}


def find(client, *codes, status=None):
    """The newest invoice whose open problems are exactly these."""
    for row in client.get("/api/invoices").json():
        if {p["code"] for p in row["problems"]} == set(codes) and status in (None, row["status"]):
            return client.get(f"/api/invoices/{row['id']}").json()
    raise AssertionError(f"no invoice with {codes}")
