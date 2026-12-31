//! .claude/acceptance/history-service.md, case by case, against the built program: events in through RabbitMQ, answers out
//! over HTTP. Needs TEST_DATABASE_URL and TEST_AMQP_URL, like service.rs.

use std::{
    collections::BTreeSet,
    time::{Duration, Instant},
};

use crate::{common::*, service::*};
use lapin::{Connection, ConnectionProperties, ExchangeKind, options::*, types::FieldTable, uri::AMQPUri};
use serde_json::{Value, json};
use sqlx::{AssertSqlSafe, Connection as _, PgConnection};
use time::{OffsetDateTime, format_description::well_known::Rfc3339};
use uuid::Uuid;

pub struct Rig {
    pub db: Db,
    pub broker: Broker,
    settings: Vec<(&'static str, String)>,
    pub service: Service,
    synced: u32,
}

/// The settings of a service with a database, a broker queue and an exchange of its own.
pub async fn settings_and_broker(db: &Db, amqp: &str) -> (Vec<(&'static str, String)>, Broker) {
    let name = format!("history-test-{}", Uuid::new_v4().simple());
    let uri: AMQPUri = amqp.parse().unwrap();
    let connection = Connection::connect(amqp, ConnectionProperties::default()).await.unwrap();
    let channel = connection.create_channel().await.unwrap();
    // As the other services declare it: a service that declared it differently would be refused.
    let durable = ExchangeDeclareOptions { durable: true, ..Default::default() };
    channel.exchange_declare(name.as_str().into(), ExchangeKind::Topic, durable, FieldTable::default()).await.unwrap();
    let broker = Broker { _connection: connection, channel, queue: name.clone(), exchange: name.clone() };
    let settings = vec![
        ("POSTGRES_HOST", db.options.get_host().to_string()),
        ("POSTGRES_PORT", db.options.get_port().to_string()),
        ("POSTGRES_USER", db.options.get_username().to_string()),
        ("POSTGRES_PASSWORD", url_password(&std::env::var("TEST_DATABASE_URL").unwrap())),
        ("POSTGRES_DB", db.options.get_database().unwrap().to_string()),
        ("RABBITMQ_HOST", uri.authority.host.clone()),
        ("RABBITMQ_PORT", uri.authority.port.to_string()),
        ("RABBITMQ_USER", uri.authority.userinfo.username.clone()),
        ("RABBITMQ_PASSWORD", uri.authority.userinfo.password.clone()),
        ("RABBITMQ_QUEUE", name.clone()),
        ("RABBITMQ_EXCHANGE", name),
    ];
    (settings, broker)
}

/// Runs a test on a new database (prepared by `sql`) with the program started on it and ready.
pub async fn with_rig<F: Future<Output = ()>>(extra: &[(&'static str, &str)], sql: &'static str, test: impl FnOnce(Rig) -> F) {
    let Ok(amqp) = std::env::var("TEST_AMQP_URL") else {
        skipped("TEST_AMQP_URL");
        return;
    };
    with_db(|db| async move {
        if !sql.is_empty() {
            sqlx::raw_sql(sql).execute(&db.pool).await.unwrap();
        }
        let (mut settings, broker) = settings_and_broker(&db, &amqp).await;
        settings.extend(extra.iter().map(|(name, value)| (*name, value.to_string())));
        let service = Service::start(&settings);
        service.wait_ready(200);
        test(Rig { db, broker, settings, service, synced: 0 }).await;
    })
    .await;
}

impl Rig {
    pub async fn send(&self, key: &str, body: impl AsRef<[u8]>) {
        self.broker.send(key, body.as_ref()).await;
    }

    pub async fn slot(&self, body: String) {
        self.send("slot.updated.v1", body).await;
    }

    pub async fn plate(&self, body: String) {
        self.send("vehicle.verified.v1", body).await;
    }

    /// The queue is read in order, so once this marker is stored everything sent before it has been dealt with.
    pub async fn sync(&mut self) {
        self.sync_within(Duration::from_secs(20)).await;
    }

    pub async fn sync_within(&mut self, limit: Duration) {
        self.synced += 1;
        let marker = format!("sync-{}", self.synced);
        let mut fields = crash_fields();
        fields["camera_id"] = json!(marker);
        self.send("crash.detected.v1", body(0, fields)).await;
        let started = Instant::now();
        loop {
            let found: i64 = sqlx::query_scalar("SELECT count(*) FROM alerts WHERE camera_id = $1")
                .bind(&marker)
                .fetch_one(&self.db.pool)
                .await
                .unwrap_or(0);
            if found == 1 {
                return;
            }
            assert!(started.elapsed() < limit, "the marker {marker} never arrived");
            tokio::time::sleep(Duration::from_millis(30)).await;
        }
    }

    fn list(&self, path: &str, name: &str) -> Vec<Value> {
        let (status, body) = self.service.get(path);
        assert_eq!(status, 200, "{path}: {body}");
        body[name].as_array().unwrap().clone()
    }

    /// Every session, oldest first.
    pub fn sessions(&self) -> Vec<Value> {
        let mut rows = self.list("/sessions?limit=100", "sessions");
        rows.sort_by_key(|s| s["id"].as_i64());
        rows
    }

    /// Alerts, oldest first, without the markers of `sync`.
    pub fn alerts(&self) -> Vec<Value> {
        let mut rows = self.list("/alerts?limit=100", "alerts");
        rows.retain(|a| !a["camera_id"].as_str().is_some_and(|c| c.starts_with("sync-")));
        rows.sort_by_key(|a| a["id"].as_i64());
        rows
    }

    fn session(&self, slot: &str) -> Value {
        let rows = self.list(&format!("/sessions?slot_id={slot}"), "sessions");
        assert_eq!(rows.len(), 1, "{slot}: {rows:?}");
        rows[0].clone()
    }

    fn plate_of(&self, slot: &str) -> Value {
        self.session(slot)["plate_number"].clone()
    }

    pub async fn finish(self) -> String {
        let log = self.service.stop();
        self.broker.remove().await;
        log
    }
}

pub fn occ(seconds: i64, slot: &str, camera: &str, track: i64) -> String {
    let fields = json!({ "camera_id": camera, "slot_id": slot, "status": "occupied", "track_id": track, "iou_score": 1 });
    body(seconds, fields)
}

pub fn leave(seconds: i64, slot: &str, camera: &str, track: i64) -> String {
    body(seconds, json!({ "camera_id": camera, "slot_id": slot, "status": "free", "track_id": track, "iou_score": 0 }))
}

pub fn ver(seconds: i64, camera: &str, track: i32, plate: &str, registered: bool) -> String {
    body(seconds, verified_fields(camera, track, plate, registered))
}

/// (slot, camera, track, entry, exit) of each session, as the API writes them.
pub fn stays(sessions: &[Value]) -> Vec<Value> {
    sessions.iter().map(|s| json!([s["slot_id"], s["camera_id"], s["track_id"], s["entry_time"], s["exit_time"]])).collect()
}

pub fn stay(slot: &str, camera: &str, track: i64, entry: i64, exit: Option<i64>) -> Value {
    json!([slot, camera, track, text(entry), exit.map(text)])
}

// AC1, AC2, AC3, AC4, AC5, AC6, AC7, AC14
#[tokio::test(flavor = "multi_thread")]
async fn ac1_to_ac7_and_ac14_the_life_of_a_session() {
    with_rig(&[], "", |mut rig| async move {
        // AC1, AC14: one open session, plate and registered unknown (null, not false).
        let first = occ(10, "A1", "cam-1", 5);
        rig.slot(first.clone()).await;
        rig.sync().await;
        let open = rig.sessions();
        assert_eq!(stays(&open), [stay("A1", "cam-1", 5, 10, None)]);
        assert_eq!((&open[0]["plate_number"], &open[0]["registered"]), (&Value::Null, &Value::Null));

        // AC2: handover to another camera, then a new track id on that camera.
        let handover = occ(20, "A1", "cam-2", 8);
        rig.slot(handover.clone()).await;
        rig.slot(occ(30, "A1", "cam-2", 9)).await;
        // AC4: a free from before the entry.
        rig.slot(leave(9, "A1", "cam-2", 9)).await;
        rig.sync().await;
        assert_eq!(stays(&rig.sessions()), [stay("A1", "cam-2", 9, 10, None)]);

        // AC3: free closes the slot's open session, whichever camera and track it names. AC7: nothing open, nothing changes.
        let free = leave(40, "A1", "cam-1", 1);
        rig.slot(free.clone()).await;
        rig.slot(leave(50, "A1", "cam-2", 9)).await;
        rig.slot(leave(50, "Z9", "cam-2", 9)).await;
        rig.sync().await;
        let closed = [stay("A1", "cam-2", 9, 10, Some(40))];
        assert_eq!(stays(&rig.sessions()), closed);

        // AC5: a redelivered or late occupied does not reopen. AC6: nor does the same free again.
        for late in [first.clone(), handover.clone(), occ(30, "A1", "cam-3", 3), occ(39, "A1", "cam-2", 9), free.clone()] {
            rig.slot(late).await;
        }
        rig.sync().await;
        assert_eq!(stays(&rig.sessions()), closed);

        // AC5: at exactly the latest exit it is a new car.
        let next = occ(40, "A1", "cam-2", 10);
        rig.slot(next.clone()).await;
        rig.sync().await;
        let two = [stay("A1", "cam-2", 9, 10, Some(40)), stay("A1", "cam-2", 10, 40, None)];
        assert_eq!(stays(&rig.sessions()), two);

        // AC6: every one of them again, byte for byte.
        for again in [first, handover, free, next] {
            rig.slot(again.clone()).await;
            rig.slot(again).await;
        }
        rig.sync().await;
        assert_eq!(stays(&rig.sessions()), two);

        // AC5: a car seen by a camera whose clock is a little behind is still a stay, from when the slot was free.
        rig.slot(occ(100, "C1", "cam-1", 5)).await;
        rig.slot(leave(200, "C1", "cam-1", 5)).await;
        let behind = occ(199, "C1", "cam-2", 9);
        rig.slot(behind.clone()).await;
        rig.slot(leave(4000, "C1", "cam-2", 9)).await;
        rig.slot(behind).await;
        rig.sync().await;
        let clocks = [stay("C1", "cam-1", 5, 100, Some(200)), stay("C1", "cam-2", 9, 200, Some(4000))];
        assert_eq!(stays(&rig.sessions())[2..], clocks);
        rig.finish().await;
    })
    .await;
}

pub fn listed(slot: &str, status: &str, updated: i64) -> Value {
    let camera = if status == "occupied" { json!("cam-other") } else { Value::Null };
    json!({ "slot_id": slot, "status": status, "camera_id": camera, "updated": text(updated) })
}

// AC8, AC9, AC10
#[tokio::test(flavor = "multi_thread")]
async fn ac8_ac9_ac10_snapshots() {
    with_rig(&[], "", |mut rig| async move {
        for (seconds, slot) in [(45, "equal"), (10, "older"), (50, "newer"), (10, "gone"), (100, "same"), (200, "later"), (10, "kept")] {
            rig.slot(occ(seconds, slot, "cam-1", 5)).await;
        }
        let slots = json!([
            listed("equal", "free", 45),
            listed("older", "free", 30),
            listed("newer", "free", 40),
            listed("kept", "occupied", 90),
            listed("ghost", "occupied", 90),
        ]);
        let snapshot = body(100, json!({ "slots": slots }));
        rig.send("slot.snapshot.v1", &snapshot).await;
        rig.send("slot.snapshot.v1", &snapshot).await;
        rig.sync().await;
        let by_slot = |rows: Vec<Value>| {
            let mut rows = stays(&rows);
            rows.sort_by_key(|r| r[0].as_str().unwrap().to_string());
            rows
        };
        let expected = [
            stay("equal", "cam-1", 5, 45, None),     // AC8: `updated` is not later, and it began under a minute ago
            stay("gone", "cam-1", 5, 10, Some(100)), // AC9
            stay("kept", "cam-1", 5, 10, None),      // AC10: camera unchanged too
            stay("later", "cam-1", 5, 200, None),    // AC9: started after the snapshot
            stay("newer", "cam-1", 5, 50, None),     // AC8
            stay("older", "cam-1", 5, 10, Some(30)), // AC8
            stay("same", "cam-1", 5, 100, None),     // AC9: did not start before it
        ];
        assert_eq!(by_slot(rig.sessions()), expected);

        // AC5 after AC8: the stay a snapshot closed does not come back.
        rig.slot(occ(10, "older", "cam-1", 5)).await;
        // AC9: no slot left on the map.
        rig.send("slot.snapshot.v1", body(300, json!({ "slots": [] }))).await;
        rig.sync().await;
        let rows = rig.sessions();
        assert_eq!(rows.len(), 7, "{rows:?}");
        assert!(rows.iter().all(|s| !s["exit_time"].is_null()), "{rows:?}");
        assert_eq!(rig.session("later")["exit_time"], text(300));
        rig.finish().await;
    })
    .await;
}

// AC11, AC12, AC13 (PLATE_WINDOW_SEC left unset: the default is 600)
#[tokio::test(flavor = "multi_thread")]
async fn ac11_ac12_ac13_which_plate_a_session_gets() {
    with_rig(&[], "", |mut rig| async move {
        // AC11: the later reading wins, whatever order they arrive in.
        rig.plate(ver(20, "c1", 1, "NEWER1", true)).await;
        rig.plate(ver(10, "c1", 1, "OLDER1", false)).await;
        rig.slot(occ(30, "P1", "c1", 1)).await;
        rig.sync().await;
        assert_eq!((rig.plate_of("P1"), rig.session("P1")["registered"].clone()), (json!("NEWER1"), json!(true)));
        rig.plate(ver(40, "c1", 1, "LATER2", true)).await;
        rig.plate(ver(35, "c1", 1, "STALE3", true)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("P1"), "LATER2");
        assert!(rig.alerts().is_empty(), "an overruled reading raised an alert: {:?}", rig.alerts());

        // AC13: seen 600 s before entry counts, 601 s does not.
        rig.plate(ver(1000, "c2", 1, "EDGE600", true)).await;
        rig.plate(ver(1000, "c2", 2, "EDGE601", true)).await;
        rig.slot(occ(1600, "P2", "c2", 1)).await;
        rig.slot(occ(1601, "P3", "c2", 2)).await;
        // AC12: read after the announcement, delivered before it.
        rig.plate(ver(2005, "c3", 1, "CROSSED1", true)).await;
        rig.slot(occ(2000, "P4", "c3", 1)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("P2"), "EDGE600");
        assert_eq!(rig.plate_of("P3"), Value::Null);
        assert_eq!(rig.plate_of("P4"), "CROSSED1");

        // AC12: the same edge when the reading comes after the car.
        rig.slot(occ(5000, "P5", "c4", 1)).await;
        rig.slot(occ(5000, "P6", "c4", 2)).await;
        rig.plate(ver(5600, "c4", 1, "AFTER600", true)).await;
        rig.plate(ver(5601, "c4", 2, "AFTER601", true)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("P5"), "AFTER600");
        assert_eq!(rig.plate_of("P6"), Value::Null);

        // AC12: after a handover the window runs from the handover, and the old camera and track no longer count.
        rig.slot(occ(7000, "P7", "c5", 1)).await;
        rig.slot(occ(7500, "P7", "c6", 2)).await;
        rig.plate(ver(7600, "c5", 1, "OLDHOLDER", true)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("P7"), Value::Null);
        rig.plate(ver(8100, "c6", 2, "HANDED1", true)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("P7"), "HANDED1");

        // AC12: a session that is closed is not touched.
        rig.slot(occ(9000, "P8", "c7", 1)).await;
        rig.slot(leave(9010, "P8", "c7", 1)).await;
        rig.plate(ver(9020, "c7", 1, "TOOLATE1", false)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("P8"), Value::Null);
        assert!(rig.alerts().is_empty(), "{:?}", rig.alerts());
        rig.finish().await;
    })
    .await;
}

// AC13: the window is the setting
#[tokio::test(flavor = "multi_thread")]
async fn ac13_the_plate_window_can_be_set() {
    with_rig(&[("PLATE_WINDOW_SEC", "30")], "", |mut rig| async move {
        rig.plate(ver(0, "c1", 1, "IN30", true)).await;
        rig.plate(ver(0, "c1", 2, "OUT31", true)).await;
        rig.slot(occ(30, "W1", "c1", 1)).await;
        rig.slot(occ(31, "W2", "c1", 2)).await;
        rig.slot(occ(100, "W3", "c1", 3)).await;
        rig.slot(occ(100, "W4", "c1", 4)).await;
        rig.plate(ver(130, "c1", 3, "AFTER30", true)).await;
        rig.plate(ver(131, "c1", 4, "AFTER31", true)).await;
        rig.sync().await;
        let plates: Vec<Value> = ["W1", "W2", "W3", "W4"].map(|slot| rig.plate_of(slot)).into();
        assert_eq!(plates, [json!("IN30"), Value::Null, json!("AFTER30"), Value::Null]);
        rig.finish().await;
    })
    .await;
}

// AC15
#[tokio::test(flavor = "multi_thread")]
async fn ac15_one_alert_per_session_of_an_unregistered_car() {
    with_rig(&[], "", |mut rig| async move {
        // Verified first, then parked, read again and again, handed over and read on the new camera.
        rig.plate(ver(0, "c1", 1, "BADCAR1", false)).await;
        rig.slot(occ(1, "U1", "c1", 1)).await;
        let again = ver(2, "c1", 1, "BADCAR1", false);
        rig.plate(again.clone()).await;
        rig.plate(again).await;
        rig.plate(ver(3, "c1", 1, "BADCAR1", false)).await;
        rig.slot(occ(10, "U1", "c2", 2)).await;
        rig.plate(ver(11, "c2", 2, "BADCAR2", false)).await;
        // Parked first, then verified.
        rig.slot(occ(20, "U2", "c3", 3)).await;
        rig.plate(ver(21, "c3", 3, "BADCAR3", false)).await;
        // Registered, then found not to be.
        rig.slot(occ(30, "U3", "c4", 4)).await;
        rig.plate(ver(31, "c4", 4, "GOODCAR1", true)).await;
        rig.plate(ver(32, "c4", 4, "BADCAR4", false)).await;
        // Never parked.
        rig.plate(ver(40, "c5", 5, "BADCAR5", false)).await;
        rig.sync().await;

        let alerts = rig.alerts();
        let expected: Vec<Value> =
            ["U1", "U2", "U3"].iter().map(|slot| json!({ "session_id": rig.session(slot)["id"], "slot_id": slot })).collect();
        assert_eq!(alerts.iter().map(|a| a["details"].clone()).collect::<Vec<_>>(), expected);
        assert!(alerts.iter().all(|a| a["type"] == "unregistered_parking"), "{alerts:?}");
        assert_eq!(alerts.iter().map(|a| &a["camera_id"]).collect::<Vec<_>>(), ["c1", "c3", "c4"]);
        let whole = Value::from(alerts).to_string().to_uppercase();
        assert!(!whole.contains("BADCAR"), "an alert names a plate: {whole}");
        rig.finish().await;
    })
    .await;
}

// AC16
#[tokio::test(flavor = "multi_thread")]
async fn ac16_a_crash_is_stored_once_with_its_details() {
    with_rig(&[], "", |mut rig| async move {
        let fields =
            json!({ "camera_id": "cam-7", "track_ids": [3, 9], "severity": "medium", "location": [10.5, 20.25], "reason": "velocity" });
        let crash = body(5, fields.clone());
        rig.send("crash.detected.v1", &crash).await;
        rig.send("crash.detected.v1", &crash).await;
        // Another event_id is another crash, even with the same contents.
        rig.send("crash.detected.v1", body(5, fields)).await;
        rig.sync().await;
        let alerts = rig.alerts();
        assert_eq!(alerts.len(), 2, "{alerts:?}");
        let one = &alerts[0];
        assert_eq!((&one["type"], &one["severity"], &one["camera_id"]), (&json!("crash"), &json!("medium"), &json!("cam-7")));
        assert_eq!(one["details"]["track_ids"], json!([3, 9]));
        assert_eq!(one["details"]["location"], json!([10.5, 20.25]));
        assert_eq!(one["details"]["reason"], "velocity");
        assert_eq!(one["created_at"], text(5));
        rig.finish().await;
    })
    .await;
}

// AC8: a slot service that restarted no longer knows when a free slot was freed, and says 1970.
#[tokio::test(flavor = "multi_thread")]
async fn ac8_a_free_lost_with_the_slot_services_memory_is_still_repaired() {
    with_rig(&[], "", |mut rig| async move {
        let never = json!({ "slot_id": "R1", "status": "free", "camera_id": null, "updated": "1970-01-01T00:00:00Z" });
        let snapshot = |seconds| body(seconds, json!({ "slots": [never] }));
        rig.slot(occ(0, "R1", "c1", 5)).await;
        rig.plate(ver(1, "c1", 5, "CARA1", true)).await;
        // Sent up to a minute after the car came, the snapshot may simply have been overtaken by it.
        rig.send("slot.snapshot.v1", snapshot(60)).await;
        rig.sync().await;
        assert_eq!(stays(&rig.sessions()), [stay("R1", "c1", 5, 0, None)]);
        rig.send("slot.snapshot.v1", snapshot(61)).await;
        rig.slot(occ(7200, "R1", "c1", 8)).await;
        rig.plate(ver(7201, "c1", 8, "CARB2", false)).await;
        rig.sync().await;
        let rows = rig.sessions();
        assert_eq!(stays(&rows), [stay("R1", "c1", 5, 0, Some(61)), stay("R1", "c1", 8, 7200, None)]);
        assert_eq!((&rows[0]["plate_number"], &rows[1]["plate_number"]), (&json!("CARA1"), &json!("CARB2")));
        rig.finish().await;
    })
    .await;
}

/// A crash event under a camera id that tells the cases apart.
fn crash(camera: &str, change: impl FnOnce(&mut Value)) -> String {
    let mut fields = crash_fields();
    fields["camera_id"] = json!(camera);
    let mut event: Value = serde_json::from_str(&body(0, fields)).unwrap();
    change(&mut event);
    event.to_string()
}

fn padded(mut body: String, size: usize) -> String {
    body.push_str(&" ".repeat(size - body.len()));
    body
}

fn ahead(minutes: i64) -> String {
    (OffsetDateTime::now_utc() + time::Duration::minutes(minutes)).replace_nanosecond(0).unwrap().format(&Rfc3339).unwrap()
}

// AC17
#[tokio::test(flavor = "multi_thread")]
async fn ac17_bad_messages_are_dropped_and_the_edges_are_not() {
    with_rig(&[], "", |mut rig| async move {
        let fifty = "x".repeat(50);
        let fifty_one = "y".repeat(51);
        // A session the bad messages aim at.
        rig.slot(occ(0, "keep", "c1", 1)).await;

        let edit = |text: String, key: &str, value: Value| {
            let mut event: Value = serde_json::from_str(&text).unwrap();
            event[key] = value;
            event.to_string()
        };
        let slot_key = "slot.updated.v1";
        let crash_key = "crash.detected.v1";
        let plate_key = "vehicle.verified.v1";
        let snapshot_key = "slot.snapshot.v1";
        let empty = |seconds| body(seconds, json!({ "slots": [] }));
        let free_at = |updated: String| {
            let slot = json!({ "slot_id": "keep", "status": "free", "camera_id": null, "updated": updated });
            body(10, json!({ "slots": [slot] }))
        };
        let bad: Vec<(&str, Vec<u8>)> = vec![
            (slot_key, b"not json".to_vec()),
            (snapshot_key, b"{\"slots\":".to_vec()),
            (crash_key, vec![0xff, 0xfe, 0x00]),
            (plate_key, b"[]".to_vec()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "status", json!("gone")).into()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "extra", json!(1)).into()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "event_id", json!("not-a-uuid")).into()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "timestamp", json!("2026-13-01T08:00:00Z")).into()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "timestamp", json!("yesterday")).into()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "timestamp", json!("2026-06-01T09:00:00")).into()),
            (slot_key, edit(leave(10, "keep", "c1", 1), "timestamp", json!(ahead(6))).into()),
            (slot_key, occ(1, &fifty_one, "c1", 1).into()),
            (slot_key, occ(1, "S-cam", &fifty_one, 1).into()),
            (slot_key, occ(1, "S-track", "c1", 2_147_483_648).into()),
            (slot_key, padded(occ(1, "S-big", "c1", 1), 64 * 1024 + 1).into()),
            (plate_key, edit(ver(1, "c1", 1, "AAA111", true), "track_id", json!(2_147_483_648_i64)).into()),
            (plate_key, ver(1, &fifty_one, 1, "AAA111", true).into()),
            (plate_key, edit(ver(1, "c1", 1, "AAA111", true), "timestamp", json!(ahead(6))).into()),
            (crash_key, crash("bad-track", |e| e["track_ids"] = json!([2_147_483_648_i64])).into()),
            (crash_key, crash(&fifty_one, |_| {}).into()),
            (crash_key, crash("bad-severity", |e| e["severity"] = json!("enormous")).into()),
            (crash_key, crash("bad-ahead", |e| e["timestamp"] = json!(ahead(6))).into()),
            (crash_key, padded(crash("bad-size", |_| {}), 64 * 1024 + 1).into()),
            (snapshot_key, padded(empty(10), 256 * 1024 + 1).into()),
            (snapshot_key, edit(empty(10), "timestamp", json!(ahead(6))).into()),
            (snapshot_key, free_at(ahead(6)).into()),
            // Not in AC17's list, but Postgres cannot hold a NUL: tried again for ever it would block the queue.
            (slot_key, occ(1, "S\u{0}", "c1", 1).into()),
            (crash_key, crash("nul\u{0}", |_| {}).into()),
        ];
        for (key, message) in &bad {
            rig.send(key, message).await;
        }
        rig.sync().await;
        assert_eq!(stays(&rig.sessions()), [stay("keep", "c1", 1, 0, None)]);
        assert_eq!(rig.alerts(), Vec::<Value>::new());

