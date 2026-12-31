//! The read-only API. Requests are never logged: a path can hold a plate.

use std::{collections::HashMap, sync::Arc};

use axum::{
    Json, Router,
    extract::{
        Path, Query, Request, State,
        rejection::{PathRejection, QueryRejection},
    },
    http::{StatusCode, header::HOST},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::get,
};
use serde_json::json;
use time::{Duration, OffsetDateTime, UtcOffset, format_description::well_known::Rfc3339};
use tokio::sync::watch;

use crate::store::{Page, Store, StoreError};

const MAX_RANGE: Duration = Duration::days(31);
const MAX_PLATE_INPUT: usize = 100;

pub struct App {
    pub store: Store,
    /// True once the tables are in place.
    pub migrated: watch::Receiver<bool>,
    pub connected: watch::Receiver<bool>,
    pub allowed_hosts: Vec<String>,
}

type Shared = State<Arc<App>>;
type Params = Result<Query<Vec<(String, String)>>, QueryRejection>;

pub fn router(app: App) -> Router {
    let app = Arc::new(app);
    Router::new()
        .route("/readyz", get(readyz))
        .route("/sessions", get(sessions))
        .route("/sessions/active", get(active))
        .route("/vehicles/{plate}/sessions", get(vehicle_sessions))
        .route("/alerts", get(alerts))
        .fallback(async || problem(StatusCode::NOT_FOUND, "not found"))
        .layer(middleware::from_fn_with_state(app.clone(), known_host))
        // After the Host check: the container's own health check must always get through.
        .route("/healthz", get(async || Json(json!({ "status": "ok" }))))
        .with_state(app)
}

fn problem(status: StatusCode, reason: &str) -> Response {
    (status, Json(json!({ "error": reason }))).into_response()
}

enum ApiError {
    BadRequest(&'static str),
    Store(StoreError),
}

impl From<StoreError> for ApiError {
    fn from(error: StoreError) -> Self {
        Self::Store(error)
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        match self {
            Self::BadRequest(reason) => problem(StatusCode::BAD_REQUEST, reason),
            Self::Store(error) => {
                tracing::error!(%error, "a request failed");
                problem(StatusCode::INTERNAL_SERVER_ERROR, "internal error")
            }
        }
    }
}

// Stops a web page from reaching this service through a DNS name it controls.
async fn known_host(State(app): Shared, request: Request, next: Next) -> Response {
    let host = request.headers().get(HOST).and_then(|h| h.to_str().ok()).map(host_name);
    if host.is_some_and(|h| app.allowed_hosts.contains(&h)) {
        next.run(request).await
    } else {
        problem(StatusCode::MISDIRECTED_REQUEST, "unknown host")
    }
}

fn host_name(header: &str) -> String {
    let name = match header.rsplit_once(':') {
        Some((name, port)) if port.bytes().all(|b| b.is_ascii_digit()) => name,
        _ => header,
    };
    name.to_lowercase()
}

async fn readyz(State(app): Shared) -> Response {
    let reason = if !*app.migrated.borrow() {
        "the database is not prepared"
    } else if !*app.connected.borrow() {
        "the broker is not connected"
    } else if app.store.ping().await.is_err() {
        "the database is not reachable or not writable"
    } else {
        return Json(json!({ "status": "ready" })).into_response();
    };
    (StatusCode::SERVICE_UNAVAILABLE, Json(json!({ "status": "not ready", "reason": reason }))).into_response()
}

async fn sessions(State(app): Shared, params: Params) -> Result<Response, ApiError> {
    let params = checked(params, &["slot_id", "from", "to", "limit", "before_id"])?;
    let slot_id = params.get("slot_id").map(String::as_str);
    if slot_id.is_some_and(|s| s.is_empty() || s.chars().count() > 50 || s.contains('\0')) {
        return Err(ApiError::BadRequest("slot_id must have 1 to 50 characters"));
    }
    let page = page(&params)?;
    let rows = app.store.sessions(slot_id, None, &page).await?;
    let next = next_id(&page, rows.len(), rows.last().map(|s| s.id));
    Ok(Json(json!({ "sessions": rows, "next_before_id": next })).into_response())
}

async fn active(State(app): Shared, params: Params) -> Result<Response, ApiError> {
    checked(params, &[])?;
    Ok(Json(json!({ "sessions": app.store.active().await? })).into_response())
}

async fn vehicle_sessions(State(app): Shared, plate: Result<Path<String>, PathRejection>, params: Params) -> Result<Response, ApiError> {
    let params = checked(params, &["from", "to", "limit", "before_id"])?;
    let plate = plate
        .ok()
        .and_then(|Path(plate)| clean_plate(&plate))
        .ok_or(ApiError::BadRequest("not a plate: 2 to 20 letters A-Z and digits"))?;
    let page = page(&params)?;
    let rows = app.store.sessions(None, Some(&plate), &page).await?;
    let next = next_id(&page, rows.len(), rows.last().map(|s| s.id));
    Ok(Json(json!({ "sessions": rows, "next_before_id": next })).into_response())
}

async fn alerts(State(app): Shared, params: Params) -> Result<Response, ApiError> {
    let params = checked(params, &["type", "from", "to", "limit", "before_id"])?;
    let kind = params.get("type").map(String::as_str);
    if kind.is_some_and(|k| !["crash", "unregistered_parking"].contains(&k)) {
        return Err(ApiError::BadRequest("type must be crash or unregistered_parking"));
    }
    let page = page(&params)?;
    let rows = app.store.alerts(kind, &page).await?;
    let next = next_id(&page, rows.len(), rows.last().map(|a| a.id));
    Ok(Json(json!({ "alerts": rows, "next_before_id": next })).into_response())
}

// A misspelt filter that was quietly ignored would answer with everything.
fn checked(params: Params, known: &[&str]) -> Result<HashMap<String, String>, ApiError> {
    let Query(pairs) = params.map_err(|_| ApiError::BadRequest("unreadable query"))?;
    let mut params = HashMap::new();
    for (key, value) in pairs {
        if !known.contains(&key.as_str()) {
            return Err(ApiError::BadRequest("unknown query parameter"));
        }
        if params.insert(key, value).is_some() {
            return Err(ApiError::BadRequest("a query parameter is given twice"));
        }
    }
    Ok(params)
}

fn page(params: &HashMap<String, String>) -> Result<Page, ApiError> {
    let time = |name: &str| {
        // In UTC, a time at the very end of year 9999 or start of year 0 can fall outside what can be stored.
        let parse = |text: &String| OffsetDateTime::parse(text, &Rfc3339).ok()?.checked_to_offset(UtcOffset::UTC).filter(|t| t.year() >= 0);
        let wrong = || ApiError::BadRequest("from and to must look like 2027-01-31T08:00:00Z");
        params.get(name).map(|text| parse(text).ok_or_else(wrong)).transpose()
    };
    let (from, to) = (time("from")?, time("to")?);
    // With one end given, the other is 31 days away; with none, only `limit` bounds the answer.
    let beyond = || ApiError::BadRequest("from or to is out of range");
    let (from, to) = match (from, to) {
        (Some(from), None) => (Some(from), Some(from.checked_add(MAX_RANGE).ok_or_else(beyond)?)),
        (None, Some(to)) => (Some(to.checked_sub(MAX_RANGE).ok_or_else(beyond)?), Some(to)),
        both => both,
    };
    if let (Some(from), Some(to)) = (from, to)
        && !(from < to && to - from <= MAX_RANGE)
    {
        return Err(ApiError::BadRequest("from must be before to, at most 31 days apart"));
    }
    let limit = match params.get("limit") {
        None => 50,
        Some(text) => {
            text.parse().ok().filter(|n| (1..=100).contains(n)).ok_or(ApiError::BadRequest("limit must be a whole number from 1 to 100"))?
        }
    };
    let before_id = params
        .get("before_id")
        .map(|text| text.parse().ok().filter(|id| *id > 0).ok_or(ApiError::BadRequest("before_id must be a positive whole number")))
        .transpose()?;
    Ok(Page { from, to, before_id, limit })
}

fn next_id(page: &Page, rows: usize, last: Option<i32>) -> Option<i32> {
    last.filter(|_| rows as i64 == page.limit)
}

/// The same rule as `normalizePlate` in the verification service: "ABC-1234", "abc 1234" and "ABC1234" are one plate.
fn clean_plate(text: &str) -> Option<String> {
    let allowed = |c: char| c.is_ascii_alphanumeric() || " ._-".contains(c);
    if text.len() > MAX_PLATE_INPUT || !text.chars().all(allowed) {
        return None;
    }
    let plate: String = text.chars().filter(char::is_ascii_alphanumeric).map(|c| c.to_ascii_uppercase()).collect();
    (2..=20).contains(&plate.len()).then_some(plate)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(pairs: &[(&str, &str)]) -> Result<Page, &'static str> {
        let params = pairs.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
        page(&params).map_err(|e| match e {
            ApiError::BadRequest(reason) => reason,
            ApiError::Store(_) => "store",
        })
    }

