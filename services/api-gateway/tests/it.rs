//! .claude/acceptance/api-gateway.md, against the built program, a real Postgres and a stand-in for the services behind it:
//! TEST_DATABASE_URL=postgres://user:pass@host:port/postgres cargo test

use std::{
    io::{Read, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    process::{Child, Command, Output, Stdio},
    str::FromStr,
    sync::{
        Arc, Mutex,
        atomic::{AtomicU16, Ordering},
    },
    time::{Duration, Instant},
};

use api_gateway::auth::{Claims, Role, Tokens};
use axum::{Json, Router, extract::Request, http::StatusCode};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use sqlx::{AssertSqlSafe, Connection, PgConnection, PgPool, postgres::PgConnectOptions};

const SECRET: &str = "0123456789abcdef0123456789abcdef";
const PASSWORD: &str = "correct horse battery";

struct Gateway {
    process: Child,
    port: u16,
}

impl Drop for Gateway {
    fn drop(&mut self) {
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

struct Answer {
    status: u16,
    head: String,
    body: Value,
}

fn program(settings: &[(&str, String)]) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_api-gateway"));
    command.env_clear().envs(settings.iter().map(|(name, value)| (name, value)));
    command
}

fn read_answer(stream: &mut TcpStream) -> Option<Answer> {
    let mut text = String::new();
    stream.read_to_string(&mut text).ok()?;
    let (head, body) = text.split_once("\r\n\r\n")?;
    let status = head.split(' ').nth(1)?.parse().ok()?;
    Some(Answer { status, head: head.to_lowercase(), body: serde_json::from_str(body).unwrap_or(Value::Null) })
}

impl Gateway {
    fn start(settings: &[(&str, String)]) -> Self {
        static NEXT: AtomicU16 = AtomicU16::new(0);
        // Below the range the system hands ports out from, so tests side by side do not take each other's.
        let first = 10_000 + (std::process::id() % 9_000) as u16;
        let port = loop {
            let port = first + NEXT.fetch_add(1, Ordering::Relaxed);
            if TcpListener::bind(("127.0.0.1", port)).is_ok() {
                break port;
            }
        };
        let process = program(settings).env("PORT", port.to_string()).stdout(Stdio::piped()).spawn().unwrap();
        let mut gateway = Self { process, port };
        wait_until("it listens", || {
            assert!(gateway.process.try_wait().unwrap().is_none(), "it ended at once");
            TcpStream::connect(("127.0.0.1", port)).is_ok()
        });
        gateway
    }

    fn connect(&self) -> TcpStream {
        let stream = TcpStream::connect(("127.0.0.1", self.port)).unwrap();
        stream.set_read_timeout(Some(Duration::from_secs(30))).unwrap();
        stream
    }

    fn ask(&self, method: &str, path: &str, headers: &str, body: &str) -> Answer {
        let mut stream = self.connect();
        let length = body.len();
        write!(stream, "{method} {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Length: {length}\r\n{headers}\r\n{body}")
            .unwrap();
        read_answer(&mut stream).unwrap_or_else(|| panic!("no answer to {method} {path}"))
    }

    fn get(&self, path: &str, token: &str) -> Answer {
        self.ask("GET", path, &format!("Authorization: Bearer {token}\r\n"), "")
    }

    fn login(&self, email: &str, password: &str) -> Answer {
        let body = json!({ "email": email, "password": password }).to_string();
        self.ask("POST", "/api/auth/login", "Content-Type: application/json\r\n", &body)
    }

    fn token(&self, email: &str) -> String {
        let answer = self.login(email, PASSWORD);
        assert_eq!(answer.status, 200, "{}", answer.body);
        answer.body["token"].as_str().unwrap().to_string()
    }

    /// Asks it to stop as Docker does, and returns everything it logged.
    fn stop(mut self) -> String {
        Command::new("kill").arg(self.process.id().to_string()).status().unwrap();
        let mut log = String::new();
        self.process.stdout.take().unwrap().read_to_string(&mut log).unwrap();
        assert!(self.process.wait().unwrap().success(), "{log}");
        log
    }
}

fn wait_until(what: &str, mut done: impl FnMut() -> bool) {
    let started = Instant::now();
    while !done() {
        assert!(started.elapsed() < Duration::from_secs(15), "waited too long until {what}");
        std::thread::sleep(Duration::from_millis(50));
    }
}

/// Stands in for all three services: remembers what arrives as "METHOD uri" with headers and body.
#[derive(Clone, Default)]
struct Behind {
    seen: Arc<Mutex<Vec<(String, String, String)>>>,
}

impl Behind {
    async fn start(&self) -> SocketAddr {
        let seen = self.seen.clone();
        let app = Router::new().fallback(async move |request: Request| {
            let line = format!("{} {}", request.method(), request.uri());
            let wait = match (request.uri().path(), request.uri().query()) {
                ("/gaps", _) => 60,
                (_, Some("wait")) => 2,
                _ => 0,
            };
            let status = match (request.method().as_str(), request.uri().path()) {
                ("DELETE", _) => StatusCode::NO_CONTENT,
                (_, "/vehicles/MISSING1") => StatusCode::NOT_FOUND,
                (_, "/vehicles/BROKEN1") => StatusCode::INTERNAL_SERVER_ERROR,
                _ => StatusCode::CREATED,
            };
            let headers = format!("{:?}", request.headers()).to_lowercase();
            let body = String::from_utf8(request.into_body().collect().await.unwrap().to_bytes().to_vec()).unwrap();
            seen.lock().unwrap().push((line.clone(), headers, body));
            tokio::time::sleep(Duration::from_secs(wait)).await;
            (status, [("x-inside", "secret")], Json(json!({ "got": line })))
        });
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        tokio::spawn(async move { axum::serve(listener, app).await });
        address
    }

    fn take(&self) -> Vec<(String, String, String)> {
        std::mem::take(&mut self.seen.lock().unwrap())
    }
}

struct Rig {
    pool: PgPool,
    settings: Vec<(&'static str, String)>,
    behind: Behind,
}

/// Runs a test on a database of its own, prepared by `sql`.
async fn with_rig<F: Future<Output = ()>>(sql: &'static str, test: impl FnOnce(Rig) -> F) {
    let Ok(url) = std::env::var("TEST_DATABASE_URL") else {
        let name = std::thread::current().name().unwrap_or("a test").to_string();
        // Written past the test harness, which hides what a passing test prints.
        let _ = writeln!(std::io::stderr(), "SKIPPED {name}: TEST_DATABASE_URL is not set");
        return;
    };
    let server = PgConnectOptions::from_str(&url).unwrap();
    let name = format!("gateway_test_{}", uuid::Uuid::new_v4().simple());
    let mut admin = PgConnection::connect_with(&server).await.unwrap();
    sqlx::query(AssertSqlSafe(format!("CREATE DATABASE {name}"))).execute(&mut admin).await.unwrap();
    let pool = PgPool::connect_with(server.clone().database(&name)).await.unwrap();
    if !sql.is_empty() {
        sqlx::raw_sql(sql).execute(&pool).await.unwrap();
    }
    let behind = Behind::default();
    let address = behind.start().await.to_string();
    let password = url.split_once("://").and_then(|(_, r)| r.split_once('@')).and_then(|(u, _)| u.split_once(':')).unwrap().1;
    let settings = vec![
        ("POSTGRES_HOST", server.get_host().to_string()),
        ("POSTGRES_PORT", server.get_port().to_string()),
        ("POSTGRES_USER", server.get_username().to_string()),
        ("POSTGRES_PASSWORD", password.to_string()),
        ("POSTGRES_DB", name.clone()),
        ("JWT_SECRET", SECRET.to_string()),
        ("VERIFICATION_ADDR", address.clone()),
        ("AGGREGATOR_ADDR", address.clone()),
        ("HISTORY_ADDR", address),
    ];
    test(Rig { pool, settings, behind }).await;
    sqlx::query(AssertSqlSafe(format!("DROP DATABASE {name} WITH (FORCE)"))).execute(&mut admin).await.unwrap();
}

impl Rig {
    fn with(&self, extra: &[(&'static str, &str)]) -> Vec<(&'static str, String)> {
        self.settings.iter().cloned().chain(extra.iter().map(|(name, value)| (*name, value.to_string()))).collect()
    }

    fn create(&self, email: &str, role: &str, password: &str) -> Output {
        let mut child = program(&self.settings)
            .args(["create-user", email, role])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let _ = writeln!(child.stdin.take().unwrap(), "{password}"); // it may have refused the email already
        child.wait_with_output().unwrap()
    }

    /// A gateway with one admin and one viewer.
    fn start(&self, extra: &[(&'static str, &str)]) -> Gateway {
        for (email, role) in [("admin@example.org", "admin"), ("viewer@example.org", "viewer")] {
            assert!(self.create(email, role, PASSWORD).status.success());
        }
        Gateway::start(&self.with(extra))
    }
}

fn unix_now() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs()
}

// GW1, GW2, GW3, GW4
#[tokio::test(flavor = "multi_thread")]
async fn gw1_to_gw4_login_and_who_am_i() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[("LOGIN_PER_MIN", "100"), ("TOKEN_TTL_SEC", "120")]);
        let answer = gateway.login(" Viewer@Example.ORG", PASSWORD);
        assert_eq!(answer.status, 200);
        assert_eq!((&answer.body["role"], &answer.body["expires_in"]), (&json!("viewer"), &json!(120)));
        assert!(answer.head.contains("cache-control: no-store"), "{}", answer.head);
        let me = gateway.get("/api/auth/me", answer.body["token"].as_str().unwrap());
        assert_eq!((me.status, &me.body["email"], &me.body["role"]), (200, &json!("viewer@example.org"), &json!("viewer")));

        // GW2: the same answer, and about the same work.
        let timed = |email: &str| {
            let started = Instant::now();
            let answer = gateway.login(email, "wrong password 123");
            assert_eq!((answer.status, &answer.body), (401, &json!({ "error": "wrong email or password" })), "{email}");
            started.elapsed()
        };
        timed("nobody@example.org"); // the first one also makes the stand-in hash
        let fastest = |email: &str| (0..5).map(|_| timed(email)).min().unwrap();
        let (known, unknown, unreadable) = (fastest("viewer@example.org"), fastest("nobody@example.org"), fastest("not an email"));
        assert!(unknown > known / 3 && unreadable > known / 3, "{known:?} {unknown:?} {unreadable:?}");

        // GW3
        let json_type = "Content-Type: application/json\r\n";
        let big = format!("{{\"email\":\"a@b\",\"password\":\"{}\"}}", "x".repeat(64 * 1024));
        for body in ["SECRETPW", "{\"email\":\"a@b\"}", "{\"email\":\"a@b\",\"password\":\"p\",\"SECRETPW\":1}", "[\"SECRETPW\"]", &big] {
            let answer = gateway.ask("POST", "/api/auth/login", json_type, body);
            assert!((400..500).contains(&answer.status) && answer.status != 401, "{}", answer.status);
            assert_eq!(answer.body, json!({ "error": "send JSON with email and password" }));
        }
        // GW4: an account that was removed meanwhile.
        let token = gateway.token("viewer@example.org");
        sqlx::query("DELETE FROM users WHERE role = 'viewer'").execute(&rig.pool).await.unwrap();
        assert_eq!(gateway.get("/api/auth/me", &token).status, 401);
        // A role this gateway does not know may do nothing, not even sign in.
        sqlx::query("UPDATE users SET role = 'user'").execute(&rig.pool).await.unwrap();
        assert_eq!(gateway.login("admin@example.org", PASSWORD).status, 401);
    })
    .await;
}

// GW5, GW6, GW11
#[tokio::test(flavor = "multi_thread")]
async fn gw5_gw6_gw11_nothing_without_the_right_token() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[]);
        let (admin, viewer) = (gateway.token("admin@example.org"), gateway.token("viewer@example.org"));
        let forged = |secret: &str, exp: u64| Tokens::new(secret).issue(&Claims { sub: "1".into(), role: Role::Admin, exp });
        let parts: Vec<&str> = viewer.split('.').collect();
        let bad = [
            String::new(),
            "x".into(),
            forged("another key another key another key", unix_now() + 1000),
            forged(SECRET, unix_now() - 1),
            format!("eyJhbGciOiJub25lIn0.{}.", parts[1]), // {"alg":"none"}
            format!("{}.{}.{}", parts[0], admin.split('.').nth(1).unwrap(), parts[2]),
        ];
        let paths = [
            "/api/auth/me",
            "/api/vehicles",
            "/api/vehicles/ABC1234",
            "/api/parking/status",
            "/api/history/sessions",
            "/api/history/vehicle/ABC1234",
            "/nothing",
            "/",
        ];
        for path in paths {
            assert_eq!(gateway.ask("GET", path, "", "").status, 401, "{path} without a token");
        }
        for token in &bad {
            let answer = gateway.get("/api/parking/status", token);
            assert_eq!((answer.status, answer.head.contains("www-authenticate: bearer")), (401, true), "{token}");
        }
        assert_eq!(gateway.ask("GET", "/api/parking/status", &format!("Authorization: Basic {admin}\r\n"), "").status, 401);

        // GW6
        let sign = format!("Authorization: Bearer {viewer}\r\n");
        for (method, path) in
            [("GET", "/api/vehicles"), ("POST", "/api/vehicles"), ("GET", "/api/vehicles/ABC1234"), ("DELETE", "/api/vehicles/ABC1234")]
        {
            assert_eq!(gateway.ask(method, path, &sign, "").status, 403, "{method} {path}");
        }

        // GW11
        for path in
            ["/nothing", "/", "/vehicles", "/api/parking/healthz", "/api/history", "/api//vehicles", "/api/vehicles/A/B", "/api/vehicles/"]
        {
            assert_eq!(gateway.get(path, &admin).status, 404, "{path}");
        }
        let sign = format!("Authorization: Bearer {admin}\r\n");
        for (method, path) in [("DELETE", "/api/vehicles"), ("POST", "/api/parking/status"), ("DELETE", "/api/history/sessions")] {
            assert_eq!(gateway.ask(method, path, &sign, "").status, 405, "{method} {path}");
        }
        for (method, path) in [("GET", "/api/auth/login"), ("POST", "/healthz")] {
            let answer = gateway.ask(method, path, "", "");
            assert_eq!((answer.status, answer.body), (405, json!({ "error": "method not allowed" })), "{method} {path}");
        }
        assert_eq!(rig.behind.take(), vec![], "something was passed on");
    })
    .await;
}

