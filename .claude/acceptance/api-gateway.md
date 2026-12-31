# Acceptance: api-gateway (Rust)

The one door to the platform on port 5000: login, roles, limits, and forwarding to the services behind it.
"Viewer" and "admin" are the two roles; an admin may do everything a viewer may.

| id | given | when | then | level |
|---|---|---|---|---|
| GW1 | an account | `POST /api/auth/login` with its email (any case) and password | 200 with a token, its lifetime in seconds and the role | integration |
| GW2 | - | login with a wrong password, or an unknown email | the same 401 for both, and a password hash is computed for both, so neither the answer nor its time tells which emails exist | integration |
| GW3 | - | login with a body that is not JSON, lacks a field, has an unknown field or is over 64 KiB | 4xx with a reason, never the value sent | integration |
| GW4 | a valid token | `GET /api/auth/me` | id, email and role | integration |
| GW5 | no token, a changed one, an expired one, one signed with another key, one with another or no algorithm | any path but login and the health checks | 401 and nothing is forwarded | integration |
| GW6 | a viewer | any `/api/vehicles` request (it holds owners) | 403 and nothing is forwarded | integration |
| GW7 | an admin | `GET`, `POST /api/vehicles`; `GET`, `PUT`, `DELETE /api/vehicles/{plate}` | forwarded to the verification service with body and query; its status and body come back; `HEAD` tells the length of `GET` | integration |
| GW8 | a viewer or admin | `GET /api/parking/status`, `/slots`, `/gaps`, `/alerts` | `/summary`, `/slots`, `/gaps`, `/alerts` of the aggregator | integration |
| GW9 | a viewer or admin | `GET /api/history/sessions`, `/sessions/active`, `/alerts`, `/vehicle/{plate}` | `/sessions`, `/sessions/active`, `/alerts`, `/vehicles/{plate}/sessions` of the history service, with the query | integration |
| GW10 | a plate in the path | it holds anything but letters, digits, space, dot, dash and underscore, such as `..%2F` | 400 and nothing is forwarded; a good one is forwarded cleaned (`abc-1234` as `ABC1234`) | integration |
| GW11 | any other path or method | a request with a token | 404 or 405 with a reason; nothing else of a service can be reached | integration |
| GW12 | a forwarded request | it reaches the service | without the token and without other headers of the client than the content type | integration |
| GW13 | a service that is down; one that does not answer; one whose answer is cut off or over 8 MB | a request for it | 502 at once; 504 within `UPSTREAM_TIMEOUT_SEC` (10); 502 with a reason of its own; no address in the answer | integration |
| GW14 | one address | more than `LOGIN_PER_MIN` (10) logins in a minute | 429 with `Retry-After` (rounded up), without computing a hash; requests that hold no readable login do not count | integration |
| GW15 | one account | more than `REQUESTS_PER_MIN` (300) requests in a minute | 429 with `Retry-After`; other accounts go on | integration |
| GW16 | a client that sends its headers or its body too slowly | - | it is disconnected or refused within 15 seconds, and others are served meanwhile. One address gets at most `CONNECTIONS_PER_ADDR` (64) connections, and leaving early does not run more than two password hashes at once | integration |
| GW17 | `JWT_SECRET` missing, under 32 characters or a well-known example | start | it stops with a reason that does not show the value | integration |
| GW18 | - | `api-gateway create-user EMAIL ROLE`, password on standard input | the account exists with an argon2id hash; for an existing email the password and role are replaced; under 12 or over 128 characters, a bad email or role is refused | integration |
| GW19 | any request, login or error | it is logged | no password, token, email, plate or path; only method, route, status and account id | integration |
| GW20 | the database is missing | `GET /healthz`, `GET /readyz`, login | 200; 503; 503 | integration |
| GW21 | a database where the history service has run, or made by `init.sql` | the gateway starts, twice; then the history service starts again | both work: the gateway keeps no migration table | integration |
| GW22 | the compose file | - | the gateway's port is published on 127.0.0.1 only, until it is served over HTTPS | integration |
| GW23 | a forwarded request in progress | the gateway is told to stop | the request still gets its answer, then the gateway ends with success | integration |
| GW24 | the compose file | `TOKEN_TTL_SEC`, `LOGIN_PER_MIN`, `REQUESTS_PER_MIN`, `CONNECTIONS_PER_ADDR` or `UPSTREAM_TIMEOUT_SEC` is set in `.env` | the gateway gets it; otherwise its default | integration |
