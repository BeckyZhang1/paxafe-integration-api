"""Allow the worker to expire the oldest rejected deliveries efficiently."""

from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.execute("CREATE INDEX rejected_expiry ON rejected_events(received_at, id)")
    # The local Compose database uses its own table owner. Neon separates runtime and owner.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'paxafe_app') THEN
                GRANT SELECT, DELETE ON rejected_events TO paxafe_app;
            END IF;
        END $$
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'paxafe_app') THEN
                REVOKE SELECT, DELETE ON rejected_events FROM paxafe_app;
            END IF;
        END $$
    """)
    op.execute("DROP INDEX rejected_expiry")
