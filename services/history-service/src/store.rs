//! Postgres. One event is one transaction, so a crash half-way leaves nothing behind and the event simply comes again.

use std::{
    collections::HashMap,
    ops::{Deref, DerefMut},
};

use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{
    Connection, FromRow, PgConnection, PgPool, Postgres, Row,
    pool::PoolConnection,
    postgres::{PgArguments, PgConnectOptions, PgPoolOptions, PgRow},
    query::QueryAs,
};
use time::{Duration, OffsetDateTime};
use uuid::Uuid;

use crate::{
    events::Event,
    history::{Holder, LastSession, OnOccupied, OpenSession, free_ends, handover_takes_plate, on_occupied, plate_applies, snapshot_ends},
};

const CALL_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(15);
const MAX_ACTIVE: i64 = 1000;
const UNREGISTERED: &str = "unregistered_parking";
// Any fixed value: it makes the alert of one session always get the same event_id.
const ALERT_NAMESPACE: Uuid = Uuid::from_u128(0x7c1d_9a52_4b0e_4f6b_9d0a_52b1_6e2f_8c34);

/// Safe to log: carries an error code or kind, never the database's message, which can quote a plate.
#[derive(Debug, thiserror::Error)]
pub enum StoreError {
    /// The data itself is the problem, so trying again cannot help.
    #[error("the database refused the data ({0})")]
    Data(String),
    #[error("the database is unavailable ({0})")]
    Unavailable(String),
}

impl From<sqlx::Error> for StoreError {
    fn from(error: sqlx::Error) -> Self {
        if let sqlx::Error::Database(db) = &error {
            let code = db.code().unwrap_or_default().into_owned();
            return if refuses_the_data(&code) { Self::Data(code) } else { Self::Unavailable(code) };
        }
        let kind = match error {
            sqlx::Error::Io(e) => e.kind().to_string(),
            sqlx::Error::PoolTimedOut => "no connection in time".into(),
            sqlx::Error::ColumnDecode { .. } | sqlx::Error::Decode(_) => "unreadable row".into(),
            _ => "connection error".into(),
        };
        Self::Unavailable(kind)
    }
}

/// 22 is bad data and 23 a broken constraint. A duplicate (23505) means another writer got in between: that is worth a retry.
fn refuses_the_data(code: &str) -> bool {
    (code.starts_with("22") || code.starts_with("23")) && code != "23505"
}

#[derive(Debug, Serialize, FromRow)]
pub struct Session {
    pub id: i32,
    pub slot_id: String,
    pub camera_id: String,
    pub track_id: i32,
    pub plate_number: Option<String>,
    /// None when no plate was read, which is not the same as "not registered".
    #[sqlx(rename = "is_registered")]
    pub registered: Option<bool>,
    #[serde(with = "time::serde::rfc3339")]
    pub entry_time: OffsetDateTime,
    #[serde(with = "time::serde::rfc3339::option")]
    pub exit_time: Option<OffsetDateTime>,
}

#[derive(Debug, Serialize, FromRow)]
pub struct Alert {
    pub id: i32,
    #[serde(rename = "type")]
    #[sqlx(rename = "alert_type")]
    pub kind: String,
    pub severity: Option<String>,
    pub camera_id: Option<String>,
    pub details: Option<Value>,
    #[serde(with = "time::serde::rfc3339")]
    pub created_at: OffsetDateTime,
}

/// `from` is included, `to` is not. `before_id` continues a list after its last row.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Page {
    pub from: Option<OffsetDateTime>,
    pub to: Option<OffsetDateTime>,
    pub before_id: Option<i32>,
    pub limit: i64,
}

#[derive(Clone)]
pub struct Store {
    pool: PgPool,
    plate_window: Duration,
}

impl Store {
    /// Does not connect yet, so the service can start before its database does.
    pub fn new(options: PgConnectOptions, plate_window: Duration) -> Self {
        // An abandoned query would otherwise go on waiting inside Postgres, on a connection that all services share.
        let options = options.options([("client_connection_check_interval", "5s")]);
        let pool = PgPoolOptions::new().max_connections(5).acquire_timeout(std::time::Duration::from_secs(5)).connect_lazy_with(options);
        Self { pool, plate_window }
    }

