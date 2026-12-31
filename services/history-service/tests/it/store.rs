use crate::common::*;
use history_service::store::{Alert, Page, Session, Store};
use serde_json::json;
use time::Duration;

const ALL: Page = Page { from: None, to: None, before_id: None, limit: 100 };

async fn record(store: &Store, events: &[history_service::events::Event]) {
    for event in events {
        store.record(event).await.unwrap();
    }
}

/// Every session, oldest first.
async fn sessions(store: &Store) -> Vec<Session> {
    let mut rows = store.sessions(None, None, &ALL).await.unwrap();
    rows.reverse();
    rows
}

async fn alerts(store: &Store) -> Vec<Alert> {
    store.alerts(None, &ALL).await.unwrap()
}

/// (slot, camera, track, entry, exit) with times in seconds from the start.
async fn stays(store: &Store) -> Vec<(String, String, i32, i64, Option<i64>)> {
    let seconds = |t: time::OffsetDateTime| (t - START).whole_seconds();
    let row = |s: Session| (s.slot_id, s.camera_id, s.track_id, seconds(s.entry_time), s.exit_time.map(seconds));
    sessions(store).await.into_iter().map(row).collect()
}

fn stay(slot: &str, camera: &str, track: i32, entry: i64, exit: Option<i64>) -> (String, String, i32, i64, Option<i64>) {
    (slot.into(), camera.into(), track, entry, exit)
}

#[tokio::test]
async fn occupied_opens_and_free_closes() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[occupied(0, "A1", "cam-1", 5)]).await;
        assert_eq!(stays(&db.store).await, [stay("A1", "cam-1", 5, 0, None)]);
        let new = &sessions(&db.store).await[0];
        assert_eq!((new.plate_number.as_deref(), new.registered), (None, None));
        assert_eq!(db.store.active().await.unwrap().len(), 1);

        record(&db.store, &[freed(60, "A1", "cam-1", 5), freed(70, "A1", "cam-1", 5), freed(70, "B9", "cam-1", 5)]).await;
        assert_eq!(stays(&db.store).await, [stay("A1", "cam-1", 5, 0, Some(60))]);
        assert!(db.store.active().await.unwrap().is_empty());
    })
    .await;
}

#[tokio::test]
async fn a_handover_keeps_one_session_and_its_entry() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[occupied(0, "A1", "cam-1", 5), occupied(10, "A1", "cam-2", 8), occupied(0, "A1", "cam-1", 5)]).await;
        assert_eq!(stays(&db.store).await, [stay("A1", "cam-2", 8, 0, None)]);
        record(&db.store, &[freed(5, "A1", "cam-1", 5)]).await;
        assert_eq!(stays(&db.store).await, [stay("A1", "cam-2", 8, 0, None)], "a free from before the handover is late");
        record(&db.store, &[freed(60, "A1", "cam-2", 8)]).await;
        assert_eq!(stays(&db.store).await, [stay("A1", "cam-2", 8, 0, Some(60))]);
    })
    .await;
}

#[tokio::test]
async fn delivering_everything_again_changes_nothing() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        let events = [
            occupied(0, "A1", "cam-1", 5),
            verified(5, "cam-1", 5, "ABC1234", false),
            occupied(10, "A1", "cam-2", 8),
            freed(60, "A1", "cam-2", 8),
            occupied(60, "A1", "cam-2", 9),
            event("crash.detected.v1", 61, crash_fields()),
        ];
        record(&db.store, &events).await;
        let plates = async || sessions(&db.store).await.into_iter().map(|s| s.plate_number).collect::<Vec<_>>();
        let once = (stays(&db.store).await, alerts(&db.store).await.len());
        let plates_once = plates().await;
        assert_eq!(plates_once, [Some("ABC1234".into()), None]);
        assert_eq!(once.0, [stay("A1", "cam-2", 8, 0, Some(60)), stay("A1", "cam-2", 9, 60, None)]);
        assert_eq!(once.1, 2);
        for event in &events {
            record(&db.store, &[occupied(0, "A1", "cam-1", 5)]).await;
            record(&db.store, std::slice::from_ref(event)).await;
        }
        record(&db.store, &events).await;
        assert_eq!((stays(&db.store).await, alerts(&db.store).await.len()), once);
        assert_eq!(plates().await, plates_once);
    })
    .await;
}