// GW7, GW8, GW9, GW10, GW12
#[tokio::test(flavor = "multi_thread")]
async fn gw7_to_gw12_what_is_passed_on() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[]);
        let (admin, viewer) = (gateway.token("admin@example.org"), gateway.token("viewer@example.org"));
        for (path, inside) in [
            ("/api/parking/status", "/summary"),
            ("/api/parking/slots", "/slots"),
            ("/api/parking/alerts", "/alerts"),
            ("/api/history/sessions?slot_id=A%201&limit=5", "/sessions?slot_id=A%201&limit=5"),
            ("/api/history/sessions/active", "/sessions/active"),
            ("/api/history/alerts?type=crash", "/alerts?type=crash"),
            ("/api/history/vehicle/abc-12%2034?limit=5", "/vehicles/ABC1234/sessions?limit=5"),
        ] {
            let answer = gateway.get(path, &viewer);
            assert_eq!((answer.status, &answer.body), (201, &json!({ "got": format!("GET {inside}") })), "{path}");
            assert!(!answer.head.contains("x-inside"), "{}", answer.head);
            assert_eq!(gateway.get(path, &admin).status, 201, "an admin may do what a viewer may");
        }
        rig.behind.take();

        let sign =
            format!("Authorization: Bearer {admin}\r\nContent-Type: application/json\r\nCookie: mine=1\r\nX-Forwarded-For: 1.2.3.4\r\n");
        let vehicle = r#"{"plate_number":"ABC-1234"}"#;
        for (method, path, inside, body, status) in [
            ("GET", "/api/vehicles?limit=2&offset=4", "/vehicles?limit=2&offset=4", "", 201),
            ("POST", "/api/vehicles", "/vehicles", vehicle, 201),
            ("GET", "/api/vehicles/abc-1234", "/vehicles/ABC1234", "", 201),
            ("GET", "/api/vehicles/missing1", "/vehicles/MISSING1", "", 404),
            ("GET", "/api/vehicles/broken1", "/vehicles/BROKEN1", "", 500),
            ("PUT", "/api/vehicles/ABC1234", "/vehicles/ABC1234", vehicle, 201),
            ("DELETE", "/api/vehicles/ABC1234", "/vehicles/ABC1234", "", 204),
        ] {
            assert_eq!(gateway.ask(method, path, &sign, body).status, status, "{method} {path}");
            let seen = rig.behind.take();
            assert_eq!((seen.len(), &seen[0].0, &seen[0].2), (1, &format!("{method} {inside}"), &body.to_string()));
            // GW12
            assert!(seen[0].1.contains("application/json"), "{}", seen[0].1);
            for private in ["authorization", "bearer", "cookie", "x-forwarded-for"] {
                assert!(!seen[0].1.contains(private), "{private}: {}", seen[0].1);
            }
        }

        // HEAD tells the length that GET has.
        let head = gateway.ask("HEAD", "/api/vehicles", &sign, "");
        let length = json!({ "got": "HEAD /vehicles" }).to_string().len();
        assert_eq!((head.status, head.head.contains(&format!("content-length: {length}"))), (201, true), "{}", head.head);
        rig.behind.take();

        // GW10
        for plate in
            ["..%2Fhealthz", "..", "%2E%2E", "A", "ABC%3Fx=1", "AB%00C", "%FF%FE", "AB%C3%87123", "ABC%252F1", "ABCDEFGHIJ1234567890X"]
        {
            assert_eq!(gateway.get(&format!("/api/vehicles/{plate}"), &admin).status, 400, "{plate}");
            assert_eq!(gateway.get(&format!("/api/history/vehicle/{plate}"), &viewer).status, 400, "{plate}");
        }
        // A body over the limit is not passed on either.
        assert_eq!(gateway.ask("POST", "/api/vehicles", &sign, &"x".repeat(64 * 1024 + 1)).status, 413);
        assert_eq!(rig.behind.take(), vec![]);
    })
    .await;
}

