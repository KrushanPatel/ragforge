"""docker-compose.yml: the local service stack for `make up` (Task 2a).

These read the file as data, so they need no Docker. `make up` proves it runs.
"""

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

REPO = Path(__file__).parent.parent.parent
COMPOSE = REPO / "docker-compose.yml"


@pytest.fixture(scope="module")
def services() -> dict[str, Any]:
    services: dict[str, Any] = yaml.safe_load(COMPOSE.read_text())["services"]
    return services


def test_core_profile_is_qdrant_and_postgres(services: dict[str, Any]) -> None:
    core = {name for name, svc in services.items() if "core" in svc.get("profiles", [])}

    assert core == {"qdrant", "postgres"}


def test_every_service_has_a_healthcheck(services: dict[str, Any]) -> None:
    # `make up` uses `--wait`, which relies on these to report "healthy".
    for name, svc in services.items():
        assert svc.get("healthcheck", {}).get("test"), name


def test_ports_are_published_on_localhost_only(services: dict[str, Any]) -> None:
    for name, svc in services.items():
        for port in svc.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), (name, port)


def test_images_are_pinned_to_a_version(services: dict[str, Any]) -> None:
    for name, svc in services.items():
        image = svc["image"]
        assert ":" in image and not image.endswith(":latest"), (name, image)


@pytest.mark.parametrize(
    ("service", "target"),
    [
        ("qdrant", "/qdrant/storage"),
        # postgres:18 keeps data under /var/lib/postgresql/18/...: mounting the old
        # /var/lib/postgresql/data path would stop it starting or lose the data.
        ("postgres", "/var/lib/postgresql"),
    ],
)
def test_data_lives_in_named_volumes(services: dict[str, Any], service: str, target: str) -> None:
    named = set(yaml.safe_load(COMPOSE.read_text()).get("volumes") or {})
    mounts = [str(v).split(":") for v in services[service].get("volumes", [])]

    assert any(src in named and dst == target for src, dst, *_ in mounts), mounts


def test_qdrant_requires_an_api_key_and_blocks_browser_reads(services: dict[str, Any]) -> None:
    env = services["qdrant"]["environment"]

    assert env["QDRANT__SERVICE__API_KEY"].startswith("${RAGFORGE_QDRANT_API_KEY:?")
    assert env["QDRANT__SERVICE__ENABLE_CORS"] == "false"


def _host_port(service: dict[str, Any], container_port: int) -> int:
    for port in service["ports"]:
        _, host, container = str(port).split(":")
        if int(container) == container_port:
            return int(host)
    raise AssertionError(f"container port {container_port} not published")


def test_compose_matches_the_service_settings_in_base_yaml(services: dict[str, Any]) -> None:
    """Ports, user and database are written out in compose; they must agree with config."""
    base = yaml.safe_load((REPO / "configs" / "base.yaml").read_text())
    qdrant = urlsplit(base["qdrant_url"])
    database = urlsplit(base["database_url"])
    db_name = database.path.lstrip("/")
    pg_env = services["postgres"]["environment"]

    assert _host_port(services["qdrant"], 6333) == qdrant.port
    assert _host_port(services["postgres"], 5432) == database.port
    assert pg_env["POSTGRES_USER"] == base["database_user"]
    assert pg_env["POSTGRES_DB"] == db_name
    assert f"-U {base['database_user']} -d {db_name}" in str(
        services["postgres"]["healthcheck"]["test"]
    )


def test_postgres_password_comes_from_the_environment(services: dict[str, Any]) -> None:
    env = services["postgres"]["environment"]

    assert env["POSTGRES_PASSWORD"].startswith("${RAGFORGE_DATABASE_PASSWORD:?")