#[tokio::test]
async fn a_snapshot_closes_what_was_missed_and_nothing_else() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        for slot in ["lost", "gone", "kept", "newer"] {
            record(&db.store, &[occupied(if slot == "newer" { 50 } else { 0 }, slot, "cam-1", 5)]).await;
        }
        let listed = |slot: &str, status: &str, updated: i64| {
            let camera = if status == "occupied" { json!("cam-1") } else { json!(null) };
            json!({ "slot_id": slot, "status": status, "camera_id": camera, "updated": text(updated) })
        };
        let slots = json!([listed("lost", "free", 30), listed("kept", "occupied", 0), listed("newer", "free", 40)]);
        record(&db.store, &[event("slot.snapshot.v1", 100, json!({ "slots": slots }))]).await;
        assert_eq!(
            stays(&db.store).await,
            [
                stay("lost", "cam-1", 5, 0, Some(30)),
                stay("gone", "cam-1", 5, 0, Some(100)),
                stay("kept", "cam-1", 5, 0, None),
                stay("newer", "cam-1", 5, 50, None),
            ]
        );
    })
    .await;
}

#[tokio::test]
async fn a_plate_reaches_its_session_in_either_order() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[occupied(0, "A1", "cam-1", 5), verified(5, "cam-1", 5, "AFTER1", true)]).await;
        record(&db.store, &[verified(5, "cam-2", 5, "BEFORE1", true), occupied(20, "A2", "cam-2", 5)]).await;
        record(&db.store, &[occupied(20, "A3", "cam-3", 5)]).await;
        let plates: Vec<_> = sessions(&db.store).await.into_iter().map(|s| (s.plate_number, s.registered)).collect();
        assert_eq!(plates, [(Some("AFTER1".into()), Some(true)), (Some("BEFORE1".into()), Some(true)), (None, None)]);
        assert!(alerts(&db.store).await.is_empty());
    })
    .await;
}

#[tokio::test]
async fn an_old_plate_is_not_given_to_a_new_car_with_the_same_track_id() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[verified(0, "cam-1", 5, "OLD1", false), occupied(601, "A1", "cam-1", 5)]).await;
        assert_eq!(sessions(&db.store).await[0].plate_number, None);
        // The other way round: the track id was given out again while the parked car still counts as the slot's holder.
        record(&db.store, &[verified(1300, "cam-1", 5, "NEW1", false)]).await;
        assert_eq!(sessions(&db.store).await[0].plate_number, None);
        assert!(alerts(&db.store).await.is_empty());
        record(&db.store, &[verified(1950, "cam-1", 6, "NEW2", true)]).await;
        let kept: Vec<String> = sqlx::query_scalar("SELECT plate_number FROM track_plates").fetch_all(&db.pool).await.unwrap();
        assert_eq!(kept, ["NEW2"], "a plate that can no longer be used is not kept");
    })
    .await;
}

#[tokio::test]
async fn the_newest_reading_of_a_plate_wins() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        let events = [occupied(0, "A1", "cam-1", 5), verified(20, "cam-1", 5, "NEWER1", true), verified(10, "cam-1", 5, "OLDER1", false)];
        record(&db.store, &events).await;
        assert_eq!(sessions(&db.store).await[0].plate_number.as_deref(), Some("NEWER1"));
        assert!(alerts(&db.store).await.is_empty(), "the overruled reading raised an alert");
    })
    .await;
}

#[tokio::test]
async fn an_unregistered_car_raises_one_alert_per_session_without_its_plate() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[verified(0, "cam-1", 5, "BAD1", false)]).await;
        assert!(alerts(&db.store).await.is_empty(), "driving past is not parking");
        record(&db.store, &[occupied(1, "A1", "cam-1", 5), verified(2, "cam-1", 5, "BAD1", false), verified(3, "cam-1", 5, "BAD1", false)])
            .await;
        let raised = alerts(&db.store).await;
        assert_eq!(raised.len(), 1);
        let session = sessions(&db.store).await[0].id;
        assert_eq!(raised[0].kind, "unregistered_parking");
        assert_eq!(raised[0].details, Some(json!({ "session_id": session, "slot_id": "A1" })));
        assert_eq!(raised[0].created_at, START + Duration::seconds(1));

        record(&db.store, &[freed(60, "A1", "cam-1", 5), occupied(70, "A1", "cam-1", 5)]).await;
        assert_eq!(alerts(&db.store).await.len(), 2, "the next stay is a new session");
    })
    .await;
}

