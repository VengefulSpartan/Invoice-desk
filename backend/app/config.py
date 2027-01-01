"""Every setting comes from an environment variable, so secrets never live in the code."""
import os
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "data" / "samples"
WEB_BUILD = ROOT / "frontend" / "dist"

# Set only on AWS. Without them, files go to a local folder and are read straight away.
UPLOADS_BUCKET = os.getenv("UPLOADS_BUCKET", "")
QUEUE_URL = os.getenv("QUEUE_URL", "")
SECRETS_PATH = os.getenv("SECRETS_PATH", "")
LOCAL_UPLOADS = Path(os.getenv("LOCAL_UPLOADS", ROOT / "uploads"))


def _secrets() -> dict[str, str]:
    """On AWS, secrets come from Parameter Store, where they are stored encrypted."""
    if not SECRETS_PATH:
        return {}
    import boto3
    found = boto3.client("ssm").get_parameters_by_path(Path=SECRETS_PATH, WithDecryption=True)["Parameters"]
    return {p["Name"].rsplit("/", 1)[-1]: p["Value"] for p in found}


_secret = {**os.environ, **_secrets()}
DATABASE_URL = _secret.get("DATABASE_URL", "postgresql://postgres@localhost:5432/invoice_desk")
GEMINI_API_KEY = _secret.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
# US dollars per million tokens (paid tier, checked December 2026).
PRICE_INPUT = Decimal(os.getenv("GEMINI_PRICE_INPUT", "0.25"))
PRICE_OUTPUT = Decimal(os.getenv("GEMINI_PRICE_OUTPUT", "1.50"))
DAILY_AI_BUDGET_USD = Decimal(os.getenv("DAILY_AI_BUDGET_USD", "0.50"))

# Limits that keep a public demo safe and cheap.
MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_PAGES = 3
UPLOADS_PER_WORKSPACE = 10
UPLOADS_PER_DAY = 100
WORKSPACES_PER_HOUR = 200
CHATS_PER_WORKSPACE = 30
WORKSPACE_HOURS = 24
READ_ATTEMPTS = 3                       # must match max_receive_count in infra/main.tf
STUCK_MINUTES = 15                      # after this, a bill still being read can be retried
SECURE_COOKIE = os.getenv("SECURE_COOKIE", "false").lower() == "true"

# Business rules.
MONEY_TOLERANCE = Decimal("1.00")       # rupees, allows for rounding
PRICE_TOLERANCE = Decimal("0.01")       # 1% above the agreed price is accepted
MANAGER_LIMIT = Decimal("200000")       # invoices above this need a manager
