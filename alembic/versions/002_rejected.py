"""Store bounded rejected requests separately from claimable events."""

from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.execute("""
        CREATE TABLE rejected_events (
            id uuid PRIMARY KEY,
            account_id bigint NOT NULL,
            request_id uuid NOT NULL UNIQUE,
            received_at timestamptz NOT NULL DEFAULT now(),
            http_status smallint NOT NULL CHECK(http_status IN (400,403,422)),
            code text NOT NULL,
            path text NOT NULL,
            body bytea NOT NULL CHECK(octet_length(body)<=262144)
        )
    """)
    op.execute("CREATE INDEX ON rejected_events(account_id,received_at DESC)")


def downgrade():
    op.execute("DROP TABLE rejected_events")