    pub async fn migrate(&self) -> Result<(), String> {
        use sqlx::migrate::MigrateError::{Execute, ExecuteMigration};
        let safe = |e: sqlx::Error| StoreError::from(e).to_string();
        let mut connection = self.pool.acquire().await.map_err(safe)?;
        // sqlx takes a lock of its own and keeps it when a migration fails. Closing the connection gives it back.
        connection.close_on_drop();
        // Someone's open transaction must not hold this up in silence: give up, so the caller logs it and tries again.
        sqlx::query("SET lock_timeout = '10s'").execute(&mut *connection).await.map_err(safe)?;
        sqlx::migrate!().run(&mut *connection).await.map_err(|e| match e {
            Execute(e) | ExecuteMigration(e, _) => safe(e),
            other => other.to_string(),
        })
    }

    /// Can events be recorded? A standby, or a database set to read-only, answers but cannot.
    pub async fn ping(&self) -> Result<(), StoreError> {
        let check = "SELECT current_setting('transaction_read_only')::boolean, EXISTS (SELECT FROM parking_sessions)";
        let rows: Vec<(bool, bool)> = self.read(sqlx::query_as(check)).await?;
        if rows.iter().any(|(read_only, _)| *read_only) { Err(StoreError::Unavailable("read-only".into())) } else { Ok(()) }
    }

    async fn lease(&self) -> sqlx::Result<Lease> {
        Ok(Lease(Some(self.pool.acquire().await?)))
    }

