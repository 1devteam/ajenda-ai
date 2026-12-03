"""Isolated evidence witness for Ajenda's recovery-0050 to later-main role transition.

This is audit-only. It never connects to an operational database, modifies
an application runtime, or asserts production migration readiness.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RECOVERY_HEAD = "0050_runtime_queue_dispatches"
LATER_HEAD = "0064_force_audit_event_rls"
OUTPUT_DIR = Path("artifacts/phase-i")


def _migration_graph(directory: Path) -> dict[str, dict[str, Any]]:
    """Read complete revision declarations using Python AST, without imports."""
    graph: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        module = ast.parse(source, filename=str(path))
        assignments: dict[str, Any] = {}
        for node in module.body:
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                    assignments[target.id] = ast.literal_eval(node.value)
        revision = assignments.get("revision")
        parent = assignments.get("down_revision")
        if not isinstance(revision, str) or revision in graph:
            raise AssertionError(f"duplicate or missing revision in {path}")
        if parent is not None and not (
            isinstance(parent, str)
            or (isinstance(parent, tuple) and all(isinstance(item, str) for item in parent))
        ):
            raise AssertionError(f"invalid parent declaration in {path}")
        parents = [] if parent is None else list(parent) if isinstance(parent, tuple) else [parent]
        graph[revision] = {"path": path.name, "parents": parents}
    missing = sorted({p for v in graph.values() for p in v["parents"] if p not in graph})
    if missing:
        raise AssertionError(f"unresolved migration parents: {missing}")
    return graph


def inspect_graph() -> None:
    """Assert the exact pinned migration histories, forks and merge points."""
    recovered = _migration_graph(Path("recovery-source/alembic/versions"))
    later = _migration_graph(Path("later-main-source/alembic/versions"))
    assert len(recovered) == 50 and len(later) == 66, (len(recovered), len(later))
    assert set(recovered) - set(later) == set()
    assert set(later) - set(recovered) == {
        "0050_runtime_evidence_ckpts",
        "0051_billing_meter_dispatches",
        "0052_db_role_separation",
        "0052_runtime_evidence_merge",
        "0053_restrict_auth_runtime",
        "0054_merge_roles_evidence",
        "0055_business_understanding",
        "0056_business_need_assessments",
        "0057_assessment_retry_dedup",
        "0058_measurement_security",
        "0059_measurement_obs_dedup",
        "0060_reaffirm_need_rls",
        "0061_measurement_contract_ref",
        "0062_measurement_pairings",
        "0063_evidence_logical_identity",
        "0064_force_audit_event_rls",
    }
    for revision, info in recovered.items():
        assert later[revision]["parents"] == info["parents"], revision
    assert later["0050_runtime_evidence_ckpts"]["parents"] == ["0049_continuous_assurance"]
    assert later["0052_runtime_evidence_merge"]["parents"] == [
        "0050_runtime_evidence_ckpts", "0051_billing_meter_dispatches"
    ]
    assert later["0054_merge_roles_evidence"]["parents"] == [
        "0052_runtime_evidence_merge", "0053_restrict_auth_runtime"
    ]
    recovery_children = {p for item in recovered.values() for p in item["parents"]}
    main_children = {p for item in later.values() for p in item["parents"]}
    assert set(recovered) - recovery_children == {RECOVERY_HEAD}
    assert set(later) - main_children == {LATER_HEAD}

    # Same historical revision identity, but never overwrite the recovered file.
    old_sql = Path("recovery-source/alembic/versions/0050_runtime_queue_dispatches.py").read_text(
        encoding="utf-8"
    )
    new_sql = Path("later-main-source/alembic/versions/0050_runtime_queue_dispatches.py").read_text(
        encoding="utf-8"
    )
    assert old_sql != new_sql
    grant = "runtime_queue_dispatches TO ajenda_admin"
    assert grant in old_sql and grant not in new_sql
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output = {
        "recovery_revision_count": len(recovered),
        "main_revision_count": len(later),
        "recovery_head": RECOVERY_HEAD,
        "main_head": LATER_HEAD,
        "main_extra_revisions": sorted(set(later) - set(recovered)),
        "recovery_0050_contains_legacy_grant": True,
        "main_0050_contains_legacy_grant": False,
        "recovery_revisions": recovered,
        "main_revisions": later,
    }
    (OUTPUT_DIR / "revision-graph.json").write_text(
        json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _insert_sentinel() -> dict[str, str]:
    """Persist related tenant, mission, task and queue rows at recovered 0050."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from backend.domain.execution_task import ExecutionTask
    from backend.domain.mission import Mission
    from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch
    from backend.domain.tenant import Tenant

    engine = create_engine(os.environ["AJENDA_DATABASE_URL"])
    tenant_id = uuid.uuid4()
    with Session(engine, expire_on_commit=False) as session:
        session.add(Tenant(id=tenant_id, name="Phase I audit tenant", slug=f"phase-i-{tenant_id.hex}"))
        session.flush()
        mission = Mission(tenant_id=str(tenant_id), objective="Migration retention audit", status="running")
        session.add(mission)
        session.flush()
        task = ExecutionTask(
            tenant_id=str(tenant_id),
            mission_id=mission.id,
            title="Preserve queue dispatch",
            description="No worker or external provider invoked",
            status="planned",
            metadata_json={"task_type": "echo"},
            compliance_category="operational",
            jurisdiction="US-ALL",
            requires_human_review=False,
        )
        session.add(task)
        session.flush()
        dispatch = RuntimeQueueDispatch(
            tenant_id=str(tenant_id),
            mission_id=mission.id,
            task_id=task.id,
            payload_json={"task_id": str(task.id), "tenant_id": str(tenant_id)},
            status="pending",
            attempt_count=0,
            next_attempt_at=datetime.now(UTC),
        )
        session.add(dispatch)
        session.commit()
        result = {
            "tenant_id": str(tenant_id),
            "mission_id": str(mission.id),
            "task_id": str(task.id),
            "dispatch_id": str(dispatch.id),
        }
    engine.dispose()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "sentinel-ids.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return result


