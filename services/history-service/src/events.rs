//! From the bytes of a message to a checked event. Anything that could fail in the database for good is refused here.

use std::{collections::HashMap, fs, path::Path};

use jsonschema::Validator;
use serde::Deserialize;
use serde_json::{Value, json};
use time::{Duration, OffsetDateTime, format_description::well_known::Rfc3339};
use uuid::Uuid;

use crate::history::{Holder, ListedSlot};

pub const SLOT_UPDATED: &str = "slot.updated.v1";
pub const SLOT_SNAPSHOT: &str = "slot.snapshot.v1";
pub const VEHICLE_VERIFIED: &str = "vehicle.verified.v1";
pub const CRASH_DETECTED: &str = "crash.detected.v1";
pub const KEYS: [&str; 4] = [SLOT_UPDATED, SLOT_SNAPSHOT, VEHICLE_VERIFIED, CRASH_DETECTED];

const MAX_BYTES: usize = 64 * 1024;
const MAX_SNAPSHOT_BYTES: usize = 256 * 1024;
const MAX_ID_CHARS: usize = 50; // the width of the database columns
const MAX_TIME_CHARS: usize = 40;
const MAX_AHEAD: Duration = Duration::minutes(5); // a later time would outrank every real event of its slot

#[derive(Debug, Clone)]
pub enum Event {
    Occupied { slot_id: String, holder: Holder, at: OffsetDateTime },
    Freed { slot_id: String, holder: Holder, at: OffsetDateTime },
    Snapshot { slots: Vec<ListedSlot>, at: OffsetDateTime },
    Verified { holder: Holder, plate: String, registered: bool, at: OffsetDateTime },
    Crash { event_id: Uuid, camera_id: String, severity: String, details: Value, at: OffsetDateTime },
}

/// Why a message was dropped. Never carries a value from the message: it may be a plate.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum Refused {
    #[error("unknown routing key")]
    UnknownKey,
    #[error("too large")]
    TooLarge,
    #[error("not JSON")]
    NotJson,
    #[error("does not match its schema")]
    Schema,
    #[error("an id is too long or has a character the database cannot store")]
    Id,
    #[error("a time is unreadable, before 1970 or too far ahead")]
    Time,
    #[error("a number is out of range")]
    Number,
}

#[derive(Deserialize)]
struct SlotUpdated {
    timestamp: String,
    camera_id: String,
    slot_id: String,
    status: String,
    track_id: i32,
}

#[derive(Deserialize)]
struct Snapshot {
    timestamp: String,
    slots: Vec<SnapshotSlot>,
}

#[derive(Deserialize)]
struct SnapshotSlot {
    slot_id: String,
    status: String,
    updated: String,
}

#[derive(Deserialize)]
struct VehicleVerified {
    timestamp: String,
    camera_id: String,
    track_id: i32,
    plate_number: String,
    registered: bool,
}

#[derive(Deserialize)]
struct CrashDetected {
    event_id: Uuid,
    timestamp: String,
    camera_id: String,
    track_ids: Vec<i32>,
    severity: String,
    location: Value,
    reason: String,
}

#[derive(Debug, thiserror::Error)]
pub enum SchemaError {
    #[error("cannot read {0}: {1}")]
    Read(String, std::io::Error),
    #[error("{0} is not a valid schema: {1}")]
    Invalid(String, String),
}

pub struct Parser {
    validators: HashMap<&'static str, Validator>,
}

impl Parser {
    pub fn load(dir: &Path) -> Result<Self, SchemaError> {
        let mut validators = HashMap::new();
        for key in KEYS {
            let path = dir.join(format!("{key}.json"));
            let name = path.display().to_string();
            let text = fs::read_to_string(&path).map_err(|e| SchemaError::Read(name.clone(), e))?;
            let schema: Value = serde_json::from_str(&text).map_err(|e| SchemaError::Invalid(name.clone(), e.to_string()))?;
            // In JSON Schema 2020-12 `format` is only a remark unless it is switched on.
            let validator = jsonschema::options()
                .should_validate_formats(true)
                .build(&schema)
                .map_err(|e| SchemaError::Invalid(name, e.to_string()))?;
            validators.insert(key, validator);
        }
        Ok(Self { validators })
    }

