"""Durable inbox and its two account-scoped projections."""

from alembic import op

revision = "001"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE raw_events (
            id uuid PRIMARY KEY,
            account_id bigint NOT NULL,
            provider text NOT NULL,
            fingerprint char(64) NOT NULL,
            raw_payload jsonb NOT NULL,
            first_request_id uuid NOT NULL,
            device_imei varchar(15) NOT NULL,
            source_epoch bigint NOT NULL CHECK (source_epoch >= 0),
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','processing','retry','completed','dead_letter')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            available_at timestamptz NOT NULL DEFAULT now(),
            lease_expires_at timestamptz,
            claim_token uuid,
            received_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            completed_at timestamptz,
            last_error_code text,
            last_error text,
            warnings jsonb NOT NULL DEFAULT '[]',
            transformation_version text,
            replay_count integer NOT NULL DEFAULT 0 CHECK (replay_count >= 0),
            last_replayed_at timestamptz,
            replay_history jsonb NOT NULL DEFAULT '[]',
            UNIQUE(account_id, provider, fingerprint),
            UNIQUE(id, account_id, device_imei),
            CHECK ((status='processing') = (claim_token IS NOT NULL)),
            CHECK ((status='processing') = (lease_expires_at IS NOT NULL)),
            CHECK ((status='completed') = (completed_at IS NOT NULL))
        )
    """)
    op.execute(
        "CREATE INDEX ready ON raw_events(available_at, received_at, id) WHERE status IN ('pending','retry')"
    )
    op.execute("CREATE INDEX expired ON raw_events(lease_expires_at, id) WHERE status='processing'")
    op.execute("CREATE INDEX snapshots ON raw_events(account_id, device_imei, source_epoch)")
    for table, fields in [
        (
            "sensor_readings",
            """
            temperature numeric,
            humidity numeric CHECK (humidity BETWEEN 0 AND 100),
            light_level numeric CHECK (light_level >= 0)""",
        ),
        (
            "location_readings",
            """
            latitude numeric NOT NULL CHECK (latitude BETWEEN -90 AND 90),
            longitude numeric NOT NULL CHECK (longitude BETWEEN -180 AND 180),
            accuracy numeric CHECK (accuracy >= 0),
            battery_level integer CHECK (battery_level BETWEEN 0 AND 100)""",
        ),
    ]:
        op.execute(f"""
            CREATE TABLE {table} (
                event_id uuid PRIMARY KEY,
                account_id bigint NOT NULL,
                device_imei varchar(15) NOT NULL,
                timestamp_ms bigint NOT NULL CHECK (timestamp_ms >= 0),
                normalized_payload jsonb NOT NULL,
                {fields},
                FOREIGN KEY(event_id, account_id, device_imei)
                    REFERENCES raw_events(id, account_id, device_imei)
            )
        """)
        op.execute(f"CREATE INDEX ON {table}(account_id, device_imei, timestamp_ms DESC)")


def downgrade():
    op.execute("DROP TABLE location_readings, sensor_readings, raw_events")
