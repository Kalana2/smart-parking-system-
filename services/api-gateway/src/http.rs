//! The routes. A path of a service can be reached only if it is written here.

use std::{
    net::IpAddr,
    sync::Arc,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use axum::{
    Extension, Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, MatchedPath, Path, RawQuery, Request, State, rejection::JsonRejection, rejection::PathRejection},
    http::{HeaderMap, HeaderValue, Method, StatusCode, header, uri::Authority},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use serde::Deserialize;
use serde_json::json;
use tokio::sync::Semaphore;

use crate::{
    auth::{Claims, MAX_PASSWORD, Role, Tokens, password_matches},
    config::Config,
    limits::Limiter,
    proxy::{Call, Failure, Proxy},
    users::{Unavailable, Users, clean_email},
};

const MAX_BODY: usize = 64 * 1024;
/// Everything between the last header and the answer, so also a body that trickles in.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(15);
const HASHES_AT_ONCE: usize = 2; // each takes 19 MB and a processor core

/// Who is connected. The server puts it on every request.
#[derive(Clone, Copy)]
pub struct Peer(pub IpAddr);

/// On an answer, for the log.
#[derive(Clone)]
struct Account(String);

pub struct App {
    users: Users,
    tokens: Tokens,
    token_ttl: Duration,
    logins: Limiter<IpAddr>,
    requests: Limiter<String>,
    hashing: Arc<Semaphore>,
    proxy: Proxy,
    verification: Authority,
    aggregator: Authority,
    history: Authority,
}

impl App {
    pub fn new(config: Config, users: Users) -> Self {
        Self {
            users,
            tokens: Tokens::new(&config.jwt_secret),
            token_ttl: config.token_ttl,
            logins: Limiter::new(config.login_per_min),
            requests: Limiter::new(config.requests_per_min),
            hashing: Arc::new(Semaphore::new(HASHES_AT_ONCE)),
            proxy: Proxy::new(config.upstream_timeout),
            verification: config.verification,
            aggregator: config.aggregator,
            history: config.history,
        }
    }
}

type Shared = State<Arc<App>>;
type Plate = Result<Path<String>, PathRejection>;

pub fn router(app: App) -> Router {
    let app = Arc::new(app);
    let parking = |path: &'static str| get(async move |State(app): Shared, call: Incoming| app.pass(&app.aggregator, path, call).await);
    let history = |path: &'static str| get(async move |State(app): Shared, call: Incoming| app.pass(&app.history, path, call).await);
    Router::new()
        .route("/api/vehicles", get(vehicles).post(vehicles))
        .route("/api/vehicles/{plate}", get(vehicle).put(vehicle).delete(vehicle))
        .route_layer(middleware::from_fn(admins_only)) // the registry holds owners
        .route("/api/auth/me", get(me))
        .route("/api/parking/status", parking("/summary"))
        .route("/api/parking/slots", parking("/slots"))
        .route("/api/parking/gaps", parking("/gaps"))
        .route("/api/parking/alerts", parking("/alerts"))
        .route("/api/history/sessions", history("/sessions"))
        .route("/api/history/sessions/active", history("/sessions/active"))
        .route("/api/history/alerts", history("/alerts"))
        .route("/api/history/vehicle/{plate}", get(vehicle_history))
        .fallback(async || problem(StatusCode::NOT_FOUND, "not found"))
        .method_not_allowed_fallback(wrong_method)
        .layer(middleware::from_fn_with_state(app.clone(), signed_in))
        // Below here no token is needed.
        .route("/api/auth/login", post(login))
        .route("/readyz", get(readyz))
        .route("/healthz", get(async || Json(json!({ "status": "ok" }))))
        .method_not_allowed_fallback(wrong_method) // again: it covers only the routes above it
        .layer(DefaultBodyLimit::max(MAX_BODY))
        .layer(middleware::from_fn(watched))
        .with_state(app)
}

fn problem(status: StatusCode, reason: &str) -> Response {
    (status, Json(json!({ "error": reason }))).into_response()
}

async fn wrong_method() -> Response {
    problem(StatusCode::METHOD_NOT_ALLOWED, "method not allowed")
}

fn too_many(wait: Duration) -> Response {
    let seconds = wait.as_secs() + 1; // rounded up, or whoever waits exactly this long is refused again
    let mut answer = problem(StatusCode::TOO_MANY_REQUESTS, "too many requests, try again later");
    answer.headers_mut().insert(header::RETRY_AFTER, HeaderValue::from(seconds));
    answer
}

impl IntoResponse for Unavailable {
    fn into_response(self) -> Response {
        tracing::error!(error = %self, "a request failed");
        problem(StatusCode::SERVICE_UNAVAILABLE, "accounts are not available, try again later")
    }
}

impl IntoResponse for Failure {
    fn into_response(self) -> Response {
        let status = if self == Self::TooSlow { StatusCode::GATEWAY_TIMEOUT } else { StatusCode::BAD_GATEWAY };
        problem(status, &self.to_string())
    }
}

/// The time limit and the log line of every request. The line names the route, never the path: that can hold a plate.
async fn watched(request: Request, next: Next) -> Response {
    let started = Instant::now();
    let method = request.method().clone();
    let route = request.extensions().get::<MatchedPath>().map_or("none", MatchedPath::as_str).to_string();
    let mut answer = tokio::time::timeout(REQUEST_TIMEOUT, next.run(request))
        .await
        .unwrap_or_else(|_| problem(StatusCode::REQUEST_TIMEOUT, "the request took too long"));
    let headers = answer.headers_mut();
    headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    headers.insert(header::X_CONTENT_TYPE_OPTIONS, HeaderValue::from_static("nosniff"));
    let status = answer.status().as_u16();
    let account = answer.extensions().get::<Account>().map(|a| a.0.as_str());
    if !["/healthz", "/readyz"].contains(&route.as_str()) {
        tracing::info!(%method, route, status, account, ms = started.elapsed().as_millis() as u64, "request");
    }
    answer
}

fn unix_now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(u64::MAX, |d| d.as_secs()) // an impossible clock accepts no token
}