        // The other side of each limit.
        rig.slot(occ(1, &fifty, &fifty, 2_147_483_647)).await;
        rig.slot(padded(occ(1, "S-64k", "c1", 1), 64 * 1024)).await;
        rig.send(crash_key, crash("good-track", |e| e["track_ids"] = json!([2_147_483_647]))).await;
        rig.send(crash_key, crash("good-ahead", |e| e["timestamp"] = json!(ahead(4)))).await;
        rig.send(crash_key, padded(crash("good-size", |_| {}), 64 * 1024)).await;
        let listed_keep = json!([listed("keep", "occupied", 0), listed(&fifty, "occupied", 0), listed("S-64k", "occupied", 0)]);
        // Over 64 KiB and at most 256 KiB is fine for a snapshot: this one closes nothing but must be read.
        rig.send(snapshot_key, padded(body(0, json!({ "slots": listed_keep })), 256 * 1024)).await;
        rig.send(snapshot_key, padded(free_at(text(10)), 100 * 1024)).await;
        rig.sync().await;

        let rows = rig.sessions();
        assert_eq!(rows.len(), 3, "{rows:?}");
        assert_eq!(
            (&rows[1]["slot_id"], &rows[1]["camera_id"], &rows[1]["track_id"]),
            (&json!(fifty), &json!(fifty), &json!(2_147_483_647))
        );
        let cameras: Vec<Value> = rig.alerts().iter().map(|a| a["camera_id"].clone()).collect();
        assert_eq!(cameras, [json!("good-track"), json!("good-ahead"), json!("good-size")]);
        // The 100 KiB snapshot listed "keep" free and the other two not at all.
        assert_eq!(rows[0]["exit_time"], text(10), "{rows:?}");