// GW13
#[tokio::test(flavor = "multi_thread")]
async fn gw13_a_service_that_is_down_or_silent() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[("HISTORY_ADDR", "127.0.0.1:1"), ("UPSTREAM_TIMEOUT_SEC", "1")]);
        let token = gateway.token("viewer@example.org");
        let down = gateway.get("/api/history/sessions", &token);
        assert_eq!((down.status, down.body), (502, json!({ "error": "a service is not reachable" })));
        let started = Instant::now();
        let silent = gateway.get("/api/parking/gaps", &token);
        assert_eq!((silent.status, silent.body), (504, json!({ "error": "a service did not answer in time" })));
        assert!(started.elapsed() < Duration::from_secs(5));
    })
    .await;
}

// GW13
#[tokio::test(flavor = "multi_thread")]
async fn gw13_an_answer_that_is_cut_off_or_too_big() {
    with_rig("", |rig| async move {
        let service = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = service.local_addr().unwrap().to_string();
        std::thread::spawn(move || {
            for (promised, sent) in [(100, 50), (9_000_000, 9_000_000)] {
                let (mut stream, _) = service.accept().unwrap();
                let _ = stream.read(&mut [0; 4096]);
                let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Length: {promised}\r\n\r\n{}", "x".repeat(sent));
            }
        });
        let gateway = rig.start(&[("HISTORY_ADDR", &address)]);
        let token = gateway.token("viewer@example.org");
        for case in ["cut off", "too big"] {
            let answer = gateway.get("/api/history/sessions", &token);
            assert_eq!((answer.status, answer.body), (502, json!({ "error": "a service gave an unusable answer" })), "{case}");
        }
    })
    .await;
}

