"""Verify fresh proof setup routes credentials without creating schema authority."""

from __future__ import annotations

import importlib.util
import json
import stat
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

SOURCE = Path("deploy/scripts/prepare-live-proof.py")
SPEC = importlib.util.spec_from_file_location("prepare_live_proof", SOURCE)
assert SPEC is not None and SPEC.loader is not None
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)
PROJECT = "ajenda-ci-test-123"


def render(project, interpolation, services):
    return {
        "name": project,
        "networks": {"default": {"name": f"{project}_default"}},
        "volumes": {"postgres_data": {"name": f"{project}_postgres_data"}},
        "services": {
            **{name: {"environment": dict(values)} for name, values in services.items()},
            "db": {
                "networks": {"default": None},
                "environment": {
                    "POSTGRES_USER": "ajenda",
                    "POSTGRES_DB": "ajenda",
                    "POSTGRES_PASSWORD": interpolation["POSTGRES_PASSWORD"],
                },
                "volumes": [{"type": "volume", "source": "postgres_data", "target": "/var/lib/postgresql/data"}],
            },
            "frontend": {},
        },
    }


def make_env(tmp_path, monkeypatch):
    monkeypatch.setattr(prepare.tempfile, "tempdir", str(tmp_path))
    return prepare.create_environment(tmp_path / ".env.prod")


def test_private_process_environment_partition(tmp_path, monkeypatch):
    interpolation, services, provisioning = make_env(tmp_path, monkeypatch)
    assert set(interpolation) == {"POSTGRES_PASSWORD", *(f"AJENDA_{s.upper()}_ENV_FILE" for s in prepare.ROLES)}
    assert stat.S_IMODE((tmp_path / ".env.prod").stat().st_mode) == 0o600
    passwords = set()
    for service, role in prepare.ROLES.items():
        values = services[service]
        url = urlsplit(values["AJENDA_DATABASE_URL"])
        assert url.username == f"ajenda_{role}" and url.hostname == "db"
        assert url.password == provisioning[f"AJENDA_{role.upper()}_PASSWORD"]
        passwords.add(url.password)
        assert values["AJENDA_REQUIRE_PROCESS_DATABASE_ROLES"] == "true"
        assert values["AJENDA_ENV"] == "staging"
        assert not (set(values) & set(provisioning))
        assert interpolation["POSTGRES_PASSWORD"] not in str(values)
        path = Path(interpolation[f"AJENDA_{service.upper()}_ENV_FILE"])
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert dict(line.split("=", 1) for line in path.read_text().splitlines()) == values
    assert len(passwords) == 4 and interpolation["POSTGRES_PASSWORD"] not in passwords
    for key in ("AJENDA_WEBHOOK_SECRET_ENCRYPTION_KEY", "AJENDA_RUNTIME_SECRET_ENCRYPTION_KEY"):
        assert services["api"][key] == services["worker"][key]
        assert key not in services["migrate"] and key not in services["assurance"]
    prepare.validate_rendered(render(PROJECT, interpolation, services), PROJECT, interpolation, services)


@pytest.mark.parametrize(
    "mutation",
    [
        "project",
        "password",
        "volume",
        "external",
        "mount",
        "shared",
        "bootstrap",
        "frontend",
        "network",
        "published-port",
    ],
)
def test_rendered_credential_and_database_mismatches_fail_closed(tmp_path, monkeypatch, mutation):
    interpolation, services, _ = make_env(tmp_path, monkeypatch)
    config = render(PROJECT, interpolation, services)
    if mutation == "project":
        config["name"] = "operational"
    elif mutation == "password":
        config["services"]["db"]["environment"]["POSTGRES_PASSWORD"] = "wrong"
    elif mutation == "volume":
        config["volumes"]["postgres_data"]["name"] = "operational_data"
    elif mutation == "external":
        config["volumes"]["postgres_data"]["external"] = True
    elif mutation == "mount":
        config["services"]["db"]["volumes"][0]["source"] = "other"
    elif mutation == "shared":
        config["services"]["worker"]["environment"]["AJENDA_DATABASE_URL"] = services["api"]["AJENDA_DATABASE_URL"]
    elif mutation == "bootstrap":
        config["services"]["api"]["environment"]["POSTGRES_PASSWORD"] = interpolation["POSTGRES_PASSWORD"]
    elif mutation == "frontend":
        config["services"]["frontend"]["environment"] = {"AJENDA_DATABASE_URL": services["api"]["AJENDA_DATABASE_URL"]}
    elif mutation == "network":
        config["networks"]["default"]["external"] = True
    elif mutation == "published-port":
        config["services"]["db"]["ports"] = [{"target": 5432}]
    with pytest.raises(RuntimeError):
        prepare.validate_rendered(config, PROJECT, interpolation, services)