        // Each bad message was acknowledged (nothing is left on the queue) and logged once.
        let log = rig.service.stop();
        let passive = QueueDeclareOptions { passive: true, ..QueueDeclareOptions::default() };
        let queue = rig.broker.channel.queue_declare(rig.broker.queue.as_str().into(), passive, FieldTable::default()).await.unwrap();
        rig.broker.remove().await;
        assert_eq!(queue.message_count(), 0);
        assert_eq!(log.matches("dropped a message").count(), bad.len(), "{log}");
    })
    .await;
}

/// Takes a database away from everyone connected to it, and gives it back, from a connection to the server's own database.
async fn allow_connections(db: &Db, allow: bool) {
    let mut admin = PgConnection::connect(&std::env::var("TEST_DATABASE_URL").unwrap()).await.unwrap();
    let name = db.options.get_database().unwrap();
    sqlx::query(AssertSqlSafe(format!("ALTER DATABASE {name} ALLOW_CONNECTIONS {allow}"))).execute(&mut admin).await.unwrap();
    if !allow {
        sqlx::query("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1")
            .bind(name)
            .execute(&mut admin)
            .await
            .unwrap();
    }
}

// AC18, AC20
#[tokio::test(flavor = "multi_thread")]
async fn ac18_ac20_a_database_outage_loses_and_reorders_nothing() {
    with_rig(&[], "", |mut rig| async move {
        rig.slot(occ(0, "D1", "c1", 1)).await;
        rig.sync().await;

        allow_connections(&rig.db, false).await;
        // Out of order, these would leave other rows: the second car would be taken for a handover of the first.
        rig.slot(leave(10, "D1", "c1", 1)).await;
        rig.slot(occ(20, "D1", "c1", 2)).await;
        rig.slot(leave(30, "D1", "c1", 2)).await;
        rig.slot(occ(40, "D1", "c1", 3)).await;
        rig.service.wait_ready(503);
        assert_eq!(rig.service.get("/healthz").0, 200);
        assert_eq!(rig.service.get("/sessions"), (500, json!({ "error": "internal error" })));
        tokio::time::sleep(Duration::from_millis(2500)).await;

        allow_connections(&rig.db, true).await;
        rig.sync().await;
        rig.service.wait_ready(200);
        let expected = [stay("D1", "c1", 1, 0, Some(10)), stay("D1", "c1", 2, 20, Some(30)), stay("D1", "c1", 3, 40, None)];
        assert_eq!(stays(&rig.sessions()), expected);

        let log = rig.service.stop();
        let passive = QueueDeclareOptions { passive: true, ..QueueDeclareOptions::default() };
        let queue = rig.broker.channel.queue_declare(rig.broker.queue.as_str().into(), passive, FieldTable::default()).await.unwrap();
        rig.broker.remove().await;
        assert_eq!(queue.message_count(), 0, "not acknowledged after the commit");
        assert!(log.contains("could not record an event, trying again"), "{log}");
    })
    .await;
}

