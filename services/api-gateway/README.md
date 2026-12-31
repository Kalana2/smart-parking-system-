# API Gateway (port 5000, Rust)

The **one door** to the platform: it checks who is asking and what they may do, then passes the request to the service that
answers it. The services behind it have no login of their own.

## First use

1. Put a signing key in `.env` under the name `JWT_SECRET`: the output of `openssl rand -hex 32`. The gateway refuses to start
   without one, with a short one, or with the example value.
2. Start it: `docker compose up -d --build api-gateway`.
3. Make an account. The command waits for the password (12 to 128 characters) on standard input, so that it does not end up in
   the shell's history or the list of processes:

```bash
docker compose run --rm -T --no-deps api-gateway api-gateway create-user you@example.org admin
```

Running `create-user` again for the same email replaces its password and role. There is no default account.

## API

| Method | Path | For | Goes to |
|---|---|---|---|
| `POST` | `/api/auth/login` | anyone | takes `email` and `password`, gives `{ token, token_type, expires_in, role }` |
| `GET` | `/api/auth/me` | signed in | `{ id, email, role }` |
| `GET` `POST` | `/api/vehicles` | admin | verification `/vehicles` |
| `GET` `PUT` `DELETE` | `/api/vehicles/{plate}` | admin | verification `/vehicles/{plate}` |
| `GET` | `/api/parking/status`, `/slots`, `/gaps`, `/alerts` | signed in | aggregator `/summary`, `/slots`, `/gaps`, `/alerts` |
| `GET` | `/api/history/sessions`, `/sessions/active`, `/alerts` | signed in | history, same names |
| `GET` | `/api/history/vehicle/{plate}` | signed in | history `/vehicles/{plate}/sessions` |
| `GET` | `/healthz`, `/readyz` | anyone | `/readyz` is 503 without the database |

Send the token in the `Authorization` header, after the word `Bearer`. Queries, bodies, statuses and answers are those of the
service behind the path; see its README. The gateway's own errors are `{ "error": reason }`: 401 not signed in, 403 not allowed,
429 too often (with `Retry-After`), 502 a service is down or its answer was cut off or over 8 MB, 504 it did not answer in time.

**Roles:** a `viewer` reads the lot and its history, plates included. An `admin` also manages registered vehicles, which hold
their owners.

## How it behaves

- **Passwords** are stored as argon2id hashes. A wrong password and an unknown email get the same answer after the same work.
- **Tokens** are JWTs signed with HMAC-SHA256. Exactly one header is accepted, so a token cannot choose how it is checked.
- **Only listed paths exist.** A plate is reduced to its letters and digits before it goes into a path. The token, cookies and
  other headers of the client are not passed on, only the content type.
- **Limits:** `LOGIN_PER_MIN` (10) per address, `REQUESTS_PER_MIN` (300) per account, bodies of 64 KB, 10 seconds to send the
  headers, 15 for a whole request, 5 minutes per connection, 512 connections and at most `CONNECTIONS_PER_ADDR` (64) of them
  from one address. Two passwords are checked at a time.
- **Logs** are JSON lines with method, route, status and account id; never a path, plate, email, password or token.

## Limits

- **No HTTPS.** Passwords, tokens and plates cross this port unencrypted, so compose publishes it on localhost only. Put a
  proxy with a certificate in front before other machines may use it.
- A removed account, a changed role or a new password counts only when the old token expires, after at most `TOKEN_TTL_SEC`
  (1 hour). `/api/auth/me`
  notices a removed account at once. After a stolen password, a new signing key ends every login at once.
- Behind Docker's port forwarding or a proxy all clients can have the same address, and then share the
  login and connection limits: such a proxy must limit its own clients. There is no
  lock per account, because that would let anyone lock an admin out.
- The counters are in memory: they start over with the gateway, and two copies would each count on their own.
- Not here yet: live updates (WebSocket), the slot service's map page, and rules for a dashboard on another address (CORS).

- The services behind it can still be reached without a login from this computer itself (`127.0.0.1:3001` to `3003`), and share
  one database account, so whoever holds that can also write accounts.

## Database

It owns the `users` table and creates it at start if it is missing. It does **not** use sqlx's migrations: their bookkeeping
table is already used by the history service in the same database, and each would refuse to start over the other's entries.

## Settings

Read once at start; a bad value stops the gateway with a reason. In compose the port is `API_PORT`; the limits and `TOKEN_TTL_SEC` are read
from `.env` under the names below.

| Name | Default |
|---|---|
| `PORT` | 5000 |
| `JWT_SECRET` | none: required, at least 32 characters |
| `TOKEN_TTL_SEC` | 3600 (60 to 86400) |
| `LOGIN_PER_MIN`, `REQUESTS_PER_MIN` | 10, 300 |
| `CONNECTIONS_PER_ADDR` | 64 (1 to 512) |
| `UPSTREAM_TIMEOUT_SEC` | 10 (1 to 12) |
| `VERIFICATION_ADDR`, `AGGREGATOR_ADDR`, `HISTORY_ADDR` | the compose names and ports, as `host:port` |
| `POSTGRES_HOST`, `_PORT`, `_DB`, `_USER`, `_PASSWORD` | as the other services |

## Tests

`cargo test`. Those that need Postgres print SKIPPED unless `TEST_DATABASE_URL` is set, as for the history service. The services
behind the gateway are played by a stand-in.
