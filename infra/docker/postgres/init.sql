-- Runs only when the postgres data volume is empty (docker-entrypoint-initdb.d).

CREATE TABLE vehicles (
    id            SERIAL PRIMARY KEY,
    plate_number  VARCHAR(20) UNIQUE NOT NULL,  -- uppercase alphanumeric only
    owner_name    VARCHAR(100),
    vehicle_type  VARCHAR(20),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- The history service owns the next three tables and also creates or upgrades them itself at start
-- (services/history-service/migrations). A test there checks that both descriptions stay the same.
CREATE TABLE parking_sessions (
    id            SERIAL PRIMARY KEY,
    slot_id       VARCHAR(50) NOT NULL,
    camera_id     VARCHAR(50) NOT NULL,          -- the camera and track holding the slot now, or last
    track_id      INTEGER NOT NULL,
    plate_number  VARCHAR(20),
    is_registered BOOLEAN,                       -- NULL: no plate was read
    entry_time    TIMESTAMPTZ NOT NULL,
    exit_time     TIMESTAMPTZ,
    holder_since  TIMESTAMPTZ NOT NULL           -- the entry, or the latest handover to another camera or track
);

-- One open session per slot. Slot ids are lot-wide, and cameras hand slots over to each other.
CREATE UNIQUE INDEX parking_sessions_open_slot ON parking_sessions (slot_id) WHERE exit_time IS NULL;
CREATE INDEX parking_sessions_plate ON parking_sessions (plate_number);
CREATE INDEX parking_sessions_slot_exit ON parking_sessions (slot_id, exit_time);
CREATE INDEX parking_sessions_entry ON parking_sessions (entry_time);

-- A plate can be verified before its vehicle reaches a slot; history keeps it here for a few minutes.
CREATE TABLE track_plates (
    camera_id     VARCHAR(50) NOT NULL,
    track_id      INTEGER NOT NULL,
    plate_number  VARCHAR(20) NOT NULL,
    is_registered BOOLEAN NOT NULL,
    seen_at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (camera_id, track_id)
);

CREATE TABLE alerts (
    id            SERIAL PRIMARY KEY,
    event_id      UUID UNIQUE,                  -- makes redelivery harmless
    alert_type    VARCHAR(30) NOT NULL,
    severity      VARCHAR(10),
    camera_id     VARCHAR(50),
    details       JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX alerts_created ON alerts (created_at);

-- Owned by the API gateway, which also creates it at start if it is missing (services/api-gateway/src/users.rs).
CREATE TABLE users (
    id            SERIAL PRIMARY KEY,
    email         VARCHAR(254) UNIQUE NOT NULL,
    password_hash VARCHAR(100) NOT NULL,
    role          VARCHAR(20) NOT NULL DEFAULT 'viewer',  -- or 'admin'
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