// AC18: nothing is acknowledged before it is committed, so a service killed during an outage loses nothing.
#[tokio::test(flavor = "multi_thread")]
async fn ac18_a_service_killed_during_an_outage_loses_nothing() {
    with_rig(&[], "", |mut rig| async move {
        rig.slot(occ(0, "K1", "c1", 1)).await;
        rig.sync().await;

        allow_connections(&rig.db, false).await;
        rig.slot(leave(10, "K1", "c1", 1)).await;
        rig.slot(occ(20, "K1", "c1", 2)).await;
        let passive = QueueDeclareOptions { passive: true, ..QueueDeclareOptions::default() };
        let started = Instant::now();
        // Until the service has taken at least the first of them.
        while rig
            .broker
            .channel
            .queue_declare(rig.broker.queue.as_str().into(), passive, FieldTable::default())
            .await
            .unwrap()
            .message_count()
            >= 2
        {
            assert!(started.elapsed() < Duration::from_secs(15), "nothing was delivered");
            tokio::time::sleep(Duration::from_millis(30)).await;
        }
        tokio::time::sleep(Duration::from_secs(1)).await;
        drop(rig.service); // SIGKILL
        rig.service = Service::start(&rig.settings);
        tokio::time::sleep(Duration::from_secs(1)).await;
        drop(rig.service); // and once more: a few interruptions must not get a good message set aside
        allow_connections(&rig.db, true).await;
        rig.service = Service::start(&rig.settings);
        rig.sync().await;
        assert_eq!(rig.broker.waiting(&format!("{}.dead", rig.broker.queue)).await, 0);

        assert_eq!(stays(&rig.sessions()), [stay("K1", "c1", 1, 0, Some(10)), stay("K1", "c1", 2, 20, None)]);
        rig.finish().await;
    })
    .await;
}

