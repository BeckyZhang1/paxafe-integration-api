import os
from decimal import Decimal

from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = (
    os.environ["DATABASE_URL"]
    .replace("postgres://", "postgresql://", 1)
    .replace("postgresql://", "postgresql+psycopg://", 1)
)
MIN_EVENT_TIMESTAMP_MS = int(os.getenv("MIN_EVENT_TIMESTAMP_MS", "946684800000"))
MAX_EVENT_TIMESTAMP_MS = int(os.getenv("MAX_EVENT_TIMESTAMP_MS", "4102444800000"))
LEASE_SECONDS = 60
MAX_ATTEMPTS = 5
REJECTED_EVENT_RETENTION_DAYS = int(os.getenv("REJECTED_EVENT_RETENTION_DAYS", "30"))
MIN_PLAUSIBLE_TEMP_C = Decimal(os.getenv("MIN_PLAUSIBLE_TEMP_C", "-90"))
MAX_PLAUSIBLE_TEMP_C = Decimal(os.getenv("MAX_PLAUSIBLE_TEMP_C", "100"))
if not (
    MIN_PLAUSIBLE_TEMP_C.is_finite()
    and MAX_PLAUSIBLE_TEMP_C.is_finite()
    and MIN_PLAUSIBLE_TEMP_C < MAX_PLAUSIBLE_TEMP_C
):
    raise ValueError("Invalid Celsius bounds")
if not 1 <= REJECTED_EVENT_RETENTION_DAYS <= 36500:
    raise ValueError("Invalid rejection retention period")
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
if (
    not 0 < MIN_EVENT_TIMESTAMP_MS < MAX_EVENT_TIMESTAMP_MS < MIN_EVENT_TIMESTAMP_MS * 1000
    or MAX_EVENT_TIMESTAMP_MS > 2**63 - 1
    or DB_POOL_SIZE < 1
):
    raise ValueError("Invalid epoch window or pool size")


def api_keys():
    pairs = {}
    for pair in os.environ["API_KEYS"].split(","):
        account, key = pair.split(":", 1)
        if (
            not 16 <= len(key) <= 256
            or not key.isascii()
            or not key.isprintable()
            or key.strip() != key
            or key in pairs
        ):
            raise ValueError("Use distinct printable API keys with 16 to 256 characters")
        account_id = int(account)
        if not -(2**63) <= account_id < 2**63:
            raise ValueError("Expected a signed 64-bit account ID")
        pairs[key] = account_id
    return pairs
