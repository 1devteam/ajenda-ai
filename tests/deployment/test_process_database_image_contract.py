"""Deployment routing for the existing process-specific database authority."""

from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize(
    ("path", "fallback"),
    [
        ("docker-compose.yml", ".env"),
        ("deploy/compose/docker-compose.prod.yml", ".env.prod"),
    ],
)
def test_process_env_files_are_independently_selectable(path: str, fallback: str) -> None:
    services = yaml.safe_load(Path(path).read_text())["services"]
    for role in ("api", "worker", "assurance", "migrate"):
        assert services[role]["env_file"] == [f"${{AJENDA_{role.upper()}_ENV_FILE:-{fallback}}}"]
        assert services[role].get("environment", {}).get("AJENDA_DATABASE_URL") is None
        if role != "migrate":
            assert services[role]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert "env_file" not in services["db"]


def test_extra_worker_uses_worker_environment() -> None:
    path = Path("deploy/compose/docker-compose.multi-worker.example.yml")
    worker = yaml.safe_load(path.read_text())["services"]["worker-tenant-b"]
    assert worker["env_file"] == ["${AJENDA_WORKER_ENV_FILE:-.env.prod}"]


def test_only_migration_image_packages_privilege_contracts() -> None:
    marker = "COPY deploy/sql /app/deploy/sql"
    migrate = Path("deploy/docker/migrate.Dockerfile").read_text()
    assert marker in migrate.rsplit("FROM python:3.12-slim", 1)[1]
    for path in ("Dockerfile", "deploy/docker/api.Dockerfile", "deploy/docker/worker.Dockerfile"):
        assert marker not in Path(path).read_text()


def test_nested_environment_files_are_excluded_from_image_context() -> None:
    patterns = Path(".dockerignore").read_text().splitlines()
    assert "**/.env" in patterns and "**/.env.*" in patterns
    assert patterns.index("**/.env.*") < patterns.index("!**/.env.example")