    #[test]
    fn cleans_plates_like_the_verification_service() {
        for text in ["ABC-1234", "abc 1234", "ABC1234", "a.b_c 1234"] {
            assert_eq!(clean_plate(text).as_deref(), Some("ABC1234"));
        }
        for text in ["", "A", "ABÇ1234", "ABC/1234", &"A".repeat(21), &format!("AB{}", " ".repeat(99))] {
            assert_eq!(clean_plate(text), None, "{text}");
        }
    }

    #[test]
    fn a_page_has_a_default_and_a_largest_size() {
        assert_eq!(read(&[]), Ok(Page { from: None, to: None, before_id: None, limit: 50 }));
        assert_eq!(read(&[("limit", "100"), ("before_id", "7")]).map(|p| (p.limit, p.before_id)), Ok((100, Some(7))));
        for (name, value) in [("limit", "0"), ("limit", "101"), ("limit", "ten"), ("before_id", "0"), ("before_id", "9999999999")] {
            assert!(read(&[(name, value)]).is_err(), "{name}={value}");
        }
    }

    #[test]
    fn a_time_range_is_at_most_31_days() {
        let (start, day_31) = ("2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z");
        assert!(read(&[("from", start), ("to", day_31)]).is_ok());
        assert!(read(&[("from", start), ("to", "2027-02-01T00:00:01Z")]).is_err());
        assert!(read(&[("from", day_31), ("to", start)]).is_err());
        assert!(read(&[("from", start), ("to", start)]).is_err());
        assert!(read(&[("from", "2027-01-01")]).is_err());
        let both = read(&[("from", start), ("to", day_31)]);
        assert_eq!(read(&[("from", start)]), both);
        assert_eq!(read(&[("to", day_31)]), both);
        assert!(read(&[("from", "9999-12-31T00:00:00Z")]).is_err());
    }

    #[test]
    fn a_host_is_compared_without_its_port() {
        for (header, name) in
            [("localhost:3003", "localhost"), ("LocalHost", "localhost"), ("[::1]:3003", "[::1]"), ("evil.example:80", "evil.example")]
        {
            assert_eq!(host_name(header), name);
        }
        assert_eq!(host_name("[::1]"), "[::1]");
    }
}
