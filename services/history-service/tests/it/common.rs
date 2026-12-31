//! Tests with a real Postgres: TEST_DATABASE_URL=postgres://user:pass@host:port/postgres cargo test
//! Each test makes a database of its own on that server and drops it at the end.

use std::{future::Future, io::Write, path::Path, str::FromStr};

use history_service::{
    events::{Event, Parser},
    store::Store,
};
use serde_json::{Value, json};
use sqlx::{AssertSqlSafe, Connection, PgConnection, PgPool, postgres::PgConnectOptions};
use time::{Duration, OffsetDateTime, format_description::well_known::Rfc3339, macros::datetime};
use uuid::Uuid;

pub struct Db {
    pub options: PgConnectOptions,
    pub pool: PgPool,
    pub store: Store,
}

/// Says that a test did nothing. Written past the test harness, which hides what a passing test prints.
pub fn skipped(variable: &str) {
    let name = std::thread::current().name().unwrap_or("a test").to_string();
    let _ = writeln!(std::io::stderr(), "SKIPPED {name}: {variable} is not set");
}

/// Runs a test on a new, empty database. Without TEST_DATABASE_URL it says so and passes.
pub async fn with_db<F: Future<Output = ()>>(test: impl FnOnce(Db) -> F) {
    let Ok(url) = std::env::var("TEST_DATABASE_URL") else {
        skipped("TEST_DATABASE_URL");
        return;
    };
    let server = PgConnectOptions::from_str(&url).unwrap();
    let name = format!("history_test_{}", Uuid::new_v4().simple());
    let mut admin = PgConnection::connect_with(&server).await.unwrap();
    sqlx::query(AssertSqlSafe(format!("CREATE DATABASE {name}"))).execute(&mut admin).await.unwrap();
    let options = server.database(&name);
    let store = Store::new(options.clone(), Duration::minutes(10));
    let pool = PgPool::connect_with(options.clone()).await.unwrap();
    test(Db { options, pool, store }).await;
    sqlx::query(AssertSqlSafe(format!("DROP DATABASE {name} WITH (FORCE)"))).execute(&mut admin).await.unwrap();
}

pub const START: OffsetDateTime = datetime!(2026-06-01 08:00 UTC);

pub fn text(seconds: i64) -> String {
    (START + Duration::seconds(seconds)).format(&Rfc3339).unwrap()
}

pub fn schemas() -> Parser {
    Parser::load(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../shared/events")).unwrap()
}

/// Goes through the parser, so a test cannot use an event that could never arrive.
pub fn event(key: &str, seconds: i64, fields: Value) -> Event {
    schemas().parse(key, body(seconds, fields).as_bytes(), OffsetDateTime::now_utc()).unwrap()
}

pub fn body(seconds: i64, mut fields: Value) -> String {
    fields["event_id"] = json!(Uuid::new_v4());
    fields["timestamp"] = json!(text(seconds));
    fields.to_string()
}

pub fn slot_fields(status: &str, slot: &str, camera: &str, track: i32) -> Value {
    json!({ "camera_id": camera, "slot_id": slot, "status": status, "track_id": track, "iou_score": 1 })
}

pub fn occupied(seconds: i64, slot: &str, camera: &str, track: i32) -> Event {
    event("slot.updated.v1", seconds, slot_fields("occupied", slot, camera, track))
}

pub fn freed(seconds: i64, slot: &str, camera: &str, track: i32) -> Event {
    event("slot.updated.v1", seconds, slot_fields("free", slot, camera, track))
}

pub fn verified_fields(camera: &str, track: i32, plate: &str, registered: bool) -> Value {
    json!({ "camera_id": camera, "track_id": track, "plate_number": plate, "registered": registered, "vehicle_type": null })
}

pub fn verified(seconds: i64, camera: &str, track: i32, plate: &str, registered: bool) -> Event {
    event("vehicle.verified.v1", seconds, verified_fields(camera, track, plate, registered))
}

pub fn crash_fields() -> Value {
    json!({ "camera_id": "cam-1", "track_ids": [1, 2], "severity": "high", "location": [10, 20], "reason": "overlap" })
}