def verify_transition() -> None:
    """Check exact migrated head, preserved records, privileges and tenant RLS."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    expected = json.loads((OUTPUT_DIR / "sentinel-ids.json").read_text(encoding="utf-8"))
    admin_engine = create_engine(os.environ["AUDIT_ADMIN_DATABASE_URL"])
    with admin_engine.connect() as conn:
        heads = tuple(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        assert heads == (LATER_HEAD,), heads
        assert conn.scalar(text("SELECT count(*) FROM tenants WHERE id = :id"),
                           {"id": expected["tenant_id"]}) == 1
        assert conn.scalar(text("SELECT count(*) FROM missions WHERE id = :id"),
                           {"id": expected["mission_id"]}) == 1
        assert conn.scalar(text("SELECT count(*) FROM execution_tasks WHERE id = :id"),
                           {"id": expected["task_id"]}) == 1
        dispatch = conn.execute(
            text("SELECT tenant_id, status FROM runtime_queue_dispatches WHERE id = :id"),
            {"id": expected["dispatch_id"]},
        ).one()
        assert dispatch == (expected["tenant_id"], "pending"), dispatch

        policies = dict(conn.execute(text(
            "SELECT relname, relforcerowsecurity FROM pg_class "
            "WHERE relname IN ('runtime_queue_dispatches', 'billing_meter_dispatches', "
            "'runtime_evidence_consumer_checkpoints')"
        )).all())
        assert policies == {
            "runtime_queue_dispatches": True,
            "billing_meter_dispatches": True,
            "runtime_evidence_consumer_checkpoints": True,
        }, policies
        roles = conn.execute(text(
            "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
            "FROM pg_roles WHERE rolname IN "
            "('ajenda_api', 'ajenda_worker', 'ajenda_assurance', 'ajenda_migrator')"
        )).all()
        assert len(roles) == 4
        for role in roles:
            assert role[1:] == (False, False, False, False), role
        owner = conn.scalar(text(
            "SELECT pg_get_userbyid(relowner) FROM pg_class "
            "WHERE relname = 'runtime_queue_dispatches'"
        ))
        assert owner == "ajenda_migrator", owner
        assert conn.scalar(text(
            "SELECT has_table_privilege('ajenda_assurance', "
            "'public.runtime_queue_dispatches', 'UPDATE')"
        )) is False

    connection_url = make_url(os.environ["AUDIT_ADMIN_DATABASE_URL"])
    api_url = connection_url.set(
        username="ajenda_api", password=os.environ["AJENDA_API_DATABASE_PASSWORD"]
    )
    api = create_engine(api_url)
    try:
        with api.connect() as conn:
            conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                         {"tenant": expected["tenant_id"]})
            assert conn.scalar(text("SELECT count(*) FROM runtime_queue_dispatches")) == 1
            conn.rollback()
        with api.connect() as conn:
            conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                         {"tenant": str(uuid.uuid4())})
            assert conn.scalar(text("SELECT count(*) FROM runtime_queue_dispatches")) == 0
            conn.rollback()
        with api.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM runtime_queue_dispatches")) == 0
            conn.rollback()
    finally:
        api.dispose()
        admin_engine.dispose()

    output = {
        "revision": LATER_HEAD,
        "sentinel_retained": True,
        "tenant_rls_enforced": True,
        "role_capabilities_restricted": True,
        "migrator_owns_runtime_queue_table": True,
        "operational_database_accessed": False,
    }
    (OUTPUT_DIR / "migration-transition-result.json").write_text(
        json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("graph", "seed", "verify"))
    args = parser.parse_args()
    if args.operation == "graph":
        inspect_graph()
    elif args.operation == "seed":
        print("Seeded isolated 0050 database record IDs:", _insert_sentinel())
    else:
        verify_transition()
        print("Isolated recovered-0050 to later-main migration contract verified")


if __name__ == "__main__":
    main()
