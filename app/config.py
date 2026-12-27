import os
from decimal import Decimal

from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = (
    os.environ["DATABASE_URL"]
    .replace("postgres://", "postgresql://", 1)
    .replace("postgresql://", "postgresql+psycopg://", 1)
)
MIN_MS = int(os.getenv("MIN_MS", "946684800000"))
MAX_MS = int(os.getenv("MAX_MS", "4102444800000"))
LEASE_SECONDS = 60
MAX_ATTEMPTS = 5
REJECTED_RETENTION_DAYS = int(os.getenv("REJECTED_RETENTION_DAYS", "30"))
MIN_TEMP_C = Decimal(os.getenv("MIN_TEMP_C", "-90"))
MAX_TEMP_C = Decimal(os.getenv("MAX_TEMP_C", "100"))
if not (MIN_TEMP_C.is_finite() and MAX_TEMP_C.is_finite() and MIN_TEMP_C < MAX_TEMP_C):
    raise ValueError("Invalid Celsius bounds")
if not 1 <= REJECTED_RETENTION_DAYS <= 36500:
    raise ValueError("Invalid rejection retention period")
POOL_SIZE = int(os.getenv("POOL_SIZE", "5"))
if not 0 < MIN_MS < MAX_MS < MIN_MS * 1000 or MAX_MS > 2**63 - 1 or POOL_SIZE < 1:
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
