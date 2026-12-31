use std::{
    io::{Read, Write},
    net::{Ipv4Addr, TcpStream},
    process::ExitCode,
    time::Duration,
};

use api_gateway::{
    auth::{MAX_PASSWORD, MIN_PASSWORD, Role, hash_password},
    config::{self, Config},
    http::{App, router},
    server,
    users::{Users, clean_email},
};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    sync::watch,
    time::{sleep, timeout},
};

type Failure = Box<dyn std::error::Error>;

fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let result = match arguments[..] {
        [] => {
            tracing_subscriber::fmt().json().with_max_level(tracing::Level::INFO).init();
            run().inspect_err(|error| tracing::error!(%error, "stopped"))
        }
        ["healthcheck"] => healthy(),
        ["create-user", email, role] => create_user(email, role).inspect_err(|error| eprintln!("{error}")),
        _ => Err("usage: api-gateway [healthcheck | create-user EMAIL admin|viewer]".into())
            .inspect_err(|error: &Failure| eprintln!("{error}")),
    };
    if result.is_ok() { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

fn env(name: &str) -> Option<String> {
    std::env::var(name).ok()
}

#[tokio::main]
async fn run() -> Result<(), Failure> {
    let config = Config::load(&env)?;
    let listener = TcpListener::bind((Ipv4Addr::UNSPECIFIED, config.port)).await?;
    tracing::info!(port = config.port, "gateway listening");
    let users = Users::new(config.database.clone());
    let per_address = config.connections_per_addr;
    let app = router(App::new(config, users.clone()));
    let (stopping, stop) = watch::channel(false);
    let serving = tokio::spawn(server::serve(listener, app, per_address, stop));

    let prepare = async {
        let mut wait = Duration::from_secs(1);
        while let Err(error) = users.prepare().await {
            tracing::error!(%error, "could not prepare the database, trying again");
            sleep(wait).await;
            wait = (wait * 2).min(Duration::from_secs(30));
        }
        std::future::pending::<()>().await;
    };
    let (mut terminate, mut interrupt) = (signal(SignalKind::terminate())?, signal(SignalKind::interrupt())?);
    tokio::select! {
        _ = terminate.recv() => {}
        _ = interrupt.recv() => {}
        () = prepare => {}
    }
    tracing::info!("stopping");
    stopping.send_replace(true);
    // Docker kills after 10 seconds.
    if timeout(Duration::from_secs(8), serving).await.is_err() {
        tracing::warn!("did not finish in time");
    }
    Ok(())
}

/// The password comes on standard input: an argument would show in the list of processes and the shell's history.
#[tokio::main]
async fn create_user(email: &str, role: &str) -> Result<(), Failure> {
    let email = clean_email(email).ok_or("not an email address")?;
    let role = Role::parse(role).ok_or("the role must be admin or viewer")?;
    let mut line = String::new();
    std::io::stdin().read_line(&mut line)?;
    let password = line.trim_end_matches(['\r', '\n']);
    if !(MIN_PASSWORD..=MAX_PASSWORD).contains(&password.chars().count()) {
        return Err(format!("the password, on standard input, must have {MIN_PASSWORD} to {MAX_PASSWORD} characters").into());
    }
    let users = Users::new(config::database(&env)?);
    users.prepare().await?;
    users.save(&email, &hash_password(password)?, role).await?;
    println!("saved");
    Ok(())
}

/// The image has no curl, so the program is its own health check.
fn healthy() -> Result<(), Failure> {
    let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, config::port(&env)?))?;
    stream.set_read_timeout(Some(Duration::from_secs(3)))?;
    stream.write_all(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")?;
    let mut answer = String::new();
    stream.read_to_string(&mut answer)?;
    if answer.starts_with("HTTP/1.1 200") { Ok(()) } else { Err("not healthy".into()) }
}
