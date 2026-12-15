---
name: qdrant-up
description: Start the local service stack (Qdrant + Postgres via `make up`) for ragforge development and confirm Qdrant is reachable on localhost:6333.
disable-model-invocation: true
---

Qdrant now runs from `docker-compose.yml` (profile `core`), alongside Postgres. Start the stack and wait until both services are healthy:

```bash
make up
```

Qdrant requires its API key on every request, so send it: `curl -sf -H "api-key: $RAGFORGE_QDRANT_API_KEY" http://localhost:6333/collections`.

Report the existing collections.

- **Credentials not set:** if `make up` fails because `RAGFORGE_QDRANT_API_KEY` or `RAGFORGE_DATABASE_PASSWORD` is missing, tell the user to set them in `.env` (see `.env.example`), then stop. Don't invent them: Postgres keeps the first password it starts with.
- **Port already in use:** if it fails with "port is already allocated" or "address already in use" on 6333, 6334 or 5432, tell the user and stop. Don't kill other processes. Likely holders are a Postgres installed on the host (5432), or the older standalone `qdrant` container from before docker-compose (6333). Name the holder to the user, and stop it only if they agree.
- **Old collections missing:** the standalone container stored its data in the `qdrant_data` volume. Compose uses `ragforge_qdrant_data`, so the old collections don't appear. The old volume is left untouched: re-index, or ask the user before copying it over.

Never delete the volumes (`docker compose down -v`, or `docker volume rm`) unless the user explicitly asks.