    async fn read<T>(&self, query: QueryAs<'_, Postgres, T, PgArguments>) -> Result<Vec<T>, StoreError>
    where
        T: for<'r> FromRow<'r, PgRow> + Send + Unpin,
    {
        in_time(async {
            let mut lease = self.lease().await?;
            let rows = query.fetch_all(&mut *lease).await?;
            lease.give_back();
            Ok(rows)
        })
        .await
    }

    pub async fn record(&self, event: &Event) -> Result<(), StoreError> {
        in_time(async {
            let mut lease = self.lease().await?;
            let mut tx = lease.begin().await?;
            match event {
                Event::Occupied { slot_id, holder, at } => self.occupied(&mut tx, slot_id, holder, *at).await?,
                Event::Freed { slot_id, holder, at } => {
                    if let Some(open) = open_session(&mut tx, slot_id).await?
                        && free_ends(&open, holder, *at)
                    {
                        close(&mut tx, open.id, *at).await?;
                    }
                }
                Event::Snapshot { slots, at } => {
                    let listed: HashMap<_, _> = slots.iter().map(|s| (s.slot_id.as_str(), s)).collect();
                    let (mut ids, mut ends) = (vec![], vec![]);
                    for open in all_open(&mut tx).await? {
                        if let Some(end) = snapshot_ends(&open, listed.get(open.slot_id.as_str()).copied(), *at) {
                            ids.push(open.id);
                            ends.push(end);
                        }
                    }
                    // In one statement: one per session could outlast CALL_TIMEOUT and then be retried for ever.
                    sqlx::query(
                        "UPDATE parking_sessions AS s SET exit_time = ended.at
                         FROM UNNEST($1::int[], $2::timestamptz[]) AS ended (id, at) WHERE s.id = ended.id AND s.exit_time IS NULL",
                    )
                    .bind(ids)
                    .bind(ends)
                    .execute(&mut *tx)
                    .await?;
                    self.forget_old_plates(&mut tx, *at).await?;
                }
                Event::Verified { holder, plate, registered, at } => self.verified(&mut tx, holder, plate, *registered, *at).await?,
                Event::Crash { event_id, camera_id, severity, details, at } => {
                    insert_alert(&mut tx, *event_id, "crash", Some(severity), camera_id, details, *at).await?;
                }
            }
            tx.commit().await?;
            lease.give_back();
            Ok(())
        })
        .await
    }

    async fn occupied(&self, tx: &mut PgConnection, slot_id: &str, holder: &Holder, at: OffsetDateTime) -> sqlx::Result<()> {
        let open = open_session(tx, slot_id).await?;
        let last = last_session(tx, slot_id).await?;
        let (session_id, since) = match on_occupied(open.as_ref(), last.as_ref(), holder, at) {
            OnOccupied::Ignore => return Ok(()),
            OnOccupied::HandOver(id) => {
                sqlx::query("UPDATE parking_sessions SET camera_id = $2, track_id = $3, holder_since = $4 WHERE id = $1")
                    .bind(id)
                    .bind(&holder.camera_id)
                    .bind(holder.track_id)
                    .bind(at)
                    .execute(&mut *tx)
                    .await?;
                (id, at)
            }
            OnOccupied::Open(entry) => {
                let id = sqlx::query_scalar(
                    "INSERT INTO parking_sessions (slot_id, camera_id, track_id, entry_time, holder_since)
                     VALUES ($1, $2, $3, $4, $4) RETURNING id",
                )
                .bind(slot_id)
                .bind(&holder.camera_id)
                .bind(holder.track_id)
                .bind(entry)
                .fetch_one(&mut *tx)
                .await?;
                (id, entry)
            }
        };
        // The plate may have been read on the way in, before the car reached its slot.
        let known = sqlx::query("SELECT plate_number, is_registered, seen_at FROM track_plates WHERE camera_id = $1 AND track_id = $2")
            .bind(&holder.camera_id)
            .bind(holder.track_id)
            .fetch_optional(&mut *tx)
            .await?;
        let Some(row) = known else { return Ok(()) };
        let seen_at = row.try_get("seen_at")?;
        if plate_applies(seen_at, since, self.plate_window) && open.is_none_or(|open| handover_takes_plate(&open, holder, seen_at)) {
            let plate: String = row.try_get("plate_number")?;
            set_plate(tx, session_id, slot_id, &holder.camera_id, &plate, row.try_get("is_registered")?, at).await?;
        }
        Ok(())
    }

    /// A plate outside the window can never be used again, and it is personal data: do not keep it. The one exception is the
    /// plate an open session shows anyway: its row is how a late copy of an older reading is told from a new one.
    async fn forget_old_plates(&self, tx: &mut PgConnection, at: OffsetDateTime) -> sqlx::Result<()> {
        sqlx::query(
            "DELETE FROM track_plates AS p WHERE seen_at < $1 AND NOT EXISTS (SELECT FROM parking_sessions AS s WHERE s.exit_time IS NULL
                 AND s.camera_id = p.camera_id AND s.track_id = p.track_id AND s.plate_number = p.plate_number)",
        )
        .bind(at - self.plate_window)
        .execute(tx)
        .await?;
        Ok(())
    }

    async fn verified(
        &self,
        tx: &mut PgConnection,
        holder: &Holder,
        plate: &str,
        registered: bool,
        at: OffsetDateTime,
    ) -> sqlx::Result<()> {
        self.forget_old_plates(tx, at).await?;
        let newest = sqlx::query(
            "INSERT INTO track_plates (camera_id, track_id, plate_number, is_registered, seen_at) VALUES ($1, $2, $3, $4, $5)
             ON CONFLICT (camera_id, track_id) DO UPDATE
             SET plate_number = EXCLUDED.plate_number, is_registered = EXCLUDED.is_registered, seen_at = EXCLUDED.seen_at
             WHERE track_plates.seen_at < EXCLUDED.seen_at",
        )
        .bind(&holder.camera_id)
        .bind(holder.track_id)
        .bind(plate)
        .bind(registered)
        .bind(at)
        .execute(&mut *tx)
        .await?
        .rows_affected()
            > 0;
        if !newest {
            return Ok(());
        }
        let held = sqlx::query(
            // A car stands in one slot, or in a few that overlap. The limit is for forged events that put it in thousands.
            "SELECT id, slot_id, holder_since FROM parking_sessions WHERE camera_id = $1 AND track_id = $2 AND exit_time IS NULL
             ORDER BY holder_since DESC, id DESC LIMIT 10",
        )
        .bind(&holder.camera_id)
        .bind(holder.track_id)
        .fetch_all(&mut *tx)
        .await?;
        for row in held {
            if plate_applies(at, row.try_get("holder_since")?, self.plate_window) {
                let slot_id: String = row.try_get("slot_id")?;
                set_plate(tx, row.try_get("id")?, &slot_id, &holder.camera_id, plate, registered, at).await?;
            }
        }
        Ok(())
    }

