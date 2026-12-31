-- The history service owns these three tables. They may already exist: older copies of infra/docker/postgres/init.sql made them.

CREATE TABLE IF NOT EXISTS parking_sessions (
    id            SERIAL PRIMARY KEY,
    slot_id       VARCHAR(50) NOT NULL,
    camera_id     VARCHAR(50) NOT NULL,
    track_id      INTEGER NOT NULL,
    plate_number  VARCHAR(20),
    is_registered BOOLEAN,
    entry_time    TIMESTAMPTZ NOT NULL,
    exit_time     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS track_plates (
    camera_id     VARCHAR(50) NOT NULL,
    track_id      INTEGER NOT NULL,
    plate_number  VARCHAR(20) NOT NULL,
    is_registered BOOLEAN NOT NULL,
    seen_at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (camera_id, track_id)
);

CREATE TABLE IF NOT EXISTS alerts (
    id            SERIAL PRIMARY KEY,
    event_id      UUID UNIQUE,
    alert_type    VARCHAR(30) NOT NULL,
    severity      VARCHAR(10),
    camera_id     VARCHAR(50),
    details       JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- NULL means no plate was read. The old default said "not registered" for a car nobody had checked.
ALTER TABLE parking_sessions ALTER COLUMN is_registered DROP NOT NULL, ALTER COLUMN is_registered DROP DEFAULT;
UPDATE parking_sessions SET is_registered = NULL WHERE plate_number IS NULL;

-- When the vehicle now holding the slot was announced: the entry, or the latest handover to another camera or track.
ALTER TABLE parking_sessions ADD COLUMN IF NOT EXISTS holder_since TIMESTAMPTZ;
UPDATE parking_sessions SET holder_since = entry_time WHERE holder_since IS NULL;
ALTER TABLE parking_sessions ALTER COLUMN holder_since SET NOT NULL;

-- One open session per slot. The old index allowed one per camera, but cameras hand slots over to each other.
-- Of several open sessions the newest stays open; each older one ends when the next one began.
UPDATE parking_sessions AS old
SET exit_time = newer.entry_time
FROM (
    SELECT id, LEAD(entry_time) OVER (PARTITION BY slot_id ORDER BY entry_time, id) AS entry_time
    FROM parking_sessions
    WHERE exit_time IS NULL
) AS newer
WHERE old.id = newer.id AND newer.entry_time IS NOT NULL;
DROP INDEX IF EXISTS parking_sessions_open_slot;
CREATE UNIQUE INDEX parking_sessions_open_slot ON parking_sessions (slot_id) WHERE exit_time IS NULL;

CREATE INDEX IF NOT EXISTS parking_sessions_plate ON parking_sessions (plate_number);
CREATE INDEX IF NOT EXISTS parking_sessions_slot_exit ON parking_sessions (slot_id, exit_time);
CREATE INDEX IF NOT EXISTS parking_sessions_entry ON parking_sessions (entry_time);
CREATE INDEX IF NOT EXISTS alerts_created ON alerts (created_at);
