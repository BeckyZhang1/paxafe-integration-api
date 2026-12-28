import simplejson as json
from sqlalchemy import create_engine

from app.config import DATABASE_URL, DB_POOL_SIZE

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=DB_POOL_SIZE,
    max_overflow=0,
    pool_timeout=3,
    hide_parameters=True,
    connect_args={
        "connect_timeout": 3,
        "prepare_threshold": None,
        "options": "-c statement_timeout=5000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=10000",
    },
    json_deserializer=lambda value: json.loads(value, use_decimal=True),
)
