//! One durable queue, one message at a time: the order of a slot's events is what makes a session.

use std::time::{Duration, Instant};

use futures_util::StreamExt;
use lapin::{
    Connection, ConnectionProperties, ExchangeKind,
    options::{BasicAckOptions, BasicConsumeOptions, BasicQosOptions, ExchangeDeclareOptions, QueueBindOptions, QueueDeclareOptions},
    types::{AMQPValue, FieldTable},
    uri::{AMQPAuthority, AMQPQueryString, AMQPScheme, AMQPUri, AMQPUserInfo},
};
use time::OffsetDateTime;
use tokio::sync::watch;

use crate::{
    config::Rabbit,
    events::{Event, KEYS, Parser},
    store::{Store, StoreError},
};

const FIRST_WAIT: Duration = Duration::from_secs(1);
const LONGEST_WAIT: Duration = Duration::from_secs(30);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
const STABLE: Duration = Duration::from_secs(30);
const MAX_RETURNS: i32 = 4; // with the waits above, a message that breaks the connection holds the queue up for about 30 s
const MAX_DEAD: i32 = 1000;
const DEAD_FOR_MS: i32 = 7 * 24 * 3600 * 1000; // such a message can hold a plate, so it is not kept for ever

/// Keeps a connection to the broker until `stop`, waiting 1, 2, 4 ... 30 seconds between attempts.
pub async fn run(rabbit: Rabbit, parser: Parser, store: Store, connected: watch::Sender<bool>, mut stop: watch::Receiver<bool>) {
    let mut wait = FIRST_WAIT;
    while !*stop.borrow() {
        let started = Instant::now();
        let result = consume(&rabbit, &parser, &store, &connected, &mut stop).await;
        connected.send_replace(false);
        match result {
            Ok(()) if *stop.borrow() => return,
            Ok(()) => tracing::warn!("the broker ended the consumer: reconnecting"),
            Err(error) => tracing::warn!(%error, "broker unavailable"),
        }
        // Only a connection that lasted starts the waiting over, so one refused right after every connect is not hammered.
        if started.elapsed() >= STABLE {
            wait = FIRST_WAIT;
        }
        if !pause(wait, &mut stop).await {
            return;
        }
        wait = (wait * 2).min(LONGEST_WAIT);
    }
}