    pub fn parse(&self, key: &str, body: &[u8], now: OffsetDateTime) -> Result<Event, Refused> {
        let validator = self.validators.get(key).ok_or(Refused::UnknownKey)?;
        if body.len() > if key == SLOT_SNAPSHOT { MAX_SNAPSHOT_BYTES } else { MAX_BYTES } {
            return Err(Refused::TooLarge);
        }
        let value: Value = serde_json::from_slice(body).map_err(|_| Refused::NotJson)?;
        if !validator.is_valid(&value) {
            return Err(Refused::Schema);
        }
        let time = |text: &str| read_time(text, now);
        match key {
            SLOT_UPDATED => {
                let e: SlotUpdated = typed(value)?;
                let (slot_id, at) = (id(e.slot_id)?, time(&e.timestamp)?);
                let holder = Holder { camera_id: id(e.camera_id)?, track_id: e.track_id };
                Ok(if e.status == "occupied" { Event::Occupied { slot_id, holder, at } } else { Event::Freed { slot_id, holder, at } })
            }
            SLOT_SNAPSHOT => {
                let e: Snapshot = typed(value)?;
                let slots = e
                    .slots
                    .into_iter()
                    .map(|s| Ok(ListedSlot { slot_id: id(s.slot_id)?, occupied: s.status == "occupied", updated: time(&s.updated)? }));
                Ok(Event::Snapshot { slots: slots.collect::<Result<_, _>>()?, at: time(&e.timestamp)? })
            }
            VEHICLE_VERIFIED => {
                let e: VehicleVerified = typed(value)?;
                let holder = Holder { camera_id: id(e.camera_id)?, track_id: e.track_id };
                Ok(Event::Verified { holder, plate: e.plate_number, registered: e.registered, at: time(&e.timestamp)? })
            }
            CRASH_DETECTED => {
                let e: CrashDetected = typed(value)?;
                Ok(Event::Crash {
                    event_id: e.event_id,
                    camera_id: id(e.camera_id)?,
                    severity: e.severity,
                    details: json!({ "track_ids": e.track_ids, "location": e.location, "reason": e.reason }),
                    at: time(&e.timestamp)?,
                })
            }
            _ => Err(Refused::UnknownKey),
        }
    }
}

// The schema already settled the shape, so what is left to fail is a number wider than its column.
fn typed<T: serde::de::DeserializeOwned>(value: Value) -> Result<T, Refused> {
    serde_json::from_value(value).map_err(|_| Refused::Number)
}

fn id(text: String) -> Result<String, Refused> {
    if text.chars().count() > MAX_ID_CHARS || text.contains('\0') { Err(Refused::Id) } else { Ok(text) }
}

fn read_time(text: &str, now: OffsetDateTime) -> Result<OffsetDateTime, Refused> {
    if text.len() > MAX_TIME_CHARS {
        return Err(Refused::Time);
    }
    let at = OffsetDateTime::parse(text, &Rfc3339).map_err(|_| Refused::Time)?;
    // Snapshots say 1970 for "never changed"; anything before it is no real event, and a year below 0 cannot be written again.
    if at > now + MAX_AHEAD || at < OffsetDateTime::UNIX_EPOCH {
        return Err(Refused::Time);
    }
    // Postgres keeps microseconds. Without this, an event would not equal its own stored copy.
    at.replace_nanosecond(at.microsecond() * 1000).map_err(|_| Refused::Time)
}

#[cfg(test)]
mod tests {
    use super::*;
    use time::macros::datetime;

    const NOW: OffsetDateTime = datetime!(2027-01-01 12:00 UTC);

    fn parse(key: &str, event: &Value) -> Result<Event, Refused> {
        parse_bytes(key, event.to_string().as_bytes())
    }

    fn parse_bytes(key: &str, body: &[u8]) -> Result<Event, Refused> {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../shared/events");
        Parser::load(&dir).unwrap().parse(key, body, NOW)
    }

    fn slot(changes: Value) -> Value {
        merged(
            json!({ "event_id": "6f1c2b1e-93a5-4a6e-8a55-0d8f3f3c7a10", "timestamp": "2027-01-01T11:00:00Z",
                "camera_id": "cam-1", "slot_id": "A1", "status": "occupied", "track_id": 5, "iou_score": 1.0 }),
            changes,
        )
    }

    fn merged(mut base: Value, changes: Value) -> Value {
        for (key, value) in changes.as_object().unwrap() {
            base[key] = value.clone();
        }
        base
    }

    #[test]
    fn reads_a_slot_event() {
        let Event::Occupied { slot_id, holder, at } = parse(SLOT_UPDATED, &slot(json!({}))).unwrap() else { panic!("not occupied") };
        assert_eq!((slot_id.as_str(), holder.camera_id.as_str(), holder.track_id), ("A1", "cam-1", 5));
        assert_eq!(at, datetime!(2027-01-01 11:00 UTC));
        assert!(matches!(parse(SLOT_UPDATED, &slot(json!({ "status": "free" }))), Ok(Event::Freed { .. })));
    }

