//! Messages and requests made to break the service. Needs TEST_DATABASE_URL and TEST_AMQP_URL.

use std::{
    io::{Read, Write},
    net::TcpStream,
    time::Duration,
};

use crate::{acceptance::*, common::*};
use lapin::{
    options::QueueDeclareOptions,
    types::{AMQPValue, FieldTable},
    uri::AMQPUri,
};
use serde_json::{Value, json};

/// Publishes with a content type that is not UTF-8. No client library sends that, so this writes the frames itself.
fn send_unreadable(exchange: &str, key: &str, body: &[u8]) {
    fn short(text: &[u8]) -> Vec<u8> {
        [&[text.len() as u8], text].concat()
    }
    fn frame(kind: u8, channel: u16, payload: &[u8]) -> Vec<u8> {
        [&[kind][..], &channel.to_be_bytes(), &(payload.len() as u32).to_be_bytes(), payload, &[0xCE]].concat()
    }
    fn method(channel: u16, class: u16, id: u16, arguments: &[u8]) -> Vec<u8> {
        frame(1, channel, &[&class.to_be_bytes()[..], &id.to_be_bytes(), arguments].concat())
    }
    let uri: AMQPUri = std::env::var("TEST_AMQP_URL").unwrap().parse().unwrap();
    let login = format!("\0{}\0{}", uri.authority.userinfo.username, uri.authority.userinfo.password);
    let login = [&(login.len() as u32).to_be_bytes()[..], login.as_bytes()].concat();
    let goodbye = [&200_u16.to_be_bytes()[..], &[0], &[0; 4]].concat();
    let content = [&60_u16.to_be_bytes()[..], &[0; 2], &(body.len() as u64).to_be_bytes(), &[0x80, 0], &short(&[0xFF, 0xFE])].concat();
    let mut stream = TcpStream::connect((uri.authority.host.as_str(), uri.authority.port)).unwrap();
    stream.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
    for part in [
        b"AMQP\0\0\x09\x01".to_vec(),
        method(0, 10, 11, &[&[0; 4][..], &short(b"PLAIN"), &login, &short(b"en_US")].concat()),
        method(0, 10, 31, &[0, 10, 0, 2, 0, 0, 0, 0]),
        method(0, 10, 40, &[&short(b"/")[..], &[0, 0]].concat()),
        method(1, 20, 10, &[0]),
        method(1, 60, 40, &[&[0; 2][..], &short(exchange.as_bytes()), &short(key.as_bytes()), &[0]].concat()),
        frame(2, 1, &content),
        frame(3, 1, body),
        method(1, 20, 40, &goodbye),
        method(0, 10, 50, &goodbye),
    ] {
        stream.write_all(&part).unwrap();
    }
    // The broker confirms the goodbye (connection.close-ok) once it has handled everything before it.
    let (goodbye, mut answer) = (method(0, 10, 51, &[]), Vec::new());
    while !answer.ends_with(&goodbye) {
        let mut byte = [0];
        stream.read_exact(&mut byte).unwrap();
        answer.push(byte[0]);
    }
}

// AC28
#[tokio::test(flavor = "multi_thread")]
async fn ac28_a_message_the_client_library_cannot_read_does_not_block_the_queue() {
    with_rig(&[], "", |mut rig| async move {
        send_unreadable(&rig.broker.exchange, "slot.updated.v1", occ(0, "BAD", "c1", 1).as_bytes());
        rig.service.wait_ready(503); // AC20: it says so while the broker is gone
        rig.slot(occ(1, "GOOD", "c1", 1)).await;
        rig.slot(leave(2, "GOOD", "c1", 1)).await;
        rig.sync_within(Duration::from_secs(50)).await;
        assert_eq!(stays(&rig.sessions()), [stay("GOOD", "c1", 1, 1, Some(2))]);
        let dead = format!("{}.dead", rig.broker.queue);
        assert_eq!(rig.broker.waiting(&dead).await, 1, "the message was not set aside");
        // Refused by the broker if these are not the limits the queue was made with: 1000 messages, 7 days.
        let mut limits = FieldTable::default();
        limits.insert("x-max-length".into(), AMQPValue::LongInt(1000));
        limits.insert("x-message-ttl".into(), AMQPValue::LongInt(7 * 24 * 3600 * 1000));
        let durable = QueueDeclareOptions { durable: true, ..Default::default() };
        rig.broker.channel.queue_declare(dead.as_str().into(), durable, limits).await.unwrap();
        rig.finish().await;
    })
    .await;
}

