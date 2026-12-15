"""The query service's FastAPI app. For now: liveness and readiness probes (Task 2b).

``/healthz`` says the process is up and touches nothing else. ``/readyz`` runs every
dependency check at once, each with a timeout, and answers 503 naming any that failed.
A failure is reported as a short reason (``unreachable``, ``auth failed``, ``not ready``,
``timeout`` or ``error``), never as the exception text, which can hold hosts or secrets.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine, Mapping
from typing import Any

import httpx
import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ragforge.config import Settings

log = logging.getLogger(__name__)

Check = Callable[[], Coroutine[Any, Any, None]]
"""An async readiness check: returns when the dependency is usable, raises otherwise."""

CHECK_TIMEOUT = 2.0  # seconds, per check; probes must answer fast
# /readyz reuses one round of checks for this long, and concurrent calls share a round,
# so a burst of probes opens at most one database connection per interval.
CHECK_CACHE_SECONDS = 1.0
# libpq's messages for a login refused (as opposed to a server not reached).
# SQLSTATE isn't set on connect errors (there is no result yet), so match the text.
PG_AUTH_MARKERS = (
    "authentication failed",
    "no password supplied",
    "pg_hba.conf",
    'role "',
)


class DependencyError(Exception):
    """A dependency is not usable. The message is a short, safe reason."""


def qdrant_check(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> Check:
    """Ask Qdrant's own /readyz, then list collections to prove the API key works.

    Qdrant serves /readyz without auth, so it alone can't catch a wrong key.
    """
    base = settings.qdrant_url.rstrip("/")
    key = settings.qdrant_api_key
    headers = {"api-key": key.get_secret_value()} if key else {}

    async def check() -> None:
        try:
            async with httpx.AsyncClient(base_url=base, headers=headers, transport=transport) as c:
                ready = await c.get("/readyz")
                if ready.status_code != 200:
                    raise DependencyError("not ready")
                authed = await c.get("/collections")
        except httpx.TransportError:
            raise DependencyError("unreachable") from None
        if authed.status_code in (401, 403):
            raise DependencyError("auth failed")
        if authed.status_code != 200:
            raise DependencyError("not ready")

    return check


def postgres_check(settings: Settings) -> Check:
    """Connect to Postgres and run ``SELECT 1``."""
    password = settings.database_password

    async def check() -> None:
        try:
            conn = await psycopg.AsyncConnection.connect(
                settings.database_url,
                user=settings.database_user,
                password=password.get_secret_value() if password else None,
                connect_timeout=max(1, int(CHECK_TIMEOUT)),
            )
            async with conn:
                await conn.execute("SELECT 1")
        except psycopg.OperationalError as e:
            # The message is only matched, never returned: it can name hosts and users.
            if any(marker in str(e) for marker in PG_AUTH_MARKERS):
                raise DependencyError("auth failed") from None
            raise DependencyError("unreachable") from None

    return check


def default_checks(settings: Settings) -> dict[str, Check]:
    return {"qdrant": qdrant_check(settings), "postgres": postgres_check(settings)}


async def _run(name: str, check: Check, timeout: float) -> str:
    try:
        await asyncio.wait_for(check(), timeout)
    except TimeoutError:
        reason = "timeout"
    except DependencyError as e:
        reason = str(e)
    except Exception as e:  # a check bug or an unexpected library error
        log.warning("readiness check %s raised %s", name, type(e).__name__)
        return "error"
    else:
        return "ok"
    log.warning("readiness check %s failed: %s", name, reason)
    return reason


def create_app(
    settings: Settings | None = None,
    checks: Mapping[str, Check] | None = None,
    check_timeout: float = CHECK_TIMEOUT,
    cache_seconds: float = CHECK_CACHE_SECONDS,
) -> FastAPI:
    """Build the app. Without ``checks``, check the services named in ``settings``
    (loaded with ``Settings.load()`` when not given)."""
    if checks is None:
        checks = default_checks(settings or Settings.load())
    app = FastAPI(title="ragforge", summary="Retrieval-augmented question answering")
    app.state.checks = checks = dict(checks)
    lock = asyncio.Lock()
    last: tuple[float, dict[str, str]] | None = None

    async def check_all() -> dict[str, str]:
        nonlocal last
        async with lock:  # callers that arrive mid-round wait for it and share it
            now = time.monotonic()
            if last is None or now - last[0] >= cache_seconds:
                names = list(checks)
                results = await asyncio.gather(
                    *(_run(name, checks[name], check_timeout) for name in names)
                )
                last = (time.monotonic(), dict(zip(names, results, strict=True)))
            return last[1]

    @app.get("/healthz", tags=["probes"])
    async def healthz() -> dict[str, str]:
        """Liveness: the process is up. Checks no dependency."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["probes"], responses={503: {"description": "A dependency is down"}})
    async def readyz() -> JSONResponse:
        """Readiness: every dependency answered. 503 names the ones that didn't.

        Results are reused for about a second, so a burst of probes can't exhaust
        database connections.
        """
        states = await check_all()
        ready = all(state == "ok" for state in states.values())
        body: dict[str, Any] = {"status": "ok" if ready else "unavailable", "checks": states}
        return JSONResponse(body, status_code=200 if ready else 503)

    return app