    #[test]
    fn formats_are_enforced_not_just_remarked() {
        assert_eq!(parse(SLOT_UPDATED, &slot(json!({ "event_id": "not-a-uuid" }))).unwrap_err(), Refused::Schema);
        assert_eq!(parse(SLOT_UPDATED, &slot(json!({ "timestamp": "yesterday" }))).unwrap_err(), Refused::Schema);
    }

    #[test]
    fn refuses_what_the_database_could_never_store() {
        for (change, reason) in [
            (json!({ "slot_id": "x".repeat(51) }), Refused::Id),
            (json!({ "camera_id": "x".repeat(51) }), Refused::Id),
            (json!({ "camera_id": "cam\u{0}1" }), Refused::Id),
            (json!({ "track_id": 2_147_483_648_i64 }), Refused::Number),
        ] {
            assert_eq!(parse(SLOT_UPDATED, &slot(change)).unwrap_err(), reason);
        }
        assert!(parse(SLOT_UPDATED, &slot(json!({ "slot_id": "é".repeat(50), "track_id": 2_147_483_647 }))).is_ok());
    }

    #[test]
    fn refuses_a_time_more_than_five_minutes_ahead() {
        assert!(parse(SLOT_UPDATED, &slot(json!({ "timestamp": "2027-01-01T12:05:00Z" }))).is_ok());
        assert_eq!(parse(SLOT_UPDATED, &slot(json!({ "timestamp": "2027-01-01T12:05:01Z" }))).unwrap_err(), Refused::Time);
        let endless = format!("2027-01-01T11:00:00.{}Z", "1".repeat(30));
        assert_eq!(parse(SLOT_UPDATED, &slot(json!({ "timestamp": endless }))).unwrap_err(), Refused::Time);
    }

    #[test]
    fn times_are_cut_to_the_precision_of_the_database() {
        let event = slot(json!({ "timestamp": "2027-01-01T11:00:00.123456789Z" }));
        let Event::Occupied { at, .. } = parse(SLOT_UPDATED, &event).unwrap() else { panic!("not occupied") };
        assert_eq!(at.nanosecond(), 123_456_000);
    }

    #[test]
    fn refuses_junk_unknown_keys_and_huge_messages() {
        assert_eq!(parse_bytes(SLOT_UPDATED, b"{").unwrap_err(), Refused::NotJson);
        assert_eq!(parse_bytes(SLOT_UPDATED, &[0xff, 0xfe]).unwrap_err(), Refused::NotJson);
        assert_eq!(parse_bytes("plate.detected.v1", b"{}").unwrap_err(), Refused::UnknownKey);
        assert_eq!(parse_bytes(SLOT_UPDATED, &vec![b' '; MAX_BYTES + 1]).unwrap_err(), Refused::TooLarge);
        assert_eq!(parse_bytes(SLOT_SNAPSHOT, &vec![b' '; MAX_BYTES + 1]).unwrap_err(), Refused::NotJson);
        assert_eq!(parse_bytes(SLOT_SNAPSHOT, &vec![b' '; MAX_SNAPSHOT_BYTES + 1]).unwrap_err(), Refused::TooLarge);
    }

    #[test]
    fn reads_the_other_three_events() {
        let base = json!({ "event_id": "6f1c2b1e-93a5-4a6e-8a55-0d8f3f3c7a10", "timestamp": "2027-01-01T11:00:00Z" });
        let snapshot = merged(
            base.clone(),
            json!({ "slots": [{ "slot_id": "A1", "status": "free", "camera_id": null, "updated": "1970-01-01T00:00:00Z" }] }),
        );
        assert!(matches!(parse(SLOT_SNAPSHOT, &snapshot), Ok(Event::Snapshot { slots, .. }) if slots.len() == 1 && !slots[0].occupied));

        let verified = merged(
            base.clone(),
            json!({ "camera_id": "cam-1", "track_id": 5, "plate_number": "ABC1234", "registered": false, "vehicle_type": null }),
        );
        assert!(matches!(parse(VEHICLE_VERIFIED, &verified), Ok(Event::Verified { plate, registered: false, .. }) if plate == "ABC1234"));

        let crash = merged(
            base,
            json!({ "camera_id": "cam-1", "track_ids": [1, 2], "severity": "high", "location": [10.5, 20], "reason": "overlap" }),
        );
        let Event::Crash { details, .. } = parse(CRASH_DETECTED, &crash).unwrap() else { panic!("not a crash") };
        assert_eq!(details, json!({ "track_ids": [1, 2], "location": [10.5, 20], "reason": "overlap" }));
    }
}