@pytest.mark.parametrize(
    "conflict", ["name", "file", "container", "volume", "network", "named-volume", "named-network"]
)
def test_refuses_existing_or_nonproof_target(tmp_path, monkeypatch, conflict):
    path = tmp_path / ".env.prod"
    project = "operational" if conflict == "name" else PROJECT
    if conflict == "file":
        path.write_text("do not change")
    seen = []

    def fake_run(cmd, env, *, capture=False):
        seen.append(cmd)
        if conflict == "container" and cmd[1] == "ps":
            return "existing"
        if conflict == "volume" and cmd[1] == "volume" and "--filter" in cmd:
            return "existing"
        if conflict == "network" and cmd[1] == "network" and "--filter" in cmd:
            return "existing"
        if conflict == "named-volume" and cmd[1] == "volume" and "--filter" not in cmd:
            return PROJECT + "_postgres_data\n"
        if conflict == "named-network" and cmd[1] == "network" and "--format" in cmd:
            return PROJECT + "_default\n"
        return ""

    monkeypatch.setattr(prepare, "run", fake_run)
    with pytest.raises((ValueError, RuntimeError)):
        prepare.prepare(project, path)
    assert all("compose" not in cmd for cmd in seen)
    if conflict == "file":
        assert path.read_text() == "do not change"
    else:
        assert not path.exists()


def test_provisioner_is_called_only_after_render_and_database_readiness(tmp_path, monkeypatch):
    interpolation, services, provisioning = make_env(tmp_path, monkeypatch)
    path = tmp_path / ".env.prod"
    path.unlink()
    monkeypatch.setattr(prepare, "create_environment", lambda _: (interpolation, services, provisioning))
    monkeypatch.setenv("AJENDA_DATABASE_URL", "operational-secret")
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:2375")
    seen = []

    def fake_run(cmd, env, *, capture=False):
        seen.append((cmd, dict(env), capture))
        if "config" in cmd:
            return json.dumps(render(PROJECT, interpolation, services))
        return ""

    monkeypatch.setattr(prepare, "run", fake_run)
    prepare.prepare(PROJECT, path)
    operations = [
        next(c for c in ("config", "build", "up", "run") if c in cmd) for cmd, _, _ in seen if "compose" in cmd
    ]
    assert operations == ["config", "build", "up", "run"]
    for cmd, env, capture in seen:
        assert env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
        assert "AJENDA_DATABASE_URL" not in env
        if "run" in cmd:
            assert capture and cmd[-1] == "/app/deploy/scripts/provision-database-roles.py"
            assert all(env[key] == value for key, value in provisioning.items())
            assert not any(value in cmd for value in provisioning.values())
        else:
            assert not (set(env) & set(provisioning))


def test_failed_provisioner_is_not_reported_as_success(tmp_path, monkeypatch, capsys):
    interpolation, services, provisioning = make_env(tmp_path, monkeypatch)
    path = tmp_path / ".env.prod"
    path.unlink()
    monkeypatch.setattr(prepare, "create_environment", lambda _: (interpolation, services, provisioning))

    def fake_run(cmd, env, *, capture=False):
        if "config" in cmd:
            return json.dumps(render(PROJECT, interpolation, services))
        if "run" in cmd:
            raise RuntimeError("provisioning failed")
        return ""

    monkeypatch.setattr(prepare, "run", fake_run)
    with pytest.raises(RuntimeError, match="provisioning failed"):
        prepare.prepare(PROJECT, path, build=False)
    assert "established restricted identities" not in capsys.readouterr().out


@pytest.mark.parametrize("workflow_name", ["ci", "live-runtime-proof", "premerge-live-runtime-proof"])
def test_all_live_workflow_consumers_route_through_preparation(workflow_name):
    jobs = yaml.safe_load(Path(f".github/workflows/{workflow_name}.yml").read_text())["jobs"]
    job = jobs["live-runtime-proof"]
    assert job["env"]["AJENDA_PROOF_COMPOSE_PROJECT_NAME"].startswith("ajenda-ci-")
    commands = [step.get("run", "") for step in job["steps"]]
    prep = commands.index("python deploy/scripts/prepare-live-proof.py")
    proof = commands.index("bash deploy/scripts/live-runtime-proof.sh")
    assert prep < proof
    assert all("postgresql+psycopg://ajenda:" not in command for command in commands)
    assert any('[[ -f "$AJENDA_PROOF_COMPOSE_ENV_FILE" ]]' in command for command in commands[proof + 1 :])