#[tokio::test(flavor = "multi_thread")]
async fn ac17_ac22_a_time_the_api_cannot_write_is_refused() {
    with_rig(&[], "", |mut rig| async move {
        let mut early: Value = serde_json::from_str(&occ(0, "OLD", "c1", 1)).unwrap();
        for time in ["0000-01-01T00:00:00+01:00", "1969-12-31T23:59:59Z"] {
            early["timestamp"] = json!(time);
            rig.slot(early.to_string()).await;
        }
        rig.slot(occ(1, "NEW", "c1", 1)).await;
        rig.sync().await;
        assert_eq!(stays(&rig.sessions()), [stay("NEW", "c1", 1, 1, None)]);
        for (path, status) in [
            ("/sessions?to=9999-12-31T23:59:59-01:00", 400),
            ("/sessions?from=0000-01-01T00:00:00%2B01:00", 400),
            ("/sessions?from=9999-12-31T23:59:59-01:00", 400),
            ("/sessions?slot_id=NEW&slot_id=OLD", 400),
            ("/alerts?limit=5&limit=5", 400),
        ] {
            assert_eq!(rig.service.get(path).0, status, "{path}");
        }
        let log = rig.finish().await;
        assert_eq!(log.matches("dropped a message").count(), 2, "{log}");
    })
    .await;
}

// AC29
#[tokio::test(flavor = "multi_thread")]
async fn ac29_a_flood_of_sessions_does_not_stall_what_comes_after() {
    // One vehicle in 60,000 slots at once: what a forger can send within a minute.
    with_rig(&[], "", |mut rig| async move {
        let flood = "INSERT INTO parking_sessions (slot_id, camera_id, track_id, entry_time, holder_since)
            SELECT 'f' || n, 'c1', 1, '2026-06-01T08:00:00Z', '2026-06-01T08:00:00Z' FROM generate_series(1, 60000) AS n";
        sqlx::query(flood).execute(&rig.db.pool).await.unwrap();
        rig.plate(ver(10, "c1", 1, "BAD1", false)).await;
        rig.sync_within(Duration::from_secs(5)).await;
        assert_eq!(rig.alerts().len(), 10, "one car raises at most 10 alerts");
        rig.send("slot.snapshot.v1", body(20, json!({ "slots": [listed("f1", "occupied", 0), listed("f2", "free", 15)] }))).await;
        rig.sync_within(Duration::from_secs(10)).await;
        let open: Vec<(String, i64)> = sqlx::query_as(
            "SELECT CASE slot_id WHEN 'f1' THEN 'open' WHEN 'f2' THEN 'free' ELSE 'gone' END AS kind,
                (extract(epoch FROM coalesce(exit_time, entry_time) - '2026-06-01T08:00:00Z'))::bigint AS at
                FROM parking_sessions WHERE slot_id IN ('f1', 'f2', 'f3', 'f60000') ORDER BY slot_id",
        )
        .fetch_all(&rig.db.pool)
        .await
        .unwrap();
        let expected = [("open", 0), ("free", 15), ("gone", 20), ("gone", 20)];
        assert_eq!(open, expected.map(|(kind, at)| (kind.to_string(), at)));
        let log = rig.finish().await;
        assert!(!log.contains("trying again"), "{log}");
    })
    .await;
}
