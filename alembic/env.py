from sqlalchemy import create_engine

from alembic import context
from app.config import DATABASE_URL

with create_engine(DATABASE_URL, hide_parameters=True).begin() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