#[tokio::test]
async fn pages_run_newest_first_without_gaps_or_repeats() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        for i in 0..5 {
            record(&db.store, &[occupied(i * 10, "A1", "cam-1", 5), freed(i * 10 + 5, "A1", "cam-1", 5)]).await;
        }
        let entries = |rows: &[Session]| rows.iter().map(|s| (s.entry_time - START).whole_seconds()).collect::<Vec<_>>();
        let first = db.store.sessions(Some("A1"), None, &Page { limit: 2, ..ALL }).await.unwrap();
        assert_eq!(entries(&first), [40, 30]);
        let rest = db.store.sessions(Some("A1"), None, &Page { before_id: Some(first[1].id), ..ALL }).await.unwrap();
        assert_eq!(entries(&rest), [20, 10, 0]);
        let at = |s| Some(START + Duration::seconds(s));
        let range = db.store.sessions(None, None, &Page { from: at(10), to: at(30), ..ALL }).await.unwrap();
        assert_eq!(entries(&range), [20, 10], "from is included, to is not");
        assert!(db.store.sessions(Some("A2"), None, &ALL).await.unwrap().is_empty());
    })
    .await;
}

/// The tables as infra/docker/postgres/init.sql made them before this service existed.
const OLD_TABLES: &str = "
    CREATE TABLE parking_sessions (id SERIAL PRIMARY KEY, slot_id VARCHAR(50) NOT NULL, camera_id VARCHAR(50) NOT NULL,
        track_id INTEGER NOT NULL, plate_number VARCHAR(20), is_registered BOOLEAN NOT NULL DEFAULT FALSE,
        entry_time TIMESTAMPTZ NOT NULL, exit_time TIMESTAMPTZ);
    CREATE UNIQUE INDEX parking_sessions_open_slot ON parking_sessions (camera_id, slot_id) WHERE exit_time IS NULL;
    CREATE INDEX parking_sessions_plate ON parking_sessions (plate_number);
    CREATE TABLE track_plates (camera_id VARCHAR(50) NOT NULL, track_id INTEGER NOT NULL, plate_number VARCHAR(20) NOT NULL,
        is_registered BOOLEAN NOT NULL, seen_at TIMESTAMPTZ NOT NULL, PRIMARY KEY (camera_id, track_id));
    CREATE TABLE alerts (id SERIAL PRIMARY KEY, event_id UUID UNIQUE, alert_type VARCHAR(30) NOT NULL, severity VARCHAR(10),
        camera_id VARCHAR(50), details JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
    INSERT INTO parking_sessions (slot_id, camera_id, track_id, plate_number, is_registered, entry_time) VALUES
        ('A1', 'cam-1', 1, NULL, FALSE, '2026-06-01T08:00:00Z'),
        ('A1', 'cam-2', 2, 'ABC1234', FALSE, '2026-06-01T08:01:00Z'),
        ('A2', 'cam-1', 3, 'CAB5678', TRUE, '2026-06-01T08:00:00Z');";

#[tokio::test]
async fn the_migration_upgrades_a_database_with_the_old_tables() {
    with_db(|db| async move {
        sqlx::raw_sql(OLD_TABLES).execute(&db.pool).await.unwrap();
        db.store.migrate().await.unwrap();
        db.store.migrate().await.unwrap();
        assert_eq!(
            stays(&db.store).await,
            [stay("A1", "cam-1", 1, 0, Some(60)), stay("A1", "cam-2", 2, 60, None), stay("A2", "cam-1", 3, 0, None)]
        );
        let registered: Vec<_> = sessions(&db.store).await.into_iter().map(|s| s.registered).collect();
        assert_eq!(registered, [None, Some(false), Some(true)]);
        let second =
            "INSERT INTO parking_sessions (slot_id, camera_id, track_id, entry_time, holder_since) VALUES ('A1', 'x', 1, now(), now())";
        assert!(sqlx::query(second).execute(&db.pool).await.is_err(), "a slot took a second open session");
        record(&db.store, &[freed(90, "A1", "cam-2", 2)]).await;
        assert_eq!(db.store.active().await.unwrap().len(), 1);
    })
    .await;
}

/// The two places that describe these tables must not drift apart.
#[tokio::test]
async fn init_sql_and_the_migration_make_the_same_tables() {
    let shape = "SELECT string_agg(line, E'\n' ORDER BY line) FROM (
        SELECT concat_ws(' ', table_name, column_name, data_type, character_maximum_length, is_nullable, column_default) AS line
        FROM information_schema.columns WHERE table_name IN ('parking_sessions', 'track_plates', 'alerts')
        UNION ALL SELECT indexdef FROM pg_indexes WHERE tablename IN ('parking_sessions', 'track_plates', 'alerts')) AS lines";
    with_db(|migrated| async move {
        migrated.store.migrate().await.unwrap();
        let wanted: String = sqlx::query_scalar(shape).fetch_one(&migrated.pool).await.unwrap();
        let new = wanted.clone();
        with_db(|db| async move {
            let wanted = new;
            sqlx::raw_sql(include_str!("../../../../infra/docker/postgres/init.sql")).execute(&db.pool).await.unwrap();
            let made: String = sqlx::query_scalar(shape).fetch_one(&db.pool).await.unwrap();
            assert_eq!(made, wanted);
            db.store.migrate().await.unwrap();
            assert_eq!(sqlx::query_scalar::<_, String>(shape).fetch_one(&db.pool).await.unwrap(), wanted);
        })
        .await;
        with_db(|old| async move {
            sqlx::raw_sql(OLD_TABLES).execute(&old.pool).await.unwrap();
            old.store.migrate().await.unwrap();
            assert_eq!(sqlx::query_scalar::<_, String>(shape).fetch_one(&old.pool).await.unwrap(), wanted, "upgraded");
        })
        .await;
    })
    .await;
}

