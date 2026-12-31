//! The built program against a real Postgres and RabbitMQ:
//! TEST_DATABASE_URL=postgres://user:pass@host:port/postgres TEST_AMQP_URL=amqp://user:pass@host:port cargo test
//! The HTTP rules that need neither run always.

use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    process::{Child, Command, Stdio},
    sync::atomic::{AtomicU16, Ordering},
    time::{Duration, Instant},
};

use crate::common::*;
use lapin::{BasicProperties, Channel, Connection, ConnectionProperties, options::*, types::FieldTable, uri::AMQPUri};
use serde_json::{Value, json};
use uuid::Uuid;

pub struct Service {
    process: Child,
    pub port: u16,
}

impl Drop for Service {
    fn drop(&mut self) {
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

impl Service {
    pub fn start(settings: &[(&str, String)]) -> Self {
        let port = free_port();
        let process = Command::new(env!("CARGO_BIN_EXE_history-service"))
            .env_clear()
            .env("PORT", port.to_string())
            .env("EVENT_SCHEMA_DIR", concat!(env!("CARGO_MANIFEST_DIR"), "/../../shared/events"))
            .envs(settings.iter().map(|(name, value)| (name, value)))
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let service = Self { process, port };
        wait_until("it listens", || TcpStream::connect(("127.0.0.1", port)).is_ok());
        service
    }

    /// With neither a database nor a broker: both addresses refuse at once.
    fn alone() -> Self {
        let nowhere = |name| (name, "127.0.0.1".to_string());
        let closed = |name| (name, "1".to_string());
        Self::start(&[nowhere("POSTGRES_HOST"), closed("POSTGRES_PORT"), nowhere("RABBITMQ_HOST"), closed("RABBITMQ_PORT")])
    }

    pub fn get(&self, path: &str) -> (u16, Value) {
        self.get_as(path, "localhost")
    }

    pub fn get_as(&self, path: &str, host: &str) -> (u16, Value) {
        let mut stream = TcpStream::connect(("127.0.0.1", self.port)).unwrap();
        write!(stream, "GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n").unwrap();
        let mut answer = String::new();
        stream.read_to_string(&mut answer).unwrap();
        let (head, body) = answer.split_once("\r\n\r\n").unwrap();
        (head.split(' ').nth(1).unwrap().parse().unwrap(), serde_json::from_str(body).unwrap_or(Value::Null))
    }

    /// Asks it to stop as Docker does, and returns everything it logged.
    pub fn stop(mut self) -> String {
        Command::new("kill").arg(self.process.id().to_string()).status().unwrap();
        let mut log = String::new();
        self.process.stdout.take().unwrap().read_to_string(&mut log).unwrap();
        assert!(self.process.wait().unwrap().success(), "{log}");
        log
    }
}

/// Tests run side by side, and a port the system calls free may be handed to another test a moment later. So each takes the
/// next number of a row of its own, below the range the system hands out from.
fn free_port() -> u16 {
    static NEXT: AtomicU16 = AtomicU16::new(0);
    let first = 20_000 + (std::process::id() % 10_000) as u16;
    loop {
        let port = first + NEXT.fetch_add(1, Ordering::Relaxed);
        if TcpListener::bind(("127.0.0.1", port)).is_ok() {
            return port;
        }
    }
}

pub fn wait_until(what: &str, mut done: impl FnMut() -> bool) {
    let started = Instant::now();
    while !done() {
        assert!(started.elapsed() < Duration::from_secs(15), "waited too long until {what}");
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[test]
fn healthy_but_not_ready_without_its_database() {
    let service = Service::alone();
    assert_eq!(service.get("/healthz"), (200, json!({ "status": "ok" })));
    assert_eq!(service.get("/readyz").0, 503);
    let check = |port: u16| {
        let program = env!("CARGO_BIN_EXE_history-service");
        Command::new(program).arg("healthcheck").env("PORT", port.to_string()).status().unwrap().success()
    };
    assert!(check(service.port));
    assert!(!check(1));
    service.stop();
}

#[test]
fn only_known_hosts_are_served() {
    let service = Service::alone();
    for path in ["/readyz", "/sessions", "/sessions/active", "/vehicles/ABC1234/sessions", "/alerts", "/nothing"] {
        assert_eq!(service.get_as(path, "evil.example").0, 421, "{path}");
    }
    assert_eq!(service.get_as("/healthz", "evil.example").0, 200);
    assert_eq!(service.get_as("/nothing", "LOCALHOST:3003"), (404, json!({ "error": "not found" })));
}

#[test]
fn bad_parameters_get_a_reason() {
    let service = Service::alone();
    for path in [
        "/sessions?limit=0",
        "/sessions?limit=101",
        "/sessions?before_id=x",
        "/sessions?from=today",
        "/sessions?from=2026-01-01T00:00:00Z&to=2026-02-01T00:00:01Z",
        "/sessions?slot_id=",
        "/sessions?slot_id=%00",
        "/sessions?plate=ABC1234",
        "/sessions/active?limit=5",
        "/vehicles/AB%C3%87/sessions",
        "/vehicles/%27%20OR%201=1/sessions",
        "/alerts?type=fire",
    ] {
        let (status, body) = service.get(path);
        assert_eq!(status, 400, "{path}");
        assert!(body["error"].is_string(), "{path}");
    }
}

#[test]
fn a_bad_setting_stops_it_at_start() {
    let program = env!("CARGO_BIN_EXE_history-service");
    let output = Command::new(program).env_clear().env("PORT", "zero").output().unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8(output.stdout).unwrap().contains("PORT must be a whole number from 1 to 65535"));
}

pub struct Broker {
    pub _connection: Connection,
    pub channel: Channel,
    pub queue: String,
    pub exchange: String,
}

impl Broker {
    pub async fn send(&self, key: &str, body: &[u8]) {
        let options = BasicPublishOptions::default();
        self.channel.basic_publish(self.exchange.as_str().into(), key.into(), options, body, BasicProperties::default()).await.unwrap();
    }

    /// How many messages a queue holds.
    pub async fn waiting(&self, queue: &str) -> u32 {
        let options = QueueDeclareOptions { passive: true, ..Default::default() };
        self.channel.queue_declare(queue.into(), options, FieldTable::default()).await.unwrap().message_count()
    }

    pub async fn remove(&self) {
        for queue in [self.queue.clone(), format!("{}.dead", self.queue)] {
            self.channel.queue_delete(queue.into(), QueueDeleteOptions::default()).await.unwrap();
        }
        self.channel.exchange_delete(self.exchange.as_str().into(), ExchangeDeleteOptions::default()).await.unwrap();
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn events_from_the_broker_become_history_over_http() {
    let Ok(amqp) = std::env::var("TEST_AMQP_URL") else {
        eprintln!("SKIPPED: set TEST_AMQP_URL to run against a real RabbitMQ");
        return;
    };
    with_db(|db| async move {
        let name = format!("history-test-{}", Uuid::new_v4().simple());
        let uri: AMQPUri = amqp.parse().unwrap();
        let connection = Connection::connect(&amqp, ConnectionProperties::default()).await.unwrap();
        let channel = connection.create_channel().await.unwrap();
        let broker = Broker { _connection: connection, channel, queue: name.clone(), exchange: name.clone() };

        let password = url_password(&std::env::var("TEST_DATABASE_URL").unwrap());
        let settings = [
            ("POSTGRES_HOST", db.options.get_host().to_string()),
            ("POSTGRES_PORT", db.options.get_port().to_string()),
            ("POSTGRES_USER", db.options.get_username().to_string()),
            ("POSTGRES_PASSWORD", password),
            ("POSTGRES_DB", db.options.get_database().unwrap().to_string()),
            ("RABBITMQ_HOST", uri.authority.host.clone()),
            ("RABBITMQ_PORT", uri.authority.port.to_string()),
            ("RABBITMQ_USER", uri.authority.userinfo.username.clone()),
            ("RABBITMQ_PASSWORD", uri.authority.userinfo.password.clone()),
            ("RABBITMQ_QUEUE", name.clone()),
            ("RABBITMQ_EXCHANGE", name),
        ];
        let service = Service::start(&settings);
        wait_until("it is ready", || service.get("/readyz").0 == 200);

        let slot = |status: &str, seconds| body(seconds, slot_fields(status, "A1", "cam-1", 5));
        broker.send("slot.updated.v1", b"not json ABC1234").await;
        broker.send("vehicle.verified.v1", body(0, json!({ "plate_number": "ABC1234" })).as_bytes()).await;
        broker.send("vehicle.verified.v1", body(0, verified_fields("cam-1", 5, "ABC1234", false)).as_bytes()).await;
        broker.send("slot.updated.v1", slot("occupied", 10).as_bytes()).await;
        broker.send("crash.detected.v1", body(20, crash_fields()).as_bytes()).await;
        wait_until("all events arrived", || service.get("/alerts").1["alerts"].as_array().is_some_and(|a| a.len() == 2));

        let open = &service.get("/sessions/active").1["sessions"][0];
        assert_eq!((&open["slot_id"], &open["plate_number"], &open["registered"]), (&json!("A1"), &json!("ABC1234"), &json!(false)));
        assert_eq!((&open["entry_time"], &open["exit_time"]), (&json!("2026-06-01T08:00:10Z"), &json!(null)));
        for (path, count) in [
            ("/sessions", 1),
            ("/sessions?slot_id=A1&from=2026-06-01T00:00:00Z", 1),
            ("/sessions?slot_id=A2", 0),
            ("/vehicles/abc-1234/sessions", 1),
            ("/vehicles/CAB5678/sessions", 0),
        ] {
            assert_eq!(service.get(path).1["sessions"].as_array().unwrap().len(), count, "{path}");
        }
        assert_eq!(service.get("/alerts?type=crash&limit=1").1["alerts"][0]["severity"], "high");
        assert!(service.get("/alerts?type=crash&limit=1").1["next_before_id"].is_i64());
        assert_eq!(service.get("/alerts?type=crash").1["next_before_id"], json!(null));

        // The queue is durable: what is sent while the service is down is there when it returns.
        let first_log = service.stop();
        broker.send("slot.updated.v1", slot("free", 70).as_bytes()).await;
        let service = Service::start(&settings);
        wait_until("the free arrived", || {
            let (status, body) = service.get("/sessions/active");
            status == 200 && body["sessions"] == json!([])
        });
        assert_eq!(service.get("/sessions").1["sessions"][0]["exit_time"], "2026-06-01T08:01:10Z");

        // A table that vanishes stands for any database failure: the event waits, and is recorded once it is back.
        sqlx::query("ALTER TABLE alerts RENAME TO hidden").execute(&db.pool).await.unwrap();
        broker.send("crash.detected.v1", body(80, crash_fields()).as_bytes()).await;
        assert_eq!(service.get("/alerts"), (500, json!({ "error": "internal error" })));
        std::thread::sleep(Duration::from_millis(500));
        sqlx::query("ALTER TABLE hidden RENAME TO alerts").execute(&db.pool).await.unwrap();
        wait_until("the crash is recorded", || service.get("/alerts?type=crash").1["alerts"].as_array().is_some_and(|a| a.len() == 2));

        let log = first_log + &service.stop();
        broker.remove().await;
        assert_eq!(log.matches("dropped a message").count(), 2, "{log}");
        assert!(log.contains("could not record an event, trying again"), "{log}");
        assert!(!log.to_uppercase().contains("ABC"), "a plate was logged: {log}");
    })
    .await;
}

pub fn url_password(url: &str) -> String {
    url.split_once("://").and_then(|(_, rest)| rest.split_once('@')).and_then(|(user, _)| user.split_once(':')).unwrap().1.into()
}
