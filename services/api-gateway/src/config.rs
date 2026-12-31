//! Settings, read once at start: a bad value stops the gateway then, not at the first login.

use std::{str::FromStr, time::Duration};

use axum::http::uri::Authority;
use sqlx::postgres::PgConnectOptions;

const MIN_SECRET_CHARS: usize = 32;

/// Never carries the value: it may be the secret.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum ConfigError {
    #[error("{0} must be a whole number from {1} to {2}")]
    Number(&'static str, u32, u32),
    #[error("JWT_SECRET must be set to at least {MIN_SECRET_CHARS} random characters, not an example: openssl rand -hex 32")]
    Secret,
    #[error("{0} must be host:port")]
    Address(&'static str),
}

pub struct Config {
    pub port: u16,
    pub database: PgConnectOptions,
    pub jwt_secret: String,
    pub token_ttl: Duration,
    pub login_per_min: u32,
    pub requests_per_min: u32,
    pub connections_per_addr: usize,
    pub upstream_timeout: Duration,
    pub verification: Authority,
    pub aggregator: Authority,
    pub history: Authority,
}

type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

impl Config {
    pub fn load(env: Env) -> Result<Self, ConfigError> {
        let seconds = |name, fallback, min, max| whole(env, name, fallback, min, max).map(|n: u32| Duration::from_secs(n.into()));
        Ok(Self {
            port: port(env)?,
            database: database(env)?,
            jwt_secret: secret(env)?,
            token_ttl: seconds("TOKEN_TTL_SEC", 3600, 60, 86400)?,
            login_per_min: whole(env, "LOGIN_PER_MIN", 10, 1, 1000)?,
            requests_per_min: whole(env, "REQUESTS_PER_MIN", 300, 1, 100_000)?,
            connections_per_addr: whole(env, "CONNECTIONS_PER_ADDR", 64, 1, 512)?,
            upstream_timeout: seconds("UPSTREAM_TIMEOUT_SEC", 10, 1, 12)?, // under the limit on a whole request
            verification: address(env, "VERIFICATION_ADDR", "verification-service:3001")?,
            aggregator: address(env, "AGGREGATOR_ADDR", "aggregator-service:3002")?,
            history: address(env, "HISTORY_ADDR", "history-service:3003")?,
        })
    }
}

pub fn port(env: Env) -> Result<u16, ConfigError> {
    whole(env, "PORT", 5000, 1, 65535)
}

/// On its own, because `create-user` needs nothing else.
pub fn database(env: Env) -> Result<PgConnectOptions, ConfigError> {
    Ok(PgConnectOptions::new_without_pgpass()
        .host(&text(env, "POSTGRES_HOST", "postgres"))
        .port(whole(env, "POSTGRES_PORT", 5432, 1, 65535)?)
        .database(&text(env, "POSTGRES_DB", "smart_parking"))
        .username(&text(env, "POSTGRES_USER", "parking_admin"))
        .password(&text(env, "POSTGRES_PASSWORD", "parking_password")))
}

fn text(env: Env, name: &str, fallback: &str) -> String {
    env(name).filter(|v| !v.is_empty()).unwrap_or_else(|| fallback.into())
}

fn secret(env: Env) -> Result<String, ConfigError> {
    let value = text(env, "JWT_SECRET", "");
    let example = ["change", "secret", "example"].iter().any(|word| value.to_lowercase().contains(word));
    if value.chars().count() < MIN_SECRET_CHARS || example { Err(ConfigError::Secret) } else { Ok(value) }
}

fn address(env: Env, name: &'static str, fallback: &str) -> Result<Authority, ConfigError> {
    let address = text(env, name, fallback).parse::<Authority>().ok();
    address.filter(|a| a.port_u16().is_some() && !a.as_str().contains('@')).ok_or(ConfigError::Address(name))
}

fn whole<T: FromStr + TryFrom<u32>>(env: Env, name: &'static str, fallback: T, min: u32, max: u32) -> Result<T, ConfigError> {
    let Some(raw) = env(name).filter(|v| !v.is_empty()) else { return Ok(fallback) };
    let value = raw.parse::<u32>().ok().filter(|v| (min..=max).contains(v));
    value.and_then(|v| T::try_from(v).ok()).ok_or(ConfigError::Number(name, min, max))
}

#[cfg(test)]
mod tests {
    use super::*;

    const GOOD: &str = "0123456789abcdef0123456789abcdef";

    fn load(pairs: &[(&str, &str)]) -> Result<Config, ConfigError> {
        let find = |name: &str| pairs.iter().find(|(key, _)| *key == name).map(|(_, value)| value.to_string());
        Config::load(&|name| find(name).or_else(|| (name == "JWT_SECRET").then(|| GOOD.into())))
    }

    #[test]
    fn has_working_defaults() {
        let config = load(&[("PORT", "")]).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!((config.port, config.login_per_min, config.requests_per_min), (5000, 10, 300));
        assert_eq!((config.token_ttl.as_secs(), config.upstream_timeout.as_secs()), (3600, 10));
        assert_eq!(config.history.as_str(), "history-service:3003");
    }

    #[test]
    fn refuses_a_weak_secret() {
        for bad in ["", &GOOD[1..], "change-me-in-production-0123456789abcdef", "your_jwt_SECRET_key_0123456789abcdef"] {
            assert_eq!(load(&[("JWT_SECRET", bad)]).err(), Some(ConfigError::Secret), "{bad}");
        }
    }

    #[test]
    fn refuses_bad_numbers_and_addresses() {
        for (name, value) in [("PORT", "0"), ("TOKEN_TTL_SEC", "59"), ("LOGIN_PER_MIN", "x"), ("UPSTREAM_TIMEOUT_SEC", "13")] {
            assert!(matches!(load(&[(name, value)]).err(), Some(ConfigError::Number(n, ..)) if n == name), "{name}={value}");
        }
        for value in ["history-service", "http://history:3003", "a@history:3003", "history:3003/x"] {
            assert_eq!(load(&[("HISTORY_ADDR", value)]).err(), Some(ConfigError::Address("HISTORY_ADDR")), "{value}");
        }
    }
}