// GW23
#[tokio::test(flavor = "multi_thread")]
async fn gw23_a_stop_waits_for_the_answers_in_progress() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[]);
        let token = gateway.token("viewer@example.org");
        let mut stream = gateway.connect();
        write!(stream, "GET /api/parking/slots?wait HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n\r\n").unwrap();
        wait_until("the service has the request", || !rig.behind.seen.lock().unwrap().is_empty());
        gateway.stop();
        assert_eq!(read_answer(&mut stream).unwrap().status, 201);
    })
    .await;
}

// GW14, GW15
#[tokio::test(flavor = "multi_thread")]
async fn gw14_gw15_limits() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[("LOGIN_PER_MIN", "3"), ("REQUESTS_PER_MIN", "4")]);
        // What is no login does not count as one: a web page could send these and keep everyone on this address signed out.
        for _ in 0..3 {
            assert_eq!(gateway.ask("POST", "/api/auth/login", "", "").status, 415);
        }
        let (admin, viewer) = (gateway.token("admin@example.org"), gateway.token("viewer@example.org"));
        let started = Instant::now();
        assert_eq!(gateway.login("viewer@example.org", "wrong").status, 401);
        let hashed = started.elapsed();
        let mut fastest = Duration::MAX;
        for _ in 0..5 {
            let started = Instant::now();
            assert_eq!(gateway.login("viewer@example.org", PASSWORD).status, 429);
            fastest = fastest.min(started.elapsed());
        }
        assert!(fastest < hashed / 3, "a refused login computed a hash: {fastest:?}, {hashed:?}");
        let refused = gateway.login("viewer@example.org", PASSWORD);
        assert!(refused.head.contains("retry-after: "), "{}", refused.head);

        for _ in 0..4 {
            assert_eq!(gateway.get("/api/parking/status", &viewer).status, 201);
        }
        let refused = gateway.get("/api/parking/status", &viewer);
        assert_eq!((refused.status, refused.head.contains("retry-after: ")), (429, true));
        assert_eq!(gateway.get("/api/parking/status", &admin).status, 201);
    })
    .await;
}