    pub async fn sessions(&self, slot_id: Option<&str>, plate: Option<&str>, page: &Page) -> Result<Vec<Session>, StoreError> {
        self.read(
            sqlx::query_as(
                "SELECT id, slot_id, camera_id, track_id, plate_number, is_registered, entry_time, exit_time FROM parking_sessions
                 WHERE ($1::text IS NULL OR slot_id = $1) AND ($2::text IS NULL OR plate_number = $2)
                   AND ($3::timestamptz IS NULL OR entry_time >= $3) AND ($4::timestamptz IS NULL OR entry_time < $4)
                   AND ($5::int IS NULL OR id < $5)
                 ORDER BY id DESC LIMIT $6",
            )
            .bind(slot_id)
            .bind(plate)
            .bind(page.from)
            .bind(page.to)
            .bind(page.before_id)
            .bind(page.limit),
        )
        .await
    }

    pub async fn active(&self) -> Result<Vec<Session>, StoreError> {
        self.read(
            sqlx::query_as(
                "SELECT id, slot_id, camera_id, track_id, plate_number, is_registered, entry_time, exit_time FROM parking_sessions
                 WHERE exit_time IS NULL ORDER BY id DESC LIMIT $1",
            )
            .bind(MAX_ACTIVE),
        )
        .await
    }

    pub async fn alerts(&self, kind: Option<&str>, page: &Page) -> Result<Vec<Alert>, StoreError> {
        self.read(
            sqlx::query_as(
                "SELECT id, alert_type, severity, camera_id, details, created_at FROM alerts
                 WHERE ($1::text IS NULL OR alert_type = $1)
                   AND ($2::timestamptz IS NULL OR created_at >= $2) AND ($3::timestamptz IS NULL OR created_at < $3)
                   AND ($4::int IS NULL OR id < $4)
                 ORDER BY id DESC LIMIT $5",
            )
            .bind(kind)
            .bind(page.from)
            .bind(page.to)
            .bind(page.before_id)
            .bind(page.limit),
        )
        .await
    }
}

/// A connection on loan from the pool, which gets it back only after a call that ended well. The pool would otherwise wait,
/// without a limit, for the answer to an abandoned query, and five of those would use up all its places.
struct Lease(Option<PoolConnection<Postgres>>);

impl Lease {
    fn give_back(mut self) {
        self.0.take();
    }
}

impl Deref for Lease {
    type Target = PgConnection;
    fn deref(&self) -> &PgConnection {
        self.0.as_ref().expect("only give_back and drop take it, and both end the lease")
    }
}

impl DerefMut for Lease {
    fn deref_mut(&mut self) -> &mut PgConnection {
        self.0.as_mut().expect("only give_back and drop take it, and both end the lease")
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        if let Some(connection) = self.0.take() {
            drop(connection.detach());
        }
    }
}

// A database that accepts a query but never answers must not hang the service.
async fn in_time<T>(call: impl Future<Output = sqlx::Result<T>>) -> Result<T, StoreError> {
    match tokio::time::timeout(CALL_TIMEOUT, call).await {
        Ok(result) => result.map_err(StoreError::from),
        Err(_) => Err(StoreError::Unavailable("no answer in time".into())),
    }
}

const OPEN: &str = "SELECT id, slot_id, camera_id, track_id, holder_since, plate_number IS NOT NULL AS has_plate
    FROM parking_sessions WHERE exit_time IS NULL";
const OPEN_IN_SLOT: &str = "SELECT id, slot_id, camera_id, track_id, holder_since, plate_number IS NOT NULL AS has_plate
    FROM parking_sessions WHERE exit_time IS NULL AND slot_id = $1";

