#!/usr/bin/env python3
"""Prove the real operator mission path against a running staging stack.

This proof intentionally uses only the public onboarding, composition,
confirmation, launch, lifecycle, and deliverable APIs. It must never create
database rows or invoke a worker handler directly.
"""

from __future__ import annotations

import json
import os
import secrets
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backend.services.ajenda_demo_fixtures import supplemental_demo_records

API_BASE = os.environ.get("AJENDA_OPERATOR_PROOF_API_BASE_URL", "http://localhost:8000").rstrip("/")
FRONTEND_BASE = os.environ.get("AJENDA_OPERATOR_PROOF_FRONTEND_BASE_URL", "http://localhost:8080").rstrip("/")
TIMEOUT_SECONDS = float(os.environ.get("AJENDA_OPERATOR_PROOF_TIMEOUT_SECONDS", "180"))
POLL_SECONDS = float(os.environ.get("AJENDA_OPERATOR_PROOF_POLL_SECONDS", "3"))
INSTRUCTION = os.environ.get(
    "AJENDA_OPERATOR_PROOF_INSTRUCTION",
    "Find five software development companies in Austin using local fixture data only.",
)
EXPECTED_PROSPECT_COUNT = int(os.environ.get("AJENDA_OPERATOR_PROOF_EXPECTED_PROSPECT_COUNT", "5"))
RUNTIME_EVIDENCE_OUTPUT = os.environ.get("AJENDA_OPERATOR_PROOF_RUNTIME_EVIDENCE_OUTPUT")


class ProofFailure(RuntimeError):
    """Raised when an operator proof invariant is not satisfied."""


def request(
    method: str,
    base: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    expected: int | tuple[int, ...] = 200,
) -> dict[str, Any]:
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = {"Accept": "application/json"}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    request_obj = urllib.request.Request(f"{base}{path}", data=payload, headers=request_headers, method=method)
    allowed = (expected,) if isinstance(expected, int) else expected
    try:
        with urllib.request.urlopen(request_obj, timeout=30) as response:
            status = response.status
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8")
    if status not in allowed:
        raise ProofFailure(f"{method} {path} returned HTTP {status}: {raw}")
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ProofFailure(f"{method} {path} returned a non-object JSON response")
    return value


def auth(tenant_id: str, api_key: str) -> dict[str, str]:
    return {"X-Tenant-Id": tenant_id, "X-Api-Key": api_key}


