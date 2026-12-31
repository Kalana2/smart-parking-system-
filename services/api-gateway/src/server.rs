//! Accepts connections, with the time limits that axum::serve does not have: this is the one port strangers can reach.

use std::{sync::Arc, time::Duration};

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

/// Serves until `stop`, then lets running requests finish.
pub async fn serve(listener: TcpListener, app: Router, mut stop: watch::Receiver<bool>) {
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
                let (app, stop) = (app.clone().layer(Extension(Peer(peer.ip()))), stop.clone());
                open.spawn(async move {
                    let _place = place;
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