async fn signed_in(State(app): Shared, mut request: Request, next: Next) -> Response {
    let token = request.headers().get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()).and_then(|v| v.strip_prefix("Bearer "));
    let Some(claims) = token.and_then(|token| app.tokens.check(token, unix_now())) else {
        let mut answer = problem(StatusCode::UNAUTHORIZED, "sign in first");
        answer.headers_mut().insert(header::WWW_AUTHENTICATE, HeaderValue::from_static("Bearer"));
        return answer;
    };
    let account = Account(claims.sub.clone());
    let mut answer = match app.requests.take(claims.sub.clone(), Instant::now()) {
        Err(wait) => too_many(wait),
        Ok(()) => {
            request.extensions_mut().insert(claims);
            next.run(request).await
        }
    };
    answer.extensions_mut().insert(account);
    answer
}

async fn admins_only(Extension(claims): Extension<Claims>, request: Request, next: Next) -> Response {
    if claims.role == Role::Admin { next.run(request).await } else { problem(StatusCode::FORBIDDEN, "only for admins") }
}

async fn readyz(State(app): Shared) -> Response {
    match app.users.ping().await {
        Ok(()) => Json(json!({ "status": "ready" })).into_response(),
        Err(_) => problem(StatusCode::SERVICE_UNAVAILABLE, "the database is not ready"),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Login {
    email: String,
    password: String,
}

async fn login(State(app): Shared, Extension(peer): Extension<Peer>, body: Result<Json<Login>, JsonRejection>) -> Response {
    // The rejection's own text can quote the body, so only its status is passed on.
    let Json(login) = match body {
        Ok(body) => body,
        Err(rejection) => return problem(rejection.status(), "send JSON with email and password"),
    };
    // Counted only now: any web page can make a browser send junk here, and that must not lock its address out.
    if let Err(wait) = app.logins.take(peer.0, Instant::now()) {
        return too_many(wait);
    }
    let wrong = || problem(StatusCode::UNAUTHORIZED, "wrong email or password");
    if login.password.len() > MAX_PASSWORD * 4 {
        return wrong();
    }
    let user = match clean_email(&login.email) {
        Some(email) => match app.users.by_email(&email).await {
            Ok(user) => user,
            Err(error) => return error.into_response(),
        },
        None => None,
    };
    let hash = user.as_ref().map(|u| u.password_hash.clone());
    let Ok(turn) = app.hashing.clone().acquire_owned().await else { return wrong() };
    let right = tokio::task::spawn_blocking(move || {
        let _turn = turn; // kept here, because the hash goes on when the client leaves
        password_matches(&login.password, hash.as_deref())
    });
    let right = right.await.unwrap_or(false);
    let Some((user, role)) = user.filter(|_| right).and_then(|u| u.role().map(|role| (u, role))) else {
        return wrong();
    };
    let claims = Claims { sub: user.id.to_string(), role, exp: unix_now().saturating_add(app.token_ttl.as_secs()) };
    let token = app.tokens.issue(&claims);
    let mut answer =
        Json(json!({ "token": token, "token_type": "Bearer", "expires_in": app.token_ttl.as_secs(), "role": role })).into_response();
    answer.extensions_mut().insert(Account(claims.sub));
    answer
}

async fn me(State(app): Shared, Extension(claims): Extension<Claims>) -> Response {
    let user = match claims.sub.parse() {
        Ok(id) => app.users.by_id(id).await,
        Err(_) => Ok(None),
    };
    match user {
        Ok(Some(user)) => Json(json!({ "id": user.id, "email": user.email, "role": claims.role })).into_response(),
        Ok(None) => problem(StatusCode::UNAUTHORIZED, "this account no longer exists"),
        Err(error) => error.into_response(),
    }
}

/// The parts of a request that are passed on.
#[derive(axum::extract::FromRequest)]
#[from_request(state(Arc<App>))]
struct Incoming {
    method: Method,
    query: RawQuery,
    headers: HeaderMap,
    body: Bytes,
}

impl App {
    async fn pass(&self, service: &Authority, path: &str, call: Incoming) -> Response {
        let content_type = call.headers.get(header::CONTENT_TYPE).cloned();
        let call = Call { service, method: call.method, path, query: call.query.0.as_deref(), content_type, body: call.body };
        self.proxy.send(call).await.unwrap_or_else(|failure| {
            tracing::error!(error = %failure, service = service.host(), "could not pass a request on");
            failure.into_response()
        })
    }

    /// Only the letters and digits of a plate go into a path, so nothing else of the service can be addressed.
    async fn pass_plate(&self, service: &Authority, plate: Plate, end: &str, call: Incoming) -> Response {
        match plate.ok().and_then(|Path(text)| clean_plate(&text)) {
            Some(plate) => self.pass(service, &format!("/vehicles/{plate}{end}"), call).await,
            None => problem(StatusCode::BAD_REQUEST, "not a plate: 2 to 20 letters A-Z and digits"),
        }
    }
}

async fn vehicles(State(app): Shared, call: Incoming) -> Response {
    app.pass(&app.verification, "/vehicles", call).await
}

async fn vehicle(State(app): Shared, plate: Plate, call: Incoming) -> Response {
    app.pass_plate(&app.verification, plate, "", call).await
}

async fn vehicle_history(State(app): Shared, plate: Plate, call: Incoming) -> Response {
    app.pass_plate(&app.history, plate, "/sessions", call).await
}

/// The same rule as the verification and history services: "ABC-1234", "abc 1234" and "ABC1234" are one plate.
fn clean_plate(text: &str) -> Option<String> {
    let allowed = |c: char| c.is_ascii_alphanumeric() || " ._-".contains(c);
    if text.len() > 100 || !text.chars().all(allowed) {
        return None;
    }
    let plate: String = text.chars().filter(char::is_ascii_alphanumeric).map(|c| c.to_ascii_uppercase()).collect();
    (2..=20).contains(&plate.len()).then_some(plate)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn who_waits_as_long_as_told_is_let_in() {
        for (wait, told) in [(1, "1"), (999, "1"), (59_900, "60")] {
            assert_eq!(too_many(Duration::from_millis(wait)).headers()[header::RETRY_AFTER], told);
        }
    }

    #[test]
    fn a_plate_can_hold_nothing_that_means_something_in_a_path() {
        assert_eq!(clean_plate("abc-12 34").as_deref(), Some("ABC1234"));
        for bad in ["", "A", "..", "../healthz", "AB?x=1", "AB/12", "AB%2F12", "ABÇ1", "AB\0", &"A".repeat(21), &" A".repeat(51)] {
            assert_eq!(clean_plate(bad), None, "{bad}");
        }
    }
}