// AC30
#[tokio::test]
async fn ac30_a_migration_that_cannot_get_its_lock_gives_up_and_can_be_tried_again() {
    with_db(|db| async move {
        sqlx::raw_sql(OLD_TABLES).execute(&db.pool).await.unwrap();
        let mut reader = db.pool.begin().await.unwrap();
        sqlx::query("SELECT count(*) FROM parking_sessions").execute(&mut *reader).await.unwrap();
        let blocked = tokio::time::timeout(std::time::Duration::from_secs(20), db.store.migrate()).await;
        assert_eq!(blocked.expect("it waits for ever"), Err("the database is unavailable (55P03)".to_string()));
        reader.rollback().await.unwrap();
        // From another connection, as after a restart: the failed attempt must not have kept sqlx's own lock.
        let other = Store::new(db.options.clone(), Duration::minutes(10));
        tokio::time::timeout(std::time::Duration::from_secs(5), other.migrate()).await.expect("still locked").unwrap();
    })
    .await;
}

// AC31
#[tokio::test]
async fn ac31_a_snapshot_also_deletes_plates_that_are_too_old_to_use() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[verified(0, "cam-1", 5, "OLD1", true), verified(1, "cam-1", 6, "NEW1", true)]).await;
        record(&db.store, &[event("slot.snapshot.v1", 601, json!({ "slots": [] }))]).await;
        let kept: Vec<String> = sqlx::query_scalar("SELECT plate_number FROM track_plates").fetch_all(&db.pool).await.unwrap();
        assert_eq!(kept, ["NEW1"]);
    })
    .await;
}

// AC2, AC13, AC15: detection restarts, the parked car gets a low track id, and an earlier car's plate is still stored for it.
#[tokio::test]
async fn ac2_a_handover_does_not_bring_an_earlier_cars_plate() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[verified(0, "cam-1", 1, "BAD1", false), occupied(100, "A1", "cam-1", 7)]).await;
        record(&db.store, &[verified(101, "cam-1", 7, "GOOD1", true), occupied(210, "A1", "cam-1", 1)]).await;
        // The same with a car whose own plate was never read.
        record(&db.store, &[occupied(100, "A2", "cam-1", 8), occupied(211, "A2", "cam-1", 1)]).await;
        let plates: Vec<_> = sessions(&db.store).await.into_iter().map(|s| (s.plate_number, s.registered)).collect();
        assert_eq!(plates, [(Some("GOOD1".into()), Some(true)), (None, None)]);
        assert!(alerts(&db.store).await.is_empty());
    })
    .await;
}

// AC13
#[tokio::test]
async fn ac13_a_handover_brings_the_plate_the_new_camera_read() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[verified(0, "cam-2", 8, "READ1", true), occupied(5, "A1", "cam-1", 5), occupied(10, "A1", "cam-2", 8)]).await;
        // A new track id on the same camera, read after the car was announced under its old one.
        record(&db.store, &[occupied(20, "A2", "cam-3", 5), verified(25, "cam-3", 6, "READ2", true), occupied(30, "A2", "cam-3", 6)]).await;
        let plates: Vec<_> = sessions(&db.store).await.into_iter().map(|s| s.plate_number).collect();
        assert_eq!(plates, [Some("READ1".into()), Some("READ2".into())]);
    })
    .await;
}

