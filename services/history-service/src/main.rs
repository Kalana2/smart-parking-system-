use std::{
    io::{Read, Write},
    net::{Ipv4Addr, TcpStream},
    process::ExitCode,
    time::Duration,
};

use history_service::{
    config::Config,
    consumer::{pause, run},
    events::Parser,
    http::{App, router},
    store::Store,
};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    sync::watch,
};

type Failure = Box<dyn std::error::Error>;

fn main() -> ExitCode {
    let config = Config::load(|name| std::env::var(name).ok());
    // The image has no curl, so the program is its own health check.
    if std::env::args().nth(1).as_deref() == Some("healthcheck") {
        return if config.is_ok_and(|c| healthy(c.port).unwrap_or(false)) { ExitCode::SUCCESS } else { ExitCode::FAILURE };
    }
    tracing_subscriber::fmt().json().with_max_level(tracing::Level::INFO).init();
    match config.map_err(Failure::from).and_then(serve) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            tracing::error!(%error, "stopped");
            ExitCode::FAILURE
        }
    }
}

#[tokio::main]
async fn serve(config: Config) -> Result<(), Failure> {
    let parser = Parser::load(&config.schema_dir)?;
    let store = Store::new(config.database, config.plate_window);
    let (stopping, stop) = watch::channel(false);
    let (migrated_tx, migrated) = watch::channel(false);
    let (connected_tx, connected) = watch::channel(false);

    let listener = TcpListener::bind((Ipv4Addr::UNSPECIFIED, config.port)).await?;
    let app = router(App { store: store.clone(), migrated, connected, allowed_hosts: config.allowed_hosts });
    let mut stop_http = stop.clone();
    let http = axum::serve(listener, app).with_graceful_shutdown(async move {
        let _ = stop_http.wait_for(|stop| *stop).await;
    });
    let http = tokio::spawn(http.into_future());
    tracing::info!(port = config.port, "history service listening");

    let mut stop_messages = stop;
    let messages = async move {
        let mut wait = Duration::from_secs(1);
        while let Err(error) = store.migrate().await {
            tracing::error!(%error, "could not prepare the database, trying again");
            if !pause(wait, &mut stop_messages).await {
                return;
            }
            wait = (wait * 2).min(Duration::from_secs(30));
        }
        migrated_tx.send_replace(true);
        run(config.rabbit, parser, store, connected_tx, stop_messages).await;
    };
    tokio::pin!(messages);

    let (mut terminate, mut interrupt) = (signal(SignalKind::terminate())?, signal(SignalKind::interrupt())?);
    tokio::select! {
        _ = terminate.recv() => {}
        _ = interrupt.recv() => {}
        // On this task, so a panic in it ends the process: without its consumer the service would look healthy and record nothing.
        () = &mut messages => return Err("the consumer ended unexpectedly".into()),
    }
    tracing::info!("stopping");
    stopping.send_replace(true);
    // Docker kills after 10 seconds; an event that was not committed by then is delivered again.
    let finish = async { (messages.await, http.await) };
    if tokio::time::timeout(Duration::from_secs(8), finish).await.is_err() {
        tracing::warn!("did not finish in time");
    }
    Ok(())
}

fn healthy(port: u16) -> std::io::Result<bool> {
    let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port))?;
    stream.set_read_timeout(Some(Duration::from_secs(3)))?;
    stream.write_all(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")?;
    let mut answer = String::new();
    stream.read_to_string(&mut answer)?;
    Ok(answer.starts_with("HTTP/1.1 200"))
}
