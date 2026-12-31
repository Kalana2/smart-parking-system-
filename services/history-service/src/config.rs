//! Settings, read once at start: a bad value stops the service then, not at the first event.

use std::{path::PathBuf, str::FromStr};

use sqlx::postgres::PgConnectOptions;
use time::Duration;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
#[error("{name} must be a whole number from {min} to {max}")]
pub struct ConfigError {
    name: &'static str,
    min: u32,
    max: u32,
}

#[derive(Clone)] // no Debug: it holds the broker password
pub struct Rabbit {
    pub host: String,
    pub port: u16,
    pub user: String,
    pub password: String,
    pub exchange: String,
    pub queue: String,
}

pub struct Config {
    pub port: u16,
    pub rabbit: Rabbit,
    pub database: PgConnectOptions,
    pub schema_dir: PathBuf,
    pub plate_window: Duration,
    pub allowed_hosts: Vec<String>,
}

impl Config {
    pub fn load(env: impl Fn(&str) -> Option<String>) -> Result<Self, ConfigError> {
        let text = |name: &str, fallback: &str| env(name).filter(|v| !v.is_empty()).unwrap_or_else(|| fallback.into());
        Ok(Self {
            port: whole(&env, "PORT", 3003, 1, 65535)?,
            rabbit: Rabbit {
                host: text("RABBITMQ_HOST", "rabbitmq"),
                port: whole(&env, "RABBITMQ_PORT", 5672, 1, 65535)?,
                user: text("RABBITMQ_USER", "parking_admin"),
                password: text("RABBITMQ_PASSWORD", "parking_password"),
                exchange: text("RABBITMQ_EXCHANGE", "events"),
                queue: text("RABBITMQ_QUEUE", "history-service"),
            },
            database: PgConnectOptions::new_without_pgpass()
                .host(&text("POSTGRES_HOST", "postgres"))
                .port(whole(&env, "POSTGRES_PORT", 5432, 1, 65535)?)
                .database(&text("POSTGRES_DB", "smart_parking"))
                .username(&text("POSTGRES_USER", "parking_admin"))
                .password(&text("POSTGRES_PASSWORD", "parking_password")),
            schema_dir: text("EVENT_SCHEMA_DIR", "/app/shared/events").into(),
            plate_window: Duration::seconds(whole(&env, "PLATE_WINDOW_SEC", 600_u32, 1, 86400)?.into()),
            allowed_hosts: text("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1],history-service")
                .split(',')
                .map(|host| host.trim().to_lowercase())
                .filter(|host| !host.is_empty())
                .collect(),
        })
    }
}

fn whole<T: FromStr + TryFrom<u32>>(
    env: impl Fn(&str) -> Option<String>,
    name: &'static str,
    fallback: T,
    min: u32,
    max: u32,
) -> Result<T, ConfigError> {
    let Some(raw) = env(name).filter(|v| !v.is_empty()) else { return Ok(fallback) };
    let value = raw.parse::<u32>().ok().filter(|v| (min..=max).contains(v));
    value.and_then(|v| T::try_from(v).ok()).ok_or(ConfigError { name, min, max })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn load(pairs: &[(&str, &str)]) -> Result<Config, ConfigError> {
        Config::load(|name| pairs.iter().find(|(key, _)| *key == name).map(|(_, value)| value.to_string()))
    }

    #[test]
    fn has_working_defaults_and_treats_empty_as_unset() {
        let config = load(&[("PORT", "")]).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!((config.port, config.rabbit.queue.as_str()), (3003, "history-service"));
        assert_eq!(config.plate_window, Duration::minutes(10));
        assert_eq!(config.allowed_hosts, ["localhost", "127.0.0.1", "[::1]", "history-service"]);
    }

    #[test]
    fn reads_and_tidies_the_host_list() {
        let config = load(&[("ALLOWED_HOSTS", " Parking.local , ,localhost")]).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(config.allowed_hosts, ["parking.local", "localhost"]);
    }

    #[test]
    fn refuses_numbers_that_are_not_whole_or_out_of_range() {
        for (name, value) in [
            ("PORT", "0"),
            ("PORT", "65536"),
            ("PORT", "80.5"),
            ("RABBITMQ_PORT", "x"),
            ("POSTGRES_PORT", "-1"),
            ("PLATE_WINDOW_SEC", "0"),
            ("PLATE_WINDOW_SEC", "86401"),
        ] {
            assert_eq!(load(&[(name, value)]).err().map(|e| e.name), Some(name), "{name}={value}");
        }
    }
}
