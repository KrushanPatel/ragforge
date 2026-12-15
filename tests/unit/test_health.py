"""API skeleton: /healthz liveness and /readyz dependency checks (Task 2b)."""

import asyncio
import socket
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from ragforge.api import Check, DependencyError, create_app, postgres_check, qdrant_check
from ragforge.config import Settings


async def ok() -> None:
    return None


async def down() -> None:
    raise DependencyError("unreachable")


def client(**checks: Check) -> TestClient:
    return TestClient(create_app(checks=checks, check_timeout=0.2))


def test_healthz_is_200_even_when_every_dependency_is_down() -> None:
    response = client(qdrant=down, postgres=down).get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_is_200_when_every_dependency_is_up() -> None:
    response = client(qdrant=ok, postgres=ok).get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"qdrant": "ok", "postgres": "ok"}}


@pytest.mark.parametrize("failing", ["qdrant", "postgres"])
def test_readyz_is_503_and_names_the_failing_dependency(failing: str) -> None:
    checks: dict[str, Check] = {"qdrant": ok, "postgres": ok}
    checks[failing] = down
    response = client(**checks).get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"][failing] == "unreachable"
    assert [name for name, state in body["checks"].items() if state != "ok"] == [failing]


def test_a_check_that_hangs_is_reported_as_a_timeout() -> None:
    async def hangs() -> None:
        await asyncio.sleep(10)

    response = client(qdrant=ok, postgres=hangs).get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"]["postgres"] == "timeout"


def test_an_unexpected_error_is_reported_without_its_message() -> None:
    async def leaks() -> None:
        raise RuntimeError("password=hunter2 at db.internal")

    response = client(qdrant=ok, postgres=leaks).get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"]["postgres"] == "error"
    assert "hunter2" not in response.text


def test_openapi_docs_are_served() -> None:
    c = client(qdrant=ok)
    assert c.get("/docs").status_code == 200
    paths = c.get("/openapi.json").json()["paths"]
    assert {"/healthz", "/readyz"} <= set(paths)


def test_checks_run_concurrently() -> None:
    async def slow() -> None:
        await asyncio.sleep(0.15)

    # Each fits in the 0.2 s timeout alone; run one after the other, they wouldn't.
    response = client(qdrant=slow, postgres=slow).get("/readyz")
    assert response.json()["checks"] == {"qdrant": "ok", "postgres": "ok"}


def counting() -> tuple[Check, list[int]]:
    calls: list[int] = []

    async def check() -> None:
        calls.append(1)
        await asyncio.sleep(0.05)

    return check, calls


def test_readyz_reuses_a_recent_result() -> None:
    check, calls = counting()
    c = TestClient(create_app(checks={"postgres": check}, cache_seconds=60))
    assert c.get("/readyz").status_code == c.get("/readyz").status_code == 200
    assert len(calls) == 1


def test_readyz_checks_again_once_the_result_is_stale() -> None:
    check, calls = counting()
    c = TestClient(create_app(checks={"postgres": check}, cache_seconds=0))
    c.get("/readyz")
    c.get("/readyz")
    assert len(calls) == 2


def test_a_burst_of_concurrent_probes_runs_the_checks_once() -> None:
    check, calls = counting()
    app = create_app(checks={"postgres": check}, cache_seconds=60)

    async def burst() -> list[int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
            responses = await asyncio.gather(*(c.get("/readyz") for _ in range(50)))
        return [r.status_code for r in responses]

    assert asyncio.run(burst()) == [200] * 50
    assert len(calls) == 1  # the 49 that arrived mid-round waited for it and shared it


def test_default_checks_cover_qdrant_and_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.chdir(tmp_path)  # no developer .env
    app = create_app(settings=Settings())
    assert set(app.state.checks) == {"qdrant", "postgres"}


# --- the real checks, without real services ---


def qdrant_settings(api_key: str | None = None) -> Settings:
    key = SecretStr(api_key) if api_key else None
    return Settings(qdrant_url="http://qdrant.test:6333", qdrant_api_key=key)


def run_qdrant(settings: Settings, handler: httpx.MockTransport) -> None:
    asyncio.run(qdrant_check(settings, transport=handler)())


def qdrant_server(readyz: int = 200, collections: int = 200) -> httpx.MockTransport:
    """A fake Qdrant: /readyz is public (as in Qdrant), /collections answers `collections`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(readyz if request.url.path == "/readyz" else collections)

    return httpx.MockTransport(handler)


def test_qdrant_check_passes_and_sends_the_api_key_on_every_call() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    run_qdrant(qdrant_settings("k3y"), httpx.MockTransport(handler))
    assert [str(r.url) for r in seen] == [
        "http://qdrant.test:6333/readyz",
        "http://qdrant.test:6333/collections",
    ]
    assert all(r.headers["api-key"] == "k3y" for r in seen)


@pytest.mark.parametrize("status", [401, 403])
def test_qdrant_check_catches_a_wrong_key_although_readyz_is_public(status: int) -> None:
    with pytest.raises(DependencyError, match="^auth failed$"):
        run_qdrant(qdrant_settings("wrong"), qdrant_server(collections=status))


@pytest.mark.parametrize(("readyz", "collections"), [(503, 200), (200, 500)])
def test_qdrant_check_reports_not_ready(readyz: int, collections: int) -> None:
    with pytest.raises(DependencyError, match="^not ready$"):
        run_qdrant(qdrant_settings(), qdrant_server(readyz, collections))


def test_qdrant_check_reports_a_connection_error_as_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(DependencyError, match="^unreachable$"):
        run_qdrant(qdrant_settings(), httpx.MockTransport(handler))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_postgres_check_reports_a_closed_port_as_unreachable() -> None:
    settings = Settings(
        database_url=f"postgresql://127.0.0.1:{free_port()}/ragforge",
        database_password=SecretStr("hunter2"),
    )
    with pytest.raises(DependencyError, match="^unreachable$"):
        asyncio.run(postgres_check(settings)())


@pytest.mark.parametrize(
    "message",
    [
        'password authentication failed for user "ragforge"',
        "fe_sendauth: no password supplied",
        'no pg_hba.conf entry for host "10.0.0.5", user "ragforge", database "ragforge"',
        'FATAL:  role "ragforge" does not exist',
    ],
)
def test_postgres_check_reports_a_refused_login_as_auth_failed(
    monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    async def refuse(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError(message)

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", refuse)
    with pytest.raises(DependencyError) as raised:
        asyncio.run(postgres_check(Settings())())
    assert str(raised.value) == "auth failed"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