// AC20, AC27: not ready with only one of the two, and ready once the database comes back, prepared.
#[tokio::test(flavor = "multi_thread")]
async fn ac20_ready_needs_the_broker_and_the_database() {
    let Ok(amqp) = std::env::var("TEST_AMQP_URL") else {
        skipped("TEST_AMQP_URL");
        return;
    };
    with_db(|db| async move {
        let (settings, broker) = settings_and_broker(&db, &amqp).await;

        let mut no_broker = settings.clone();
        no_broker.push(("RABBITMQ_PORT", "1".into()));
        let service = Service::start(&no_broker);
        wait_until("the database is prepared", || service.get("/sessions").0 == 200);
        tokio::time::sleep(Duration::from_millis(500)).await;
        assert_eq!(service.get("/readyz").0, 503, "ready without a broker");
        assert_eq!(service.get("/healthz").0, 200);
        service.stop();

        sqlx::query("DROP TABLE parking_sessions, track_plates, alerts, _sqlx_migrations").execute(&db.pool).await.unwrap();
        allow_connections(&db, false).await;
        let service = Service::start(&settings);
        tokio::time::sleep(Duration::from_millis(1500)).await;
        assert_eq!(service.get("/readyz").0, 503, "ready without a database");
        assert_eq!(service.get("/healthz").0, 200);
        allow_connections(&db, true).await;
        service.wait_ready(200);
        assert_eq!(service.get("/sessions"), (200, json!({ "sessions": [], "next_before_id": null })));
        service.stop();
        broker.remove().await;
    })
    .await;
}