// AC12
#[tokio::test]
async fn ac12_a_car_across_two_slots_gets_its_plate_in_both() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        record(&db.store, &[occupied(0, "A1", "cam-1", 5), occupied(0, "A2", "cam-1", 5), verified(5, "cam-1", 5, "WIDE1", true)]).await;
        let plates: Vec<_> = sessions(&db.store).await.into_iter().map(|s| s.plate_number).collect();
        assert_eq!(plates, [Some("WIDE1".into()), Some("WIDE1".into())]);
    })
    .await;
}

// AC5, AC6
#[tokio::test]
async fn ac6_a_repeat_is_compared_with_the_latest_stay_not_the_first() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        let events =
            [occupied(0, "A1", "cam-1", 5), freed(10, "A1", "cam-1", 5), occupied(20, "A1", "cam-1", 6), freed(30, "A1", "cam-1", 6)];
        record(&db.store, &events).await;
        record(&db.store, &events[2..3]).await;
        assert_eq!(stays(&db.store).await, [stay("A1", "cam-1", 5, 0, Some(10)), stay("A1", "cam-1", 6, 20, Some(30))]);
        // A handover and an exit at the same moment.
        let handover = occupied(60, "A2", "cam-2", 8);
        record(&db.store, &[occupied(40, "A2", "cam-1", 5), handover.clone(), freed(60, "A2", "cam-2", 8), handover]).await;
        assert_eq!(stays(&db.store).await[2..], [stay("A2", "cam-2", 8, 40, Some(60))]);
    })
    .await;
}

// AC11
#[tokio::test]
async fn ac11_an_older_reading_does_not_win_after_old_plates_are_deleted() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        let older = verified(5, "cam-1", 5, "AAAA", false);
        record(&db.store, &[occupied(0, "A1", "cam-1", 5), verified(20, "cam-1", 5, "BBBB", true)]).await;
        let listed = json!([{ "slot_id": "A1", "status": "occupied", "camera_id": "cam-1", "updated": text(0) }]);
        record(&db.store, &[event("slot.snapshot.v1", 700, json!({ "slots": listed })), older]).await;
        assert_eq!(sessions(&db.store).await[0].plate_number.as_deref(), Some("BBBB"));
        assert!(alerts(&db.store).await.is_empty());
        // Once the car has left, its plate is no longer needed here.
        record(&db.store, &[freed(710, "A1", "cam-1", 5), event("slot.snapshot.v1", 720, json!({ "slots": [] }))]).await;
        let kept: i64 = sqlx::query_scalar("SELECT count(*) FROM track_plates").fetch_one(&db.pool).await.unwrap();
        assert_eq!(kept, 0);
    })
    .await;
}

// AC32
#[tokio::test]
async fn ac32_calls_that_never_end_do_not_use_up_the_connections() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        let mut lock = db.pool.begin().await.unwrap();
        sqlx::query("LOCK TABLE parking_sessions IN ACCESS EXCLUSIVE MODE").execute(&mut *lock).await.unwrap();
        let give_up = || tokio::time::timeout(std::time::Duration::from_secs(1), db.store.active());
        let stuck = tokio::join!(give_up(), give_up(), give_up(), give_up(), give_up());
        assert!(stuck.0.is_err() && stuck.1.is_err() && stuck.2.is_err() && stuck.3.is_err() && stuck.4.is_err(), "nothing was stuck");
        let event = occupied(0, "A1", "cam-1", 5);
        assert!(tokio::time::timeout(std::time::Duration::from_secs(1), db.store.record(&event)).await.is_err());
        assert!(db.store.alerts(None, &ALL).await.unwrap().is_empty());
        // Nor may they go on waiting inside Postgres, whose connections all services share.
        let waiting = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'";
        let started = std::time::Instant::now();
        while sqlx::query_scalar::<_, i64>(waiting).fetch_one(&db.pool).await.unwrap() > 0 {
            assert!(started.elapsed() < std::time::Duration::from_secs(12), "abandoned calls still wait in the database");
            tokio::time::sleep(std::time::Duration::from_millis(200)).await;
        }
        lock.rollback().await.unwrap();
    })
    .await;
}

// AC20
#[tokio::test]
async fn ac20_a_database_that_refuses_writes_is_not_ready() {
    with_db(|db| async move {
        db.store.migrate().await.unwrap();
        db.store.ping().await.unwrap();
        let read_only = Store::new(db.options.clone().options([("default_transaction_read_only", "on")]), Duration::minutes(10));
        assert!(read_only.ping().await.is_err());
    })
    .await;
}
