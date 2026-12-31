//! Accepts connections, with the time limits that axum::serve does not have: this is the one port strangers can reach.

use std::{
    collections::HashMap,
    net::IpAddr,
    sync::{Arc, Mutex, PoisonError},
    time::Duration,
};

use axum::{Extension, Router};
use hyper::server::conn::http1;
use hyper_util::{
    rt::{TokioIo, TokioTimer},
    service::TowerToHyperService,
};
use tokio::{
    net::{TcpListener, TcpStream},
    sync::{Semaphore, watch},
    task::JoinSet,
    time::{sleep, timeout},
};

use crate::http::Peer;

const MAX_CONNECTIONS: usize = 512;
/// To send all headers, and also how long an idle connection stays open.
const HEADER_TIMEOUT: Duration = Duration::from_secs(10);
/// A connection is not kept longer than this, so one that reads its answer too slowly ends too.
const MAX_AGE: Duration = Duration::from_secs(300);
const LAST_ANSWER: Duration = Duration::from_secs(20);

/// The open connections of each address, so that one cannot take all places.
#[derive(Clone, Default)]
struct Guests(Arc<Mutex<HashMap<IpAddr, usize>>>);

struct Guest(Guests, IpAddr);

impl Guests {
    fn enter(&self, address: IpAddr, max: usize) -> Option<Guest> {
        let mut open = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        let count = open.entry(address).or_insert(0);
        (*count < max).then(|| {
            *count += 1;
            Guest(self.clone(), address)
        })
    }
}

impl Drop for Guest {
    fn drop(&mut self) {
        let mut open = self.0.0.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(count) = open.get_mut(&self.1) {
            *count -= 1;
            if *count == 0 {
                open.remove(&self.1);
            }
        }
    }
}

/// Serves until `stop`, then lets running requests finish.
pub async fn serve(listener: TcpListener, app: Router, per_address: usize, mut stop: watch::Receiver<bool>) {
    let guests = Guests::default();
    let places = Arc::new(Semaphore::new(MAX_CONNECTIONS));
    let mut open = JoinSet::new();
    loop {
        let place = places.clone().acquire_owned().await;
        let accepted = tokio::select! {
            _ = stop.wait_for(|stop| *stop) => break,
            accepted = listener.accept() => accepted,
        };
        while open.try_join_next().is_some() {}
        match accepted {
            Ok((stream, peer)) => {
                let Some(guest) = guests.enter(peer.ip(), per_address) else { continue }; // dropping the stream closes it
                let (app, stop) = (app.clone().layer(Extension(Peer(peer.ip()))), stop.clone());
                open.spawn(async move {
                    let _held = (place, guest);
                    connection(stream, app, stop).await;
                });
            }
            Err(error) => {
                tracing::error!(%error, "could not accept a connection");
                sleep(Duration::from_millis(100)).await; // out of file handles, say: do not spin
            }
        }
    }
    while open.join_next().await.is_some() {}
}

async fn connection(stream: TcpStream, app: Router, mut stop: watch::Receiver<bool>) {
    let connection = http1::Builder::new()
        .timer(TokioTimer::new())
        .header_read_timeout(HEADER_TIMEOUT)
        .serve_connection(TokioIo::new(stream), TowerToHyperService::new(app));
    tokio::pin!(connection);
    tokio::select! {
        _ = connection.as_mut() => return, // an error here is the client's: it left or was too slow
        _ = sleep(MAX_AGE) => {}
        _ = stop.wait_for(|stop| *stop) => {}
    }
    connection.as_mut().graceful_shutdown();
    let _ = timeout(LAST_ANSWER, connection).await;
}