// GW16
#[tokio::test(flavor = "multi_thread")]
async fn gw16_slow_clients_are_let_go() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[]);
        let started = Instant::now();
        let mut headers = gateway.connect();
        write!(headers, "GET /healthz HTTP/1.1\r\nHost: x\r\n").unwrap();
        let mut body = gateway.connect();
        write!(body, "POST /api/auth/login HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n{{")
            .unwrap();
        assert_eq!(gateway.ask("GET", "/healthz", "", "").status, 200);
        let mut rest = Vec::new();
        let _ = headers.read_to_end(&mut rest); // the end of the connection, with or without an answer
        assert!((5..14).contains(&started.elapsed().as_secs()), "{:?}", started.elapsed());
        assert!(!String::from_utf8_lossy(&rest).contains(" 200 "));
        assert_eq!(read_answer(&mut body).unwrap().status, 408);
        assert!(started.elapsed() < Duration::from_secs(18), "{:?}", started.elapsed());
    })
    .await;
}

// GW16
#[tokio::test(flavor = "multi_thread")]
async fn gw16_one_address_cannot_take_every_connection() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[("CONNECTIONS_PER_ADDR", "5")]);
        let held: Vec<TcpStream> = (0..5).map(|_| gateway.connect()).collect();
        wait_until("a sixth is closed", || {
            let mut sixth = gateway.connect();
            let _ = write!(sixth, "GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n");
            read_answer(&mut sixth).is_none()
        });
        let socket = tokio::net::TcpSocket::new_v4().unwrap();
        socket.bind("127.0.0.2:0".parse().unwrap()).unwrap();
        let other = socket.connect(([127, 0, 0, 1], gateway.port).into()).await.unwrap().into_std().unwrap();
        other.set_nonblocking(false).unwrap();
        let mut other = other;
        write!(other, "GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n").unwrap();
        assert_eq!(read_answer(&mut other).unwrap().status, 200);
        drop(held);
        wait_until("their places are free again", || {
            let mut next = gateway.connect();
            let _ = write!(next, "GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n");
            read_answer(&mut next).is_some_and(|a| a.status == 200)
        });
    })
    .await;
}

