#!/usr/bin/env python3
"""Prepare a fresh CI Compose proof using the existing PostgreSQL provisioner.

This is proof-environment setup, not an operational database provisioning path.
The caller must use a fresh ajenda-ci-* project and a nonexistent env file.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROLES = {"api": "api", "worker": "worker", "assurance": "assurance", "migrate": "migrator"}
PROJECT_PATTERN = re.compile(r"ajenda-ci-[a-z0-9-]+")
ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy/compose/docker-compose.prod.yml"


def run(command: Sequence[str], env: Mapping[str, str], *, capture: bool = False) -> str:
    """Do not expose rendered configuration or provisioner error SQL in logs."""
    result = subprocess.run(command, env=dict(env), cwd=ROOT, text=True,
                            capture_output=capture, check=False)
    if result.returncode:
        raise RuntimeError(f"Proof Docker command failed (exit {result.returncode}); inspect isolated project")
    return result.stdout if capture else ""


def private_write(path: Path, values: Mapping[str, str]) -> None:
    """Never overwrite an existing configuration or follow a final symlink."""
    if any("\n" in v or "\r" in v for v in values.values()):
        raise ValueError("Multiline environment values are not supported")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        for key, value in values.items():
            stream.write(f"{key}={value}\n")


def create_environment(env_file: Path) -> tuple[dict[str, str], dict[str, dict[str, str]], dict[str, str]]:
    """Write private interpolation and process files; keep the provisioning payload in memory."""
    if env_file.exists() or env_file.is_symlink() or not env_file.parent.is_dir():
        raise RuntimeError("Proof interpolation file must be new in an existing directory")
    secret_dir = Path(tempfile.mkdtemp(prefix="ajenda-ci-env-"))
    passwords = {role: secrets.token_hex(32) for role in ROLES.values()}
    bootstrap = secrets.token_hex(32)
    common = {
        "AJENDA_ENV": "staging", "AJENDA_REQUIRE_PROCESS_DATABASE_ROLES": "true",
        "AJENDA_DB_POOL_SIZE": "10", "AJENDA_DB_MAX_OVERFLOW": "20",
        "AJENDA_DB_POOL_TIMEOUT": "30", "AJENDA_DB_POOL_RECYCLE": "1800",
        "AJENDA_QUEUE_ADAPTER": "redis", "AJENDA_QUEUE_URL": "redis://redis:6379/0",
        "AJENDA_LOG_LEVEL": "INFO", "AJENDA_LOG_JSON": "false",
        "AJENDA_APP_NAME": "Ajenda AI Live Runtime Proof", "AJENDA_HOST": "0.0.0.0",
        "AJENDA_PORT": "8000", "AJENDA_OIDC_ISSUER": "http://localhost:8080/realms/ajenda",
        "AJENDA_OIDC_AUDIENCE": "ajenda-api",
        "AJENDA_OIDC_JWKS_URI": "http://localhost:8080/realms/ajenda/protocol/openid-connect/certs",
        "AJENDA_SIGNUP_EXPOSE_VERIFICATION_TOKEN": "true", "AJENDA_EMAIL_PROVIDER": "logging",
        "AJENDA_WORKER_TENANT_MODE": "multi", "AJENDA_WORKER_TENANT_ID": str(uuid.uuid4()),
        "AJENDA_RATE_LIMIT_REQUESTS": "10000", "AJENDA_RATE_LIMIT_WINDOW_SECONDS": "60",
        "AJENDA_REDACT_KEYS": "password,secret,token,api_key,authorization,cookie,set-cookie",
    }
    encryption = {name: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii") for name in (
        "AJENDA_WEBHOOK_SECRET_ENCRYPTION_KEY", "AJENDA_RUNTIME_SECRET_ENCRYPTION_KEY")}
    interpolation = {"POSTGRES_PASSWORD": bootstrap}
    services: dict[str, dict[str, str]] = {}
    for service, role in ROLES.items():
        values = {**common, "AJENDA_DATABASE_URL": f"postgresql+psycopg://ajenda_{role}:{passwords[role]}@db:5432/ajenda"}
        if service == "api":
            values.update(
                {
                    "AJENDA_PASSWORD_LOGIN_ENABLED": "true",
                    "AJENDA_SESSION_SIGNING_SECRET": secrets.token_urlsafe(48),
                }
            )
        if service in ("api", "worker"):
            values.update(encryption)
        path = secret_dir / f".env.{service}"
        private_write(path, values)
        interpolation[f"AJENDA_{service.upper()}_ENV_FILE"] = str(path)
        services[service] = values
    private_write(env_file, interpolation)
    provisioning = {f"AJENDA_{role.upper()}_PASSWORD": password for role, password in passwords.items()}
    provisioning["AJENDA_PROVISIONING_DATABASE_URL"] = f"postgresql+psycopg://ajenda:{bootstrap}@db:5432/ajenda"
    return interpolation, services, provisioning


def validate_rendered(config: dict[str, Any], project: str, interpolation: Mapping[str, str],
                      expected: Mapping[str, Mapping[str, str]]) -> None:
    """Check the actual Compose environment boundary before any database mutation."""
    if config.get("name") != project:
        raise RuntimeError("Unexpected Compose project")
    services = config["services"]
    db = services["db"]
    if db.get("ports") or db.get("network_mode") or set(db.get("networks", {})) != {"default"}:
        raise RuntimeError("Unexpected proof database network or published port")
    network = config.get("networks", {}).get("default", {})
    if network.get("name") != f"{project}_default" or network.get("external"):
        raise RuntimeError("Unexpected proof network")
    db_env = db["environment"]
    if (db_env.get("POSTGRES_USER"), db_env.get("POSTGRES_DB"), db_env.get("POSTGRES_PASSWORD")) != (
        "ajenda", "ajenda", interpolation["POSTGRES_PASSWORD"]
    ):
        raise RuntimeError("Unexpected proof database target")
    volumes = config.get("volumes", {})
    volume = volumes.get("postgres_data", {})
    if (volume.get("name") != f"{project}_postgres_data" or volume.get("external")
            or volume.get("driver_opts") or volume.get("driver", "local") != "local"):
        raise RuntimeError("Unexpected proof database volume")
    mounts = db.get("volumes", [])
    if len(mounts) != 1 or mounts[0].get("type") != "volume" or mounts[0].get("source") != "postgres_data" or mounts[0].get("target") != "/var/lib/postgresql/data":
        raise RuntimeError("Unexpected proof database mount")
    for service, values in expected.items():
        actual = services[service].get("environment", {})
        if any(actual.get(key) != value for key, value in values.items()):
            raise RuntimeError(f"Unexpected rendered settings for {service}")
        extras = set(actual) - set(values) - ({"AJENDA_ASSURANCE_INTERVAL_SECONDS"} if service == "assurance" else set())
        if extras:
            raise RuntimeError(f"Unexpected extra environment for {service}")
    for name, service in services.items():
        if name in expected or name == "db":
            continue
        environment = service.get("environment", {})
        if set(environment) & ({"POSTGRES_PASSWORD", "AJENDA_DATABASE_URL", "AJENDA_VECTOR_DATABASE_URL", "AJENDA_PROVISIONING_DATABASE_URL"} | {f"AJENDA_{r.upper()}_PASSWORD" for r in ROLES.values()}):
            raise RuntimeError(f"Unexpected database credential consumer: {name}")


def prepare(project: str, env_file: Path, *, compose_files: Sequence[Path] = (COMPOSE,), build: bool = True) -> None:
    """Generate credentials, verify an unused local project, and invoke the existing owner."""
    if not PROJECT_PATTERN.fullmatch(project):
        raise ValueError("Fresh proof requires an ajenda-ci-* project name")
    env_file = env_file.absolute()
    if env_file.exists() or env_file.is_symlink():
        raise RuntimeError("Refusing to overwrite proof interpolation file")
    # Avoid inherited application/Compose settings or a remote Docker context.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG") if key in os.environ}
    env["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    docker = ["docker"]
    label = f"label=com.docker.compose.project={project}"
    for args in (["ps", "-aq"], ["volume", "ls", "-q"], ["network", "ls", "-q"]):
        if run([*docker, *args, "--filter", label], env, capture=True).strip():
            raise RuntimeError("Proof project already has Docker resources")
    if f"{project}_postgres_data" in run([*docker, "volume", "ls", "-q"], env, capture=True).splitlines():
        raise RuntimeError("Proof volume already exists")
    if f"{project}_default" in run([*docker, "network", "ls", "--format", "{{.Name}}"], env, capture=True).splitlines():
        raise RuntimeError("Proof network already exists")
    interpolation, services, provisioning = create_environment(env_file)
    command = [*docker, "compose", "-p", project, "--env-file", str(env_file)]
    for path in compose_files:
        command.extend(("-f", str(path.absolute())))
    config = json.loads(run([*command, "config", "--format", "json"], env, capture=True))
    validate_rendered(config, project, interpolation, services)
    print("PASS: fresh project and four independent rendered process environments", flush=True)
    if build:
        run([*command, "build", "migrate"], env)
    run([*command, "up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "db"], env)
    flags = [flag for key in provisioning for flag in ("-e", key)]
    # Only the disposable provisioning invocation receives bootstrap and other role passwords.
    run([*command, "run", "--rm", "--no-deps", "-T", *flags, "--entrypoint", "python", "migrate",
         "/app/deploy/scripts/provision-database-roles.py"], {**env, **provisioning}, capture=True)
    print("PASS: existing database provisioning owner established restricted identities", flush=True)


def main() -> None:
    prepare(os.environ["AJENDA_PROOF_COMPOSE_PROJECT_NAME"], Path(os.environ["AJENDA_PROOF_COMPOSE_ENV_FILE"]))


if __name__ == "__main__":
    main()