// AC19
#[tokio::test(flavor = "multi_thread")]
async fn ac19_no_plate_reaches_the_log() {
    with_rig(&[], "", |mut rig| async move {
        // Postgres quotes the refused row, plate and all, in its error. A refused row is dropped, not tried again.
        sqlx::query("ALTER TABLE track_plates ADD CONSTRAINT refuse CHECK (plate_number <> 'SECRET99')")
            .execute(&rig.db.pool)
            .await
            .unwrap();
        rig.plate(ver(0, "c1", 1, "SECRET99", false)).await;
        rig.sync().await;
        sqlx::query("ALTER TABLE track_plates DROP CONSTRAINT refuse").execute(&rig.db.pool).await.unwrap();
        // The retry path: a table that is missing for a moment.
        sqlx::query("ALTER TABLE track_plates RENAME TO away").execute(&rig.db.pool).await.unwrap();
        rig.plate(ver(1, "c1", 1, "SECRET99", false)).await;
        tokio::time::sleep(Duration::from_millis(500)).await;
        sqlx::query("ALTER TABLE away RENAME TO track_plates").execute(&rig.db.pool).await.unwrap();
        rig.sync().await;
        // Messages the schema refuses, each with the plate where the validator would quote it.
        let good = ver(1, "c1", 1, "SECRET99", false);
        for (from, to) in [
            ("\"SECRET99\"", "\"secret99!\""),
            ("\"SECRET99\"", "[\"SECRET99\"]"),
            ("\"registered\":false", "\"registered\":\"SECRET99\""),
            ("\"camera_id\":\"c1\"", "\"camera_id\":{\"SECRET99\":1}"),
            ("\"registered\":false", "\"SECRET99\":false"),
        ] {
            assert!(good.contains(from), "{good}");
            rig.plate(good.replace(from, to)).await;
        }
        rig.plate("SECRET99".into()).await;
        rig.plate(format!("{good} SECRET99")).await;
        rig.slot(occ(2, "S1", "c1", 1)).await;
        rig.sync().await;
        assert_eq!(rig.plate_of("S1"), "SECRET99");

        assert_eq!(rig.list("/vehicles/SECRET99/sessions", "sessions").len(), 1);
        assert_eq!(rig.service.get("/vehicles/SECRET99/sessions?limit=0").0, 400);
        assert_eq!(rig.service.get("/vehicles/SECRET99/sessions?SECRET99=1").0, 400);
        assert_eq!(rig.service.get_as("/vehicles/SECRET99/sessions", "evil.example").0, 421);
        sqlx::query("ALTER TABLE parking_sessions RENAME TO hidden").execute(&rig.db.pool).await.unwrap();
        assert_eq!(rig.service.get("/vehicles/SECRET99/sessions"), (500, json!({ "error": "internal error" })));
        let log = rig.finish().await;
        assert!(log.contains("could not record an event, trying again"), "{log}");
        assert!(log.contains("the database refused the data"), "{log}");
        assert_eq!(log.matches("dropped a message").count(), 8, "{log}");
        assert!(!log.to_uppercase().contains("SECRET"), "a plate was logged: {log}");
    })
    .await;
}

// AC21
#[tokio::test(flavor = "multi_thread")]
async fn ac21_only_the_listed_hosts() {
    with_rig(&[("ALLOWED_HOSTS", "localhost,park.example")], "", |rig| async move {
        for host in
            ["127.0.0.1", "history-service", "park.example.evil.test", "evil-park.example", "evil.test:3003", "park.example@evil.test"]
        {
            assert_eq!(rig.service.get_as("/sessions", host).0, 421, "{host}");
            assert_eq!(rig.service.get_as("/healthz", host).0, 200, "{host}");
        }
        assert_eq!(rig.service.get_as("/sessions", "park.example").0, 200);
        assert_eq!(rig.service.get_as("/sessions", "park.example:3003").0, 200);
        rig.finish().await;
    })
    .await;
}

fn ids(rows: &[Value]) -> Vec<i64> {
    rows.iter().map(|r| r["id"].as_i64().unwrap()).collect()
}

/// Follows next_before_id to the end and returns the ids in the order they came.
fn walk(rig: &Rig, path: &str, name: &str, limit: usize) -> Vec<i64> {
    let joint = if path.contains('?') { '&' } else { '?' };
    let mut all = Vec::new();
    let mut before = String::new();
    for _ in 0..200 {
        let (status, body) = rig.service.get(&format!("{path}{joint}limit={limit}{before}"));
        assert_eq!(status, 200, "{body}");
        let page = ids(body[name].as_array().unwrap());
        assert!(page.len() <= limit, "{page:?}");
        all.extend(page);
        match body["next_before_id"].as_i64() {
            Some(id) => before = format!("&before_id={id}"),
            None => return all,
        }
    }
    panic!("paging never ends");
}

fn refused(rig: &Rig, path: &str) {
    let (status, body) = rig.service.get(path);
    assert_eq!(status, 400, "{path}: {body}");
    assert!(body["error"].as_str().is_some_and(|e| !e.is_empty()), "{path}: {body}");
}