fn to_open(row: &sqlx::postgres::PgRow) -> sqlx::Result<OpenSession> {
    Ok(OpenSession {
        id: row.try_get("id")?,
        slot_id: row.try_get("slot_id")?,
        holder: Holder { camera_id: row.try_get("camera_id")?, track_id: row.try_get("track_id")? },
        holder_since: row.try_get("holder_since")?,
        has_plate: row.try_get("has_plate")?,
    })
}

async fn open_session(tx: &mut PgConnection, slot_id: &str) -> sqlx::Result<Option<OpenSession>> {
    sqlx::query(OPEN_IN_SLOT).bind(slot_id).fetch_optional(tx).await?.as_ref().map(to_open).transpose()
}

async fn all_open(tx: &mut PgConnection) -> sqlx::Result<Vec<OpenSession>> {
    sqlx::query(OPEN).fetch_all(tx).await?.iter().map(to_open).collect()
}

async fn last_session(tx: &mut PgConnection, slot_id: &str) -> sqlx::Result<Option<LastSession>> {
    let row = sqlx::query(
        "SELECT camera_id, track_id, holder_since, exit_time FROM parking_sessions
         WHERE slot_id = $1 AND exit_time IS NOT NULL ORDER BY exit_time DESC, id DESC LIMIT 1",
    )
    .bind(slot_id)
    .fetch_optional(tx)
    .await?;
    row.map(|row| {
        Ok(LastSession {
            holder: Holder { camera_id: row.try_get("camera_id")?, track_id: row.try_get("track_id")? },
            holder_since: row.try_get("holder_since")?,
            exit: row.try_get("exit_time")?,
        })
    })
    .transpose()
}

async fn close(tx: &mut PgConnection, id: i32, at: OffsetDateTime) -> sqlx::Result<()> {
    sqlx::query("UPDATE parking_sessions SET exit_time = $2 WHERE id = $1 AND exit_time IS NULL").bind(id).bind(at).execute(tx).await?;
    Ok(())
}

async fn set_plate(
    tx: &mut PgConnection,
    session_id: i32,
    slot_id: &str,
    camera_id: &str,
    plate: &str,
    registered: bool,
    at: OffsetDateTime,
) -> sqlx::Result<()> {
    sqlx::query("UPDATE parking_sessions SET plate_number = $2, is_registered = $3 WHERE id = $1")
        .bind(session_id)
        .bind(plate)
        .bind(registered)
        .execute(&mut *tx)
        .await?;
    if registered {
        return Ok(());
    }
    let alert_id = Uuid::new_v5(&ALERT_NAMESPACE, format!("{UNREGISTERED}:{session_id}").as_bytes());
    let details = json!({ "session_id": session_id, "slot_id": slot_id });
    insert_alert(tx, alert_id, UNREGISTERED, None, camera_id, &details, at).await
}

async fn insert_alert(
    tx: &mut PgConnection,
    event_id: Uuid,
    kind: &str,
    severity: Option<&str>,
    camera_id: &str,
    details: &Value,
    at: OffsetDateTime,
) -> sqlx::Result<()> {
    sqlx::query(
        "INSERT INTO alerts (event_id, alert_type, severity, camera_id, details, created_at) VALUES ($1, $2, $3, $4, $5, $6)
         ON CONFLICT (event_id) DO NOTHING",
    )
    .bind(event_id)
    .bind(kind)
    .bind(severity)
    .bind(camera_id)
    .bind(details)
    .bind(at)
    .execute(tx)
    .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_refused_data_is_given_up() {
        assert!(["22001", "23514", "23502"].into_iter().all(refuses_the_data));
        assert!(!["23505", "25006", "53300", "57P01", ""].into_iter().any(refuses_the_data));
    }

    #[tokio::test(start_paused = true)]
    async fn a_call_without_an_answer_ends() {
        let started = tokio::time::Instant::now();
        assert!(matches!(in_time(std::future::pending::<sqlx::Result<()>>()).await, Err(StoreError::Unavailable(_))));
        assert_eq!(started.elapsed(), CALL_TIMEOUT);
    }
}