// GW16: a login that is abandoned keeps its place until its hash is done.
#[tokio::test(flavor = "multi_thread")]
async fn gw16_leaving_early_does_not_buy_more_hashes_at_once() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[("LOGIN_PER_MIN", "100")]);
        let body = json!({ "email": "admin@example.org", "password": "wrong password 123" }).to_string();
        for _ in 0..12 {
            let mut stream = gateway.connect();
            let length = body.len();
            write!(
                stream,
                "POST /api/auth/login HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: {length}\r\n\r\n{body}"
            )
            .unwrap();
            std::thread::sleep(Duration::from_millis(30));
        }
        assert_eq!(gateway.login("admin@example.org", PASSWORD).status, 200);
        let status = std::fs::read_to_string(format!("/proc/{}/status", gateway.process.id())).unwrap();
        let peak = status.lines().find_map(|l| l.strip_prefix("VmHWM:")).unwrap().trim().trim_end_matches(" kB").parse::<u32>().unwrap();
        assert!(peak < 100_000, "{peak} kB: more than two hashes of 19 MB ran at once");
    })
    .await;
}

// GW17
#[test]
fn gw17_a_weak_secret_stops_it_at_start() {
    for secret in ["", "short", "change-me-in-production-change-me-in-production"] {
        let output = program(&[("JWT_SECRET", secret.to_string()), ("PORT", "1".into())]).output().unwrap();
        assert!(!output.status.success());
        let log = String::from_utf8(output.stdout).unwrap();
        assert!(log.contains("JWT_SECRET must be set"), "{log}");
        assert!(secret.is_empty() || !log.contains(secret), "{log}");
    }
}