// AC22, AC24
#[tokio::test(flavor = "multi_thread")]
async fn ac22_ac24_lists_of_sessions() {
    with_rig(&[], "", |rig| async move {
        // 120 closed stays a minute apart: every third in slot B, every fourth of one plate.
        sqlx::query(
            "INSERT INTO parking_sessions (slot_id, camera_id, track_id, plate_number, is_registered, entry_time, exit_time, holder_since)
             SELECT CASE WHEN i % 3 = 0 THEN 'B' ELSE 'A' END, 'c', i, CASE WHEN i % 4 = 0 THEN 'ABC1234' END,
                    CASE WHEN i % 4 = 0 THEN TRUE END, t, t + interval '30 seconds', t
             FROM generate_series(1, 120) AS i, LATERAL (SELECT TIMESTAMPTZ '2026-06-01 08:00Z' + i * interval '1 minute') AS x(t)",
        )
        .execute(&rig.db.pool)
        .await
        .unwrap();
        let newest_first = |keep: fn(i64) -> bool| (1..=120).rev().filter(|i| keep(*i)).collect::<Vec<i64>>();
        let tracks = |path: &str| rig.list(path, "sessions").iter().map(|s| s["track_id"].as_i64().unwrap()).collect::<Vec<_>>();

        // AC22: newest first, 50 by default, 1 to 100.
        assert_eq!(tracks("/sessions"), newest_first(|i| i > 70));
        assert_eq!(tracks("/sessions?limit=100"), newest_first(|i| i > 20));
        assert_eq!(tracks("/sessions?limit=1"), [120]);
        for limit in [1, 7, 40, 100] {
            let all = walk(&rig, "/sessions", "sessions", limit);
            assert_eq!(all.len(), 120, "limit {limit}");
            assert!(all.windows(2).all(|w| w[0] > w[1]), "limit {limit}: {all:?}");
        }
        assert_eq!(walk(&rig, "/sessions?slot_id=B", "sessions", 9).len(), 40);
        // from is included, to is not.
        assert_eq!(tracks("/sessions?from=2026-06-01T08:10:00Z&to=2026-06-01T08:13:00Z"), [12, 11, 10]);
        // 31 days exactly is allowed, one second more is not.
        assert_eq!(tracks("/sessions?from=2026-05-01T08:00:00Z&to=2026-06-01T08:00:00Z"), Vec::<i64>::new());
        assert_eq!(tracks("/sessions?from=2026-06-01T08:00:00Z&to=2026-07-02T08:00:00Z&limit=1"), [120]);
        refused(&rig, "/sessions?from=2026-06-01T08:00:00Z&to=2026-07-02T08:00:01Z");
        // One end given: the other is 31 days away.
        assert_eq!(tracks("/sessions?to=2026-06-01T08:03:00Z"), [2, 1]);
        assert_eq!(tracks("/sessions?from=2026-06-01T09:59:00Z"), [120, 119]);
        assert_eq!(tracks("/sessions?to=2026-07-02T08:05:00Z&limit=100").last(), Some(&21));
        assert_eq!(walk(&rig, "/sessions?to=2026-07-02T08:05:00Z", "sessions", 100).len(), 116);
        assert_eq!(tracks("/sessions?from=2026-05-01T08:05:00Z"), [4, 3, 2, 1]);
        for bad in [
            "limit=-1",
            "limit=",
            "limit=ten",
            "before_id=1.5",
            "from=2026-06-01",
            "from=2026-06-01T08:00:00",
            "to=2026-02-30T00:00:00Z",
            "colour=red",
            "slot_id=123456789012345678901234567890123456789012345678901",
        ] {
            refused(&rig, &format!("/sessions?{bad}"));
        }

        // AC24: one plate however it is written, with the same paging.
        let plate = newest_first(|i| i % 4 == 0);
        for spelling in ["ABC1234", "ABC-1234", "abc%201234", "abc1234", "Abc.12_34", "%20ABC%20-%201234%20"] {
            assert_eq!(tracks(&format!("/vehicles/{spelling}/sessions")), plate, "{spelling}");
        }
        assert_eq!(walk(&rig, "/vehicles/abc-1234/sessions", "sessions", 7).len(), 30);
        assert_eq!(tracks("/vehicles/ABC1234/sessions?from=2026-06-01T08:10:00Z&to=2026-06-01T08:17:00Z"), [16, 12]);
        assert_eq!(tracks("/vehicles/AB/sessions"), Vec::<i64>::new());
        assert_eq!(tracks("/vehicles/ABCDEFGHIJ1234567890/sessions"), Vec::<i64>::new());
        for bad in ["A", "ABCDEFGHIJ1234567890X", "---", "%20", "ABC%211234", "ABC%2F1234", "AB%C3%871234", "ABC%001234"] {
            refused(&rig, &format!("/vehicles/{bad}/sessions"));
        }
        refused(&rig, "/vehicles/ABC1234/sessions?limit=101");
        refused(&rig, "/vehicles/ABC1234/sessions?slot_id=A");
        assert_eq!(tracks(&format!("/sessions?slot_id={}", "%C3%A9".repeat(50))), Vec::<i64>::new(), "50 characters, 100 bytes");

        // AC22: by id, also when an event arrives late: ordered by time, paging by id would skip or repeat rows.
        let late = "INSERT INTO parking_sessions (slot_id, camera_id, track_id, entry_time, holder_since)
            VALUES ('L', 'c', 999, '2026-05-30T08:00:00Z', '2026-05-30T08:00:00Z')";
        sqlx::query(late).execute(&rig.db.pool).await.unwrap();
        assert_eq!(tracks("/sessions?limit=2"), [999, 120]);
        rig.finish().await;
    })
    .await;
}

// AC23
#[tokio::test(flavor = "multi_thread")]
async fn ac23_active_sessions_are_the_open_ones_at_most_1000() {
    with_rig(&[], "", |rig| async move {
        sqlx::query(
            "INSERT INTO parking_sessions (slot_id, camera_id, track_id, entry_time, exit_time, holder_since)
             SELECT 'S' || i, 'c', i, now() - interval '1 hour', CASE WHEN i > 1001 THEN now() END, now() - interval '1 hour'
             FROM generate_series(1, 1010) AS i",
        )
        .execute(&rig.db.pool)
        .await
        .unwrap();
        let open = rig.list("/sessions/active", "sessions");
        assert_eq!(open.len(), 1000);
        assert!(open.iter().all(|s| s["exit_time"].is_null()));
        assert_eq!(ids(&open).into_iter().collect::<BTreeSet<_>>().len(), 1000);
        rig.finish().await;
    })
    .await;
}

