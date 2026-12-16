# Operations

## Health probes

The API has two probes.

- `GET /healthz` answers 200 whenever the process is running. It checks nothing else,
  so a slow database can't make an orchestrator restart a healthy process.
- `GET /readyz` checks every dependency at the same time, each with a two-second
  timeout. It answers 200 when all of them work and 503 when one doesn't, naming it:
  for example `{"postgres": "unreachable"}`.

The reasons are short fixed labels: `unreachable`, `auth failed`, `not ready`,
`timeout` or `error`. The probe never returns an error message, because those can
contain host names or credentials.

Probes that arrive together share one round of checks, and the result is reused for
a second, so a burst of probes can't use up database connections.

## Rotating credentials

To rotate the Qdrant API key, change `RAGFORGE_QDRANT_API_KEY` in `.env` and run
`make down && make up`. The Postgres password is set when the database is first
created, so changing it later also needs an `ALTER USER` statement in Postgres.

## Data

`make down` keeps the data volumes. Deleting them removes every stored vector and
document record, so do it only on purpose.