// GW18
#[tokio::test(flavor = "multi_thread")]
async fn gw18_accounts_are_made_on_the_command_line() {
    with_rig("", |rig| async move {
        assert!(rig.create("Ann@Example.org", "viewer", PASSWORD).status.success());
        assert!(rig.create("ann@example.org", "admin", "another good password").status.success());
        let rows: Vec<(String, String, String)> =
            sqlx::query_as("SELECT email, role, password_hash FROM users").fetch_all(&rig.pool).await.unwrap();
        assert_eq!((rows.len(), rows[0].0.as_str(), rows[0].1.as_str()), (1, "ann@example.org", "admin"));
        assert!(rows[0].2.starts_with("$argon2id$"));
        let long = "x".repeat(129);
        for (email, role, password) in [
            ("bob@example.org", "viewer", "elevenchars"),
            ("bob@example.org", "viewer", long.as_str()),
            ("bob@example.org", "owner", PASSWORD),
            ("bob", "viewer", PASSWORD),
        ] {
            let output = rig.create(email, role, password);
            assert!(!output.status.success() && !output.stderr.is_empty(), "{email} {role}");
        }
        assert_eq!(sqlx::query_scalar::<_, i64>("SELECT count(*) FROM users").fetch_one(&rig.pool).await.unwrap(), 1);
        let gateway = Gateway::start(&rig.settings);
        assert_eq!(gateway.login("ann@example.org", PASSWORD).status, 401, "the old password still works");
        assert_eq!(gateway.login("ann@example.org", "another good password").body["role"], "admin");
    })
    .await;
}

// GW19
#[tokio::test(flavor = "multi_thread")]
async fn gw19_the_log_holds_nothing_private() {
    with_rig("", |rig| async move {
        let gateway = rig.start(&[("HISTORY_ADDR", "127.0.0.1:1")]);
        let token = gateway.token("admin@example.org");
        gateway.login("private@example.org", "private password");
        gateway.ask("POST", "/api/auth/login", "Content-Type: application/json\r\n", "private");
        gateway.get("/api/vehicles/PRIVATE1?x=private", &token);
        gateway.get("/api/history/vehicle/PRIVATE1", &token);
        gateway.get("/private", &token);
        sqlx::query("ALTER TABLE users RENAME TO away").execute(&rig.pool).await.unwrap();
        assert_eq!(gateway.login("private@example.org", "private password").status, 503);
        let log = gateway.stop();
        assert!(!log.to_lowercase().contains("private"), "{log}");
        assert!(!log.contains("example.org") && !log.contains("horse") && !log.contains(&token), "{log}");
        assert!(!log.contains(SECRET), "{log}");
        let line = log.lines().find(|line| line.contains("/api/vehicles/{plate}")).unwrap_or_else(|| panic!("{log}"));
        for part in ["\"method\":\"GET\"", "\"status\":201", "\"account\":\"1\""] {
            assert!(line.contains(part), "{line}");
        }
    })
    .await;
}