#[derive(Debug, thiserror::Error)]
enum BrokerError {
    #[error("no answer in time")]
    Timeout,
    #[error("{0}")]
    Amqp(#[from] lapin::Error),
}

async fn consume(
    rabbit: &Rabbit,
    parser: &Parser,
    store: &Store,
    connected: &watch::Sender<bool>,
    stop: &mut watch::Receiver<bool>,
) -> Result<(), BrokerError> {
    let (connection, mut deliveries) =
        tokio::time::timeout(CONNECT_TIMEOUT, subscribe(rabbit)).await.map_err(|_| BrokerError::Timeout)??;
    connected.send_replace(true);
    tracing::info!("connected to the broker");
    loop {
        let delivery = tokio::select! {
            _ = stop.wait_for(|stop| *stop) => break,
            next = deliveries.next() => match next {
                Some(delivery) => delivery?,
                None => return Ok(()),
            },
        };
        let key = delivery.routing_key.as_str();
        if !process(parser, key, &delivery.data, async |event| store.record(event).await, stop).await {
            break; // stopping: the broker gives the unacknowledged message out again
        }
        delivery.ack(BasicAckOptions::default()).await?;
    }
    connection.close(200, "stopping".into()).await?;
    Ok(())
}

async fn subscribe(rabbit: &Rabbit) -> Result<(Connection, lapin::Consumer), lapin::Error> {
    // Built field by field: a password with "/" or "@" in it would break a URL.
    let uri = AMQPUri {
        scheme: AMQPScheme::AMQP,
        authority: AMQPAuthority {
            userinfo: AMQPUserInfo { username: rabbit.user.clone(), password: rabbit.password.clone() },
            host: rabbit.host.clone(),
            port: rabbit.port,
        },
        vhost: "/".into(),
        query: AMQPQueryString { heartbeat: Some(30), ..Default::default() },
    };
    let connection = Connection::connect_uri(uri, ConnectionProperties::default()).await?;
    let channel = connection.create_channel().await?;
    let (exchange, queue) = (rabbit.exchange.as_str(), rabbit.queue.as_str());
    let durable = ExchangeDeclareOptions { durable: true, ..Default::default() };
    channel.exchange_declare(exchange.into(), ExchangeKind::Topic, durable, FieldTable::default()).await?;
    let durable = QueueDeclareOptions { durable: true, ..Default::default() };
    // Some messages break the client library itself, before `process` can drop them, and with them the connection. The broker
    // counts such returns and sets the message aside; otherwise it would come back first, for ever, and block the queue.
    let dead = format!("{queue}.dead");
    let mut limits = FieldTable::default();
    limits.insert("x-max-length".into(), AMQPValue::LongInt(MAX_DEAD));
    limits.insert("x-message-ttl".into(), AMQPValue::LongInt(DEAD_FOR_MS));
    channel.queue_declare(dead.as_str().into(), durable, limits).await?;
    let mut limits = FieldTable::default();
    limits.insert("x-queue-type".into(), AMQPValue::LongString("quorum".into()));
    limits.insert("x-delivery-limit".into(), AMQPValue::LongInt(MAX_RETURNS));
    limits.insert("x-dead-letter-exchange".into(), AMQPValue::LongString("".into()));
    limits.insert("x-dead-letter-routing-key".into(), AMQPValue::LongString(dead.as_str().into()));
    channel.queue_declare(queue.into(), durable, limits).await?;
    for key in KEYS {
        channel.queue_bind(queue.into(), exchange.into(), key.into(), QueueBindOptions::default(), FieldTable::default()).await?;
    }
    channel.basic_qos(1, BasicQosOptions::default()).await?;
    let consumer = channel.basic_consume(queue.into(), "".into(), BasicConsumeOptions::default(), FieldTable::default()).await?;
    Ok((connection, consumer))
}

/// Handles one message; false when the service stopped before it was recorded, so it must not be acknowledged.
///
/// While the database is down the same message is tried again here. Putting it back on the queue could let a later event of
/// the same slot overtake it.
async fn process(
    parser: &Parser,
    key: &str,
    body: &[u8],
    record: impl AsyncFn(&Event) -> Result<(), StoreError>,
    stop: &mut watch::Receiver<bool>,
) -> bool {
    let event = match parser.parse(key, body, OffsetDateTime::now_utc()) {
        Ok(event) => event,
        Err(reason) => {
            // The key is the sender's text too, so only a known one is written down.
            let key = KEYS.iter().find(|known| **known == key).unwrap_or(&"unknown");
            tracing::warn!(%reason, key, bytes = body.len(), "dropped a message");
            return true;
        }
    };
    let mut wait = FIRST_WAIT;
    loop {
        match record(&event).await {
            Ok(()) => return true,
            Err(error @ StoreError::Data(_)) => {
                tracing::error!(%error, key, "dropped a message that can never be recorded");
                return true;
            }
            Err(error) => tracing::error!(%error, key, "could not record an event, trying again"),
        }
        if !pause(wait, stop).await {
            return false;
        }
        wait = (wait * 2).min(LONGEST_WAIT);
    }
}

/// Waits, but not past a stop. False when stopping.
pub async fn pause(wait: Duration, stop: &mut watch::Receiver<bool>) -> bool {
    tokio::time::timeout(wait, stop.wait_for(|stop| *stop)).await.is_err()
}

#[cfg(test)]
mod tests {
    use std::{cell::Cell, path::Path};

    use super::*;
    use crate::events::SLOT_UPDATED;

    const FREE: &[u8] = br#"{"event_id":"6f1c2b1e-93a5-4a6e-8a55-0d8f3f3c7a10","timestamp":"2026-01-01T11:00:00Z","camera_id":"cam-1",
        "slot_id":"A1","status":"free","track_id":5,"iou_score":0}"#;

    fn parser() -> Parser {
        Parser::load(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../shared/events")).unwrap()
    }

    // Answers with each result in turn; returns (acknowledge?, attempts).
    async fn attempts(body: &[u8], results: &[fn() -> Result<(), StoreError>], stopping: bool) -> (bool, usize) {
        let (_keep, mut stop) = watch::channel(stopping);
        let count = Cell::new(0);
        let record = async |_: &Event| {
            count.set(count.get() + 1);
            results[count.get() - 1]()
        };
        let ack = process(&parser(), SLOT_UPDATED, body, record, &mut stop).await;
        (ack, count.get())
    }

    fn down() -> Result<(), StoreError> {
        Err(StoreError::Unavailable("test".into()))
    }

    #[tokio::test(start_paused = true)]
    async fn an_outage_is_waited_out_with_the_same_message() {
        let started = tokio::time::Instant::now();
        assert_eq!(attempts(FREE, &[down, down, down, || Ok(())], false).await, (true, 4));
        assert_eq!(started.elapsed().as_secs(), 1 + 2 + 4);
    }

    #[tokio::test]
    async fn data_the_database_refuses_is_dropped_at_once() {
        assert_eq!(attempts(FREE, &[|| Err(StoreError::Data("22001".into()))], false).await, (true, 1));
    }

    #[tokio::test]
    async fn a_bad_message_is_acknowledged_and_never_reaches_the_database() {
        assert_eq!(attempts(b"{}", &[], false).await, (true, 0));
    }

    #[tokio::test]
    async fn a_stop_during_an_outage_leaves_the_message_on_the_queue() {
        assert_eq!(attempts(FREE, &[down], true).await, (false, 1));
    }
}