def require_string(payload: dict[str, Any], key: str, context: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProofFailure(f"{context} missing non-empty {key}")
    return value.strip()


def create_tenant_session(*, org_name: str) -> tuple[str, str, dict[str, str]]:
    """Create an isolated proof tenant and its authenticated human owner session."""

    email = f"operator-proof-{uuid.uuid4().hex[:10]}@example.com"
    password = secrets.token_urlsafe(32)
    signup = request(
        "POST",
        API_BASE,
        "/v1/onboarding/signup",
        body={"org_name": org_name, "email": email, "password": password},
        headers={"Idempotency-Key": str(uuid.uuid4())},
        expected=202,
    )
    if not signup.get("verification_code"):
        raise ProofFailure(
            "signup omitted verification_code; staging proof requires "
            "AJENDA_SIGNUP_EXPOSE_VERIFICATION_TOKEN=true or a test mailbox delivery path"
        )
    verification_code = require_string(signup, "verification_code", "signup")
    verification = request(
        "POST",
        API_BASE,
        "/v1/onboarding/verify-email",
        body={"email": email, "code": verification_code},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    tenant_id = require_string(verification, "tenant_id", "email verification")
    bootstrap_key = require_string(verification, "api_key", "email verification")
    promoted = request(
        "POST",
        API_BASE,
        "/v1/onboarding/promote-bootstrap-key",
        headers={**auth(tenant_id, bootstrap_key), "Idempotency-Key": str(uuid.uuid4())},
    )
    api_key = require_string(promoted, "api_key", "bootstrap promotion")
    session = request(
        "POST",
        API_BASE,
        "/v1/auth/password",
        body={"email": email, "password": password, "tenant_id": tenant_id},
    )
    access_token = require_string(session, "access_token", "owner password login")
    reviewer_headers = {"X-Tenant-Id": tenant_id, "Authorization": f"Bearer {access_token}"}
    return tenant_id, api_key, reviewer_headers


def assert_blocked_composition(
    *,
    headers: dict[str, str],
    instruction: str,
    expected_status: str,
) -> None:
    """Prove unsupported/over-capacity requests stop before runtime authority."""

    proposal = request(
        "POST",
        API_BASE,
        "/v1/missions/compose",
        body={"instruction": instruction},
        headers=headers,
    )
    coverage = proposal.get("coverage_assessment")
    if not isinstance(coverage, dict):
        raise ProofFailure(f"blocked composition omitted coverage assessment: {json.dumps(proposal, sort_keys=True)}")
    if coverage.get("status") != expected_status:
        raise ProofFailure(
            f"blocked composition expected coverage {expected_status!r}, "
            f"got {coverage.get('status')!r}: {json.dumps(proposal, sort_keys=True)}"
        )
    if coverage.get("grants_execution_authority") is not False:
        raise ProofFailure("blocked coverage assessment granted execution authority")
    if proposal.get("ready_to_start") is not False:
        raise ProofFailure(f"blocked composition became ready to start: {json.dumps(proposal, sort_keys=True)}")


def seed_proof_crm_fixtures(*, api_base: str, headers: dict[str, str], instruction: str) -> None:
    """Create only the synthetic records required by this proof via the public API.

    Fixture discovery reads tenant-owned rows. Seed those rows through the same
    tenant-scoped write boundary as an operator; never insert them into Postgres
    directly or rely on a read action to create its own input.
    """

    normalized_instruction = instruction.casefold()
    seeded_count = 0

    if "hvac" in normalized_instruction and "dallas" in normalized_instruction:
        for index in range(1, 4):
            company = f"Operator Proof HVAC {index}"
            request(
                "PUT",
                api_base,
                f"/v1/crm/records/account/operator-proof-hvac-{index}",
                body={
                    "data": {
                        "name": company,
                        "company": company,
                        "website": f"https://operator-proof-hvac-{index}.example.com",
                        "domain": f"operator-proof-hvac-{index}.example.com",
                        "industry": "HVAC",
                        "location": "Dallas",
                        "description": "Commercial HVAC maintenance and installation",
                        "automation_opportunity": "Automated lead intake and service follow-up",
                        "intent": "Evaluating workflow automation",
                    }
                },
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            seeded_count += 1

    if "software" in normalized_instruction and "austin" in normalized_instruction:
        accounts = supplemental_demo_records().get("account", {})
        fixture_accounts = [
            record
            for record in accounts.values()
            if record.get("source") == "local_fixture"
            and record.get("industry") == "software development"
            and record.get("location") == "Austin"
        ]
        if len(fixture_accounts) < EXPECTED_PROSPECT_COUNT:
            raise ProofFailure(
                "operator proof requires "
                f"{EXPECTED_PROSPECT_COUNT} Austin software fixtures; found {len(fixture_accounts)}"
            )
        for record in fixture_accounts[:EXPECTED_PROSPECT_COUNT]:
            record_id = str(record.get("id") or "").strip()
            if not record_id:
                raise ProofFailure("Austin software fixture is missing its stable record id")
            request(
                "PUT",
                api_base,
                f"/v1/crm/records/account/{record_id}",
                body={"data": record},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            seeded_count += 1

    if seeded_count == 0:
        raise ProofFailure(
            "operator proof cannot seed a known local CRM fixture set for instruction: "
            f"{instruction!r}"
        )


def main() -> int:
    frontend = urllib.request.urlopen(f"{FRONTEND_BASE}/", timeout=30).read().decode("utf-8")
    if 'id="root"' not in frontend:
        raise ProofFailure("frontend root page did not contain the SPA mount point")

    tenant_id, api_key, reviewer_headers = create_tenant_session(org_name="Ajenda Operator Proof")
    headers = auth(tenant_id, api_key)

    assert_blocked_composition(
        headers=headers,
        instruction="Find three dental companies in Seattle using local fixture data only.",
        expected_status="unsupported_scope",
    )
    assert_blocked_composition(
        headers=headers,
        instruction="Find five HVAC companies in Dallas using local fixture data only.",
        expected_status="insufficient_capacity",
    )

    if "local fixture" in INSTRUCTION.lower() or "internal crm" in INSTRUCTION.lower():
        seed_proof_crm_fixtures(api_base=API_BASE, headers=headers, instruction=INSTRUCTION)

    proposal = request(
        "POST",
        API_BASE,
        "/v1/missions/compose",
        body={"instruction": INSTRUCTION},
        headers=headers,
    )
    proposal_id = require_string(proposal, "proposal_id", "composition")
    if proposal.get("ready_to_start") is not True:
        raise ProofFailure(f"complete HVAC request was not ready: {json.dumps(proposal, sort_keys=True)}")
    if proposal.get("missing_connections"):
        raise ProofFailure(f"HVAC request has missing connections: {proposal['missing_connections']}")

    confirmed = request(
        "POST",
        API_BASE,
        f"/v1/missions/proposals/{proposal_id}/confirm",
        body={"idempotency_key": str(uuid.uuid4())},
        headers=headers,
    )
    mission_id = require_string(confirmed, "mission_id", "confirmation")
    if confirmed.get("runtime_queued") is not False:
        raise ProofFailure("confirmation granted runtime queue authority")

    launched = request(
        "POST",
        API_BASE,
        f"/v1/missions/{mission_id}/launch",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
    )
    queued_task_ids = launched.get("queued_task_ids")
    if not isinstance(queued_task_ids, list):
        raise ProofFailure(f"launch returned invalid queued_task_ids: {json.dumps(launched, sort_keys=True)}")

    # The proof tenant is a synthetic operator. Exercise the same authenticated
    # review API and task-bound grant used in production for any held task.
    pending_review_ids = launched.get("pending_review_task_ids") or []
    resolved_review_task_ids: set[str] = set()
    if not isinstance(pending_review_ids, list):
        raise ProofFailure("launch returned invalid pending_review_task_ids")
    if pending_review_ids:
        pending_task_ids = [str(task_id) for task_id in pending_review_ids]
        approved_task_ids: list[str] = []
        next_review_attempt_at: dict[str, float] = {}
        dependency_retry_count: dict[str, int] = {}
        review_deadline = time.monotonic() + TIMEOUT_SECONDS
        while pending_task_ids and time.monotonic() < review_deadline:
            review_queue = request("GET", API_BASE, "/v1/review-queue/tasks", headers=reviewer_headers)
            review_rows = review_queue.get("items") or []
            reviewable = {
                str(item.get("task_id")): item
                for item in review_rows
                if isinstance(item, dict) and str(item.get("mission_id")) == mission_id
            }
            progressed = False
            for task_id in list(pending_task_ids):
                item = reviewable.get(task_id)
                if item is None or item.get("review_status") != "pending_review":
                    raise ProofFailure(f"mission task {task_id} was not present in the authenticated review queue")
                if time.monotonic() < next_review_attempt_at.get(task_id, 0.0):
                    continue
                try:
                    approval = request(
                        "POST",
                        API_BASE,
                        f"/v1/review-queue/tasks/{task_id}/approve",
                        body={"approval_expires_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat()},
                        headers=reviewer_headers,
                    )
                except ProofFailure as exc:
                    detail = str(exc)
                    dependency_marker = "ability dependencies not complete:"
                    if dependency_marker not in detail:
                        raise

                    dependency_text = detail.split(dependency_marker, 1)[1].split("}", 1)[0].strip().strip('"')
                    dependency_keys = {key.strip() for key in dependency_text.split(",") if key.strip()}
                    runtime_evidence = request(
                        "GET",
                        API_BASE,
                        f"/v1/missions/{mission_id}/runtime-evidence",
                        headers=headers,
                    )
                    task_flows = runtime_evidence.get("task_flows") or []
                    failed_dependencies = [
                        {
                            "node_key": flow.get("node_key"),
                            "task_id": flow.get("task_id"),
                            "status": flow.get("status"),
                            "failure": flow.get("failure"),
                        }
                        for flow in task_flows
                        if isinstance(flow, dict)
                        and flow.get("node_key") in dependency_keys
                        and flow.get("status") in {"failed", "blocked", "cancelled", "dead_lettered"}
                    ]
                    if failed_dependencies:
                        if RUNTIME_EVIDENCE_OUTPUT:
                            output = Path(RUNTIME_EVIDENCE_OUTPUT)
                            output.parent.mkdir(parents=True, exist_ok=True)
                            output.write_text(
                                json.dumps(runtime_evidence, indent=2, sort_keys=True) + "\n",
                                encoding="utf-8",
                            )
                        raise ProofFailure(
                            "review prerequisite reached a terminal state: "
                            f"{json.dumps(failed_dependencies, sort_keys=True)}"
                        ) from exc
                    retry_count = dependency_retry_count.get(task_id, 0)
                    retry_delay = min(POLL_SECONDS * (2**retry_count), 15.0)
                    dependency_retry_count[task_id] = retry_count + 1
                    next_review_attempt_at[task_id] = time.monotonic() + retry_delay
                    continue
                if approval.get("status") != "queued":
                    raise ProofFailure(f"review did not queue task {task_id}: {json.dumps(approval, sort_keys=True)}")
                approved_task_ids.append(task_id)
                resolved_review_task_ids.add(task_id)
                pending_task_ids.remove(task_id)
                progressed = True
            if pending_task_ids and not progressed:
                time.sleep(POLL_SECONDS)
        if pending_task_ids:
            raise ProofFailure(
                f"review dependencies did not complete before timeout: {pending_task_ids}"
            )
        queued_task_ids.extend(approved_task_ids)

    if not queued_task_ids:
        raise ProofFailure(f"launch/review returned no queued task IDs: {json.dumps(launched, sort_keys=True)}")
    blockers = launched.get("blockers") or []
    unresolved_blockers = [
        blocker
        for blocker in blockers
        if not (
            isinstance(blocker, dict)
            and blocker.get("code") in {"PENDING_HUMAN_REVIEW", "policy_review_required"}
            and str(blocker.get("task_id") or "") in resolved_review_task_ids
        )
    ]
    if unresolved_blockers:
        raise ProofFailure(f"launch returned blockers: {unresolved_blockers}")

    deadline = time.monotonic() + TIMEOUT_SECONDS
    deliverable: dict[str, Any] | None = None
    lifecycle: dict[str, Any] | None = None
    runtime_evidence: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        lifecycle = request("GET", API_BASE, f"/v1/missions/{mission_id}/lifecycle", headers=headers)
        runtime_evidence = request("GET", API_BASE, f"/v1/missions/{mission_id}/runtime-evidence", headers=headers)
        mission_state = (lifecycle.get("mission") or {}).get("status")
        if mission_state in {"failed", "blocked", "cancelled", "dead_lettered"}:
            if RUNTIME_EVIDENCE_OUTPUT:
                output = Path(RUNTIME_EVIDENCE_OUTPUT)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps(runtime_evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            raise ProofFailure(
                "mission reached terminal failure before deliverable: "
                f"status={mission_state} lifecycle={json.dumps(lifecycle, sort_keys=True)} "
                f"runtime_evidence={json.dumps(runtime_evidence, sort_keys=True)}"
            )
        try:
            candidate = request("GET", API_BASE, f"/v1/missions/{mission_id}/deliverable", headers=headers)
        except ProofFailure as exc:
            if "HTTP 404" not in str(exc):
                raise
            candidate = None
        if candidate is not None:
            task_state = candidate.get("task_state") or {}
            completion = candidate.get("completion") or {}
            statuses = task_state.get("statuses") or {}
            if statuses.get("queued") or statuses.get("running") or not task_state.get("all_terminal"):
                time.sleep(POLL_SECONDS)
                continue
            # Deliverable projection and mission lifecycle are persisted by
            # separate runtime updates.  A terminal task can briefly precede
            # the mission status transition, so do not treat this snapshot as
            # proof until the freshly-read lifecycle is terminal too.
            mission_state = (lifecycle.get("mission") or {}).get("status") if lifecycle else None
            if mission_state != "completed":
                time.sleep(POLL_SECONDS)
                continue
            deliverable = candidate
            break
        time.sleep(POLL_SECONDS)

    if deliverable is None:
        raise ProofFailure(
            "mission did not produce a terminal deliverable: "
            f"lifecycle={json.dumps(lifecycle, sort_keys=True)} "
            f"runtime_evidence={json.dumps(runtime_evidence, sort_keys=True)}"
        )
    task_state = deliverable.get("task_state") or {}
    completion = deliverable.get("completion") or {}
    prospects = deliverable.get("prospects")
    if RUNTIME_EVIDENCE_OUTPUT:
        output = Path(RUNTIME_EVIDENCE_OUTPUT)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(runtime_evidence or {}, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    mission_status = (lifecycle or {}).get("mission", {}).get("status") or (runtime_evidence or {}).get(
        "mission_status"
    )
    acceptance = (lifecycle or {}).get("mission", {}).get("acceptance") or (runtime_evidence or {}).get("acceptance")
    if mission_status != "completed":
        raise ProofFailure(f"mission did not complete acceptance: status={mission_status!r} acceptance={acceptance}")

    mission_read = request("GET", API_BASE, f"/v1/missions/{mission_id}", headers=headers)
    runtime_state = mission_read.get("deliverable_runtime_state")
    if not isinstance(runtime_state, dict):
        raise ProofFailure("completed mission omitted deliverable runtime state")
    reconciliation = runtime_state.get("runtime_reconciliation")
    if not isinstance(reconciliation, dict):
        raise ProofFailure("completed mission omitted runtime reconciliation")
    if reconciliation.get("status") != "aligned":
        raise ProofFailure(f"shadow/runtime reconciliation was not aligned: {json.dumps(reconciliation, sort_keys=True)}")
    if reconciliation.get("grants_execution_authority") is not False:
        raise ProofFailure("runtime reconciliation granted execution authority")
    if reconciliation.get("semantic_mismatch_codes"):
        raise ProofFailure(f"semantic reconciliation reported contradictions: {reconciliation['semantic_mismatch_codes']}")
    if reconciliation.get("semantic_drift_codes"):
        raise ProofFailure(f"semantic reconciliation reported unexplained drift: {reconciliation['semantic_drift_codes']}")

    contradictions = (runtime_evidence or {}).get("contradictions", [])
    if contradictions:
        raise ProofFailure(f"runtime evidence reported contradictions: {contradictions}")
    if (runtime_evidence or {}).get("first_divergence") is not None:
        raise ProofFailure(
            f"runtime evidence reported first divergence: {(runtime_evidence or {}).get('first_divergence')}"
        )

    other_tenant_id, other_api_key, _ = create_tenant_session(org_name="Ajenda Operator Proof Isolation")
    _ = request(
        "GET",
        API_BASE,
        f"/v1/missions/{mission_id}/runtime-evidence",
        headers=auth(other_tenant_id, other_api_key),
        expected=404,
    )

    if task_state.get("all_succeeded") is not True:
        raise ProofFailure(f"mission tasks did not all succeed: {task_state}")
    if completion.get("artifact_complete") is not True or completion.get("complete") is not True:
        raise ProofFailure(f"deliverable is incomplete: {completion}")
    if not isinstance(prospects, list) or len(prospects) != EXPECTED_PROSPECT_COUNT:
        raise ProofFailure(
            f"expected exactly {EXPECTED_PROSPECT_COUNT} persisted prospects, "
            f"got {len(prospects) if isinstance(prospects, list) else prospects}"
        )
    if any(not isinstance(row, dict) or not row.get("company_name") or not row.get("website") for row in prospects):
        raise ProofFailure("one or more prospects lacks a company name or website")

    print(
        json.dumps(
            {
                "ok": True,
                "instruction": INSTRUCTION,
                "tenant_id": tenant_id,
                "proposal_id": proposal_id,
                "mission_id": mission_id,
                "task_ids": [str(item) for item in queued_task_ids],
                "prospect_count": len(prospects),
                "evidence_count": len(deliverable.get("evidence_references") or []),
                "mission_status": mission_status,
                "runtime_evidence_first_divergence": (runtime_evidence or {}).get("first_divergence"),
                "runtime_evidence_contradictions": (runtime_evidence or {}).get("contradictions", []),
                "runtime_reconciliation_status": reconciliation.get("status"),
                "runtime_reconciliation_semantic_status": reconciliation.get("semantic_status"),
                "blocked_coverage_cases": ["unsupported_scope", "insufficient_capacity"],
                "cross_tenant_runtime_evidence_denied": True,
                "runtime_evidence_output": RUNTIME_EVIDENCE_OUTPUT,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ProofFailure, urllib.error.URLError) as exc:
        raise SystemExit(f"operator mission proof failed: {exc}") from exc
