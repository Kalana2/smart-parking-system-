//! The accounts, in the `users` table.
//!
//! The table is made here with one statement and not by sqlx's migrations: those keep their list in a table that the history
//! service already uses in this database, and each would refuse to start over the other's entries.

use std::{
    ops::{Deref, DerefMut},
    time::Duration,
};

use sqlx::{
    PgConnection, PgPool, Postgres,
    pool::PoolConnection,
    postgres::{PgConnectOptions, PgPoolOptions},
};

use crate::auth::Role;

const CALL_TIMEOUT: Duration = Duration::from_secs(5);

// As in infra/docker/postgres/init.sql, which only runs for a new volume.
const TABLE: &str = "CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    email         VARCHAR(254) UNIQUE NOT NULL,
    password_hash VARCHAR(100) NOT NULL,
    role          VARCHAR(20) NOT NULL DEFAULT 'viewer',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
)";

/// Safe to log: the database's own message can quote an email.
#[derive(Debug, thiserror::Error)]
#[error("the database is unavailable ({0})")]
pub struct Unavailable(String);

impl From<sqlx::Error> for Unavailable {
    fn from(error: sqlx::Error) -> Self {
        Self(match error {
            sqlx::Error::Database(db) => db.code().unwrap_or_default().into_owned(),
            sqlx::Error::PoolTimedOut => "no connection in time".into(),
            _ => "connection error".into(),
        })
    }
}

#[derive(sqlx::FromRow)]
pub struct User {
    pub id: i32,
    pub email: String,
    pub password_hash: String,
    role: String,
}

impl User {
    /// None for a role this gateway does not know: such an account may do nothing.
    pub fn role(&self) -> Option<Role> {
        Role::parse(&self.role)
    }
}

#[derive(Clone)]
pub struct Users {
    pool: PgPool,
}

impl Users {
    /// Does not connect yet, so the gateway can start before its database does.
    pub fn new(options: PgConnectOptions) -> Self {
        // A query that was given up must not go on waiting inside Postgres, whose connections all services share.
        let options = options.options([("statement_timeout", "5s")]);
        Self { pool: PgPoolOptions::new().max_connections(5).acquire_timeout(Duration::from_secs(3)).connect_lazy_with(options) }
    }

    pub async fn prepare(&self) -> Result<(), Unavailable> {
        self.call(async |db| sqlx::query(TABLE).execute(db).await.map(drop)).await
    }

    pub async fn ping(&self) -> Result<(), Unavailable> {
        self.call(async |db| sqlx::query("SELECT 1 FROM users LIMIT 1").execute(db).await.map(drop)).await
    }

    pub async fn by_email(&self, email: &str) -> Result<Option<User>, Unavailable> {
        let find = "SELECT id, email, password_hash, role FROM users WHERE email = $1";
        self.call(async |db| sqlx::query_as(find).bind(email).fetch_optional(db).await).await
    }

    pub async fn by_id(&self, id: i32) -> Result<Option<User>, Unavailable> {
        let find = "SELECT id, email, password_hash, role FROM users WHERE id = $1";
        self.call(async |db| sqlx::query_as(find).bind(id).fetch_optional(db).await).await
    }

    /// Adds the account, or gives an existing one this password and role.
    pub async fn save(&self, email: &str, password_hash: &str, role: Role) -> Result<(), Unavailable> {
        let save = "INSERT INTO users (email, password_hash, role) VALUES ($1, $2, $3)
            ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash, role = EXCLUDED.role";
        self.call(async |db| sqlx::query(save).bind(email).bind(password_hash).bind(role.name()).execute(db).await.map(drop)).await
    }

    async fn call<T>(&self, work: impl AsyncFnOnce(&mut PgConnection) -> sqlx::Result<T>) -> Result<T, Unavailable> {
        let call = async {
            let mut lease = Lease(Some(self.pool.acquire().await?));
            let result = work(&mut lease).await?;
            lease.0.take(); // back to the pool
            Ok(result)
        };
        tokio::time::timeout(CALL_TIMEOUT, call).await.unwrap_or(Err(sqlx::Error::PoolTimedOut)).map_err(Unavailable::from)
    }
}

/// A connection on loan from the pool. One whose call did not end well is closed instead of returned: the pool would wait for
/// its answer without a limit, and frozen connections would use up all places.
struct Lease(Option<PoolConnection<Postgres>>);

impl Deref for Lease {
    type Target = PgConnection;
    fn deref(&self) -> &PgConnection {
        self.0.as_ref().expect("taken only when the call has ended")
    }
}

impl DerefMut for Lease {
    fn deref_mut(&mut self) -> &mut PgConnection {
        self.0.as_mut().expect("taken only when the call has ended")
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        if let Some(connection) = self.0.take() {
            drop(connection.detach());
        }
    }
}

/// Lower case, because people do not type their email the same way every time.
pub fn clean_email(text: &str) -> Option<String> {
    let email = text.trim().to_lowercase();
    let (name, domain) = email.split_once('@')?;
    let good = !name.is_empty() && !domain.is_empty() && !domain.contains('@') && email.len() <= 254;
    (good && email.chars().all(|c| c.is_ascii_graphic())).then_some(email)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn emails_are_cleaned_and_checked() {
        assert_eq!(clean_email(" Ann@Example.org ").as_deref(), Some("ann@example.org"));
        for bad in ["", "ann", "@example.org", "ann@", "a@b@c", "a n@b", "ann@b\0", "é@b", &format!("{}@b", "a".repeat(253))] {
            assert_eq!(clean_email(bad), None, "{bad}");
        }
    }
}