// AC25
#[tokio::test(flavor = "multi_thread")]
async fn ac25_lists_of_alerts() {
    with_rig(&[], "", |rig| async move {
        // 120 alerts a minute apart, every third a crash.
        sqlx::query(
            "INSERT INTO alerts (event_id, alert_type, camera_id, details, created_at)
             SELECT gen_random_uuid(), CASE WHEN i % 3 = 0 THEN 'crash' ELSE 'unregistered_parking' END, 'c' || i, '{}',
                    TIMESTAMPTZ '2026-06-01 08:00Z' + i * interval '1 minute'
             FROM generate_series(1, 120) AS i",
        )
        .execute(&rig.db.pool)
        .await
        .unwrap();
        let cameras =
            |path: &str| rig.list(path, "alerts").iter().map(|a| a["camera_id"].as_str().unwrap().to_string()).collect::<Vec<_>>();
        assert_eq!(cameras("/alerts").len(), 50);
        assert_eq!(cameras("/alerts?limit=2"), ["c120", "c119"]);
        assert_eq!(cameras("/alerts?limit=100").len(), 100);
        assert_eq!(cameras("/alerts?type=crash&limit=2"), ["c120", "c117"]);
        assert_eq!(cameras("/alerts?type=unregistered_parking&limit=2"), ["c119", "c118"]);
        assert_eq!(cameras("/alerts?from=2026-06-01T08:10:00Z&to=2026-06-01T08:13:00Z"), ["c12", "c11", "c10"]);
        assert_eq!(walk(&rig, "/alerts", "alerts", 7).len(), 120);
        assert_eq!(walk(&rig, "/alerts?type=crash", "alerts", 8).len(), 40);
        assert_eq!(cameras("/alerts?from=2026-06-01T08:00:00Z&to=2026-07-02T08:00:00Z&limit=1"), ["c120"]);
        for bad in [
            "from=2026-06-01T08:00:00Z&to=2026-07-02T08:00:01Z",
            "type=",
            "type=Crash",
            "limit=0",
            "limit=101",
            "before_id=x",
            "from=today",
            "slot_id=A1",
        ] {
            refused(&rig, &format!("/alerts?{bad}"));
        }
        let late = "INSERT INTO alerts (event_id, alert_type, camera_id, details, created_at)
            VALUES (gen_random_uuid(), 'crash', 'late', '{}', '2026-05-30T08:00:00Z')";
        sqlx::query(late).execute(&rig.db.pool).await.unwrap();
        assert_eq!(cameras("/alerts?limit=2"), ["late", "c120"]);
        rig.finish().await;
    })
    .await;
}

// AC26
#[tokio::test(flavor = "multi_thread")]
async fn ac26_errors_say_nothing_and_the_port_is_local() {
    with_rig(&[], "", |rig| async move {
        sqlx::query("DROP TABLE parking_sessions, alerts").execute(&rig.db.pool).await.unwrap();
        for path in ["/sessions", "/sessions/active", "/vehicles/ABC1234/sessions", "/alerts"] {
            assert_eq!(rig.service.get(path), (500, json!({ "error": "internal error" })), "{path}");
        }
        assert_eq!(rig.service.get("/readyz").0, 503, "ready without its tables");
        rig.finish().await;
    })
    .await;
    let compose = include_str!("../../../../docker-compose.yml");
    let history = compose.split("\n  history-service:\n").nth(1).unwrap().split("\n  api-gateway:\n").next().unwrap();
    let ports: Vec<&str> = history.split("ports:\n").nth(1).unwrap().lines().take_while(|l| l.starts_with("      - ")).collect();
    assert_eq!(ports.len(), 1, "{ports:?}");
    assert!(ports[0].starts_with("      - \"127.0.0.1:"), "{ports:?}");
}

/// The history tables as infra/docker/postgres/init.sql made them at commit 5b0c990, with three open stays in one slot.
/// The newest of them is neither the first nor the last row.
const OLD_DATABASE: &str = "
    CREATE TABLE parking_sessions (id SERIAL PRIMARY KEY, slot_id VARCHAR(50) NOT NULL, camera_id VARCHAR(50) NOT NULL,
        track_id INTEGER NOT NULL, plate_number VARCHAR(20), is_registered BOOLEAN NOT NULL DEFAULT FALSE,
        entry_time TIMESTAMPTZ NOT NULL, exit_time TIMESTAMPTZ);
    CREATE UNIQUE INDEX parking_sessions_open_slot ON parking_sessions (camera_id, slot_id) WHERE exit_time IS NULL;
    CREATE INDEX parking_sessions_plate ON parking_sessions (plate_number);
    CREATE TABLE track_plates (camera_id VARCHAR(50) NOT NULL, track_id INTEGER NOT NULL, plate_number VARCHAR(20) NOT NULL,
        is_registered BOOLEAN NOT NULL, seen_at TIMESTAMPTZ NOT NULL, PRIMARY KEY (camera_id, track_id));
    CREATE TABLE alerts (id SERIAL PRIMARY KEY, event_id UUID UNIQUE, alert_type VARCHAR(30) NOT NULL, severity VARCHAR(10),
        camera_id VARCHAR(50), details JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
    INSERT INTO parking_sessions (slot_id, camera_id, track_id, entry_time, exit_time) VALUES
        ('M1', 'cam-b', 2, '2026-06-01T08:01:00Z', NULL),
        ('M1', 'cam-a', 1, '2026-06-01T08:00:00Z', NULL),
        ('M1', 'cam-c', 3, '2026-06-01T08:00:30Z', NULL),
        ('M2', 'cam-a', 4, '2026-06-01T08:00:00Z', NULL),
        ('M2', 'cam-a', 5, '2026-06-01T07:00:00Z', '2026-06-01T07:30:00Z');";

// AC27
#[tokio::test(flavor = "multi_thread")]
async fn ac27_the_program_upgrades_an_old_database_and_starts_on_it_again() {
    with_rig(&[], OLD_DATABASE, |mut rig| async move {
        let check = |rows: Vec<Value>| {
            let open: Vec<i64> = rows.iter().filter(|s| s["exit_time"].is_null()).map(|s| s["track_id"].as_i64().unwrap()).collect();
            assert_eq!(open, [2, 4], "{rows:?}");
            assert_eq!(rows.len(), 5);
            // Each older duplicate is closed when the next one began.
            assert_eq!((&rows[1]["exit_time"], &rows[2]["exit_time"]), (&json!("2026-06-01T08:00:30Z"), &json!("2026-06-01T08:01:00Z")));
            assert_eq!(rows[4]["exit_time"], "2026-06-01T07:30:00Z", "a closed row was changed");
        };
        check(rig.sessions());
        let before = rig.sessions();

        rig.service.stop();
        rig.service = Service::start(&rig.settings);
        rig.service.wait_ready(200);
        assert_eq!(rig.sessions(), before);

        let index: Vec<String> = sqlx::query_scalar("SELECT indexdef FROM pg_indexes WHERE indexname = 'parking_sessions_open_slot'")
            .fetch_all(&rig.db.pool)
            .await
            .unwrap();
        assert_eq!(index.len(), 1);
        assert!(index[0].contains("USING btree (slot_id) WHERE (exit_time IS NULL)"), "{index:?}");
        // And it records on the upgraded tables.
        rig.slot(occ(100, "M1", "cam-d", 7)).await;
        rig.slot(occ(100, "M3", "cam-d", 8)).await;
        rig.sync().await;
        assert_eq!(rig.list("/sessions/active", "sessions").len(), 3);
        rig.finish().await;
    })
    .await;
}
