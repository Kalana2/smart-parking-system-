-- Runs only when the postgres data volume is empty (docker-entrypoint-initdb.d).

CREATE TABLE vehicles (
    id            SERIAL PRIMARY KEY,
    plate_number  VARCHAR(20) UNIQUE NOT NULL,  -- uppercase alphanumeric only
    owner_name    VARCHAR(100),
    vehicle_type  VARCHAR(20),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE parking_sessions (
    id            SERIAL PRIMARY KEY,
    slot_id       VARCHAR(50) NOT NULL,
    camera_id     VARCHAR(50) NOT NULL,
    track_id      INTEGER NOT NULL,
    plate_number  VARCHAR(20),
    is_registered BOOLEAN NOT NULL DEFAULT FALSE,
    entry_time    TIMESTAMPTZ NOT NULL,
    exit_time     TIMESTAMPTZ
);

-- One open session per slot, so a redelivered "occupied" event cannot open a second one.
CREATE UNIQUE INDEX parking_sessions_open_slot
    ON parking_sessions (camera_id, slot_id) WHERE exit_time IS NULL;
CREATE INDEX parking_sessions_plate ON parking_sessions (plate_number);

-- A plate can be verified before its vehicle reaches a slot; history keeps it here.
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

CREATE TABLE users (
    id            SERIAL PRIMARY KEY,
    email         VARCHAR(254) UNIQUE NOT NULL,
    password_hash VARCHAR(100) NOT NULL,
    role          VARCHAR(20) NOT NULL DEFAULT 'user',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