// GW20
#[test]
fn gw20_without_its_database() {
    let nowhere = [("POSTGRES_HOST", "127.0.0.1"), ("POSTGRES_PORT", "1"), ("JWT_SECRET", SECRET)];
    let gateway = Gateway::start(&nowhere.map(|(name, value)| (name, value.to_string())));
    assert_eq!(gateway.ask("GET", "/healthz", "", "").status, 200);
    assert_eq!(gateway.ask("GET", "/readyz", "", "").status, 503);
    assert_eq!(gateway.login("a@example.org", PASSWORD).status, 503);
    let check = |port: u16| program(&[("PORT", port.to_string())]).arg("healthcheck").status().unwrap().success();
    assert!(check(gateway.port));
    assert!(!check(1));
    gateway.stop();
}

// GW21
#[tokio::test(flavor = "multi_thread")]
async fn gw21_it_shares_the_database_with_the_history_service() {
    // What the history service's first migration leaves behind, as sqlx makes it.
    let history = "CREATE TABLE _sqlx_migrations (version BIGINT PRIMARY KEY, description TEXT NOT NULL,
        installed_on TIMESTAMPTZ NOT NULL DEFAULT now(), success BOOLEAN NOT NULL, checksum BYTEA NOT NULL, execution_time BIGINT NOT NULL);
        INSERT INTO _sqlx_migrations VALUES (1, 'history', now(), TRUE, 'x', 1);";
    for sql in [history, include_str!("../../../infra/docker/postgres/init.sql")] {
        with_rig(sql, |rig| async move {
            for _ in 0..2 {
                let gateway = rig.start(&[]);
                wait_until("it is ready", || gateway.ask("GET", "/readyz", "", "").status == 200);
                assert_eq!(gateway.login("admin@example.org", PASSWORD).status, 200);
                gateway.stop();
            }
            let applied: Option<String> =
                sqlx::query_scalar("SELECT to_regclass('_sqlx_migrations')::text").fetch_one(&rig.pool).await.unwrap();
            if applied.is_some() {
                let rows: i64 = sqlx::query_scalar("SELECT count(*) FROM _sqlx_migrations").fetch_one(&rig.pool).await.unwrap();
                assert_eq!(rows, 1, "the history service's list was changed");
            }
        })
        .await;
    }
}

// GW22
#[test]
fn gw22_the_port_is_local() {
    let compose = include_str!("../../../docker-compose.yml");
    let gateway = compose.split("\n  api-gateway:\n").nth(1).unwrap().split("\n  frontend:\n").next().unwrap();
    let ports: Vec<&str> = gateway.split("ports:\n").nth(1).unwrap().lines().take_while(|l| l.starts_with("      - ")).collect();
    assert_eq!(ports.len(), 1, "{ports:?}");
    assert!(ports[0].starts_with("      - \"127.0.0.1:"), "{ports:?}");
}

// GW24
#[test]
fn gw24_compose_passes_the_limits_on() {
    let compose = include_str!("../../../docker-compose.yml");
    let gateway = compose.split("\n  api-gateway:\n").nth(1).unwrap().split("\n  frontend:\n").next().unwrap();
    for (name, default) in [
        ("TOKEN_TTL_SEC", 3600),
        ("LOGIN_PER_MIN", 10),
        ("REQUESTS_PER_MIN", 300),
        ("CONNECTIONS_PER_ADDR", 64),
        ("UPSTREAM_TIMEOUT_SEC", 10),
    ] {
        assert!(gateway.contains(&format!("      {name}: ${{{name}:-{default}}}\n")), "{name}");
    }
}
