"""Read-only pull-request lineage for interpreter and composition contract changes.

Walk every PR by number, preserve the complete changed-file inventory and
evidence pointers, and avoid conflating PR titles, author's claims, and
verified behavior. This script never writes to GitHub or executes Ajenda.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

START_PR = 570
END_PR = 731
GITHUB_API = "https://api.github.com"

INTERPRETATION_PATHS = (
    "backend/services/mission_composition/intent_interpreter.py",
    "backend/services/mission_composition/interpretation/",
    "backend/services/mission_composition/semantic_lattice/",
    "backend/services/mission_composition/semantic_vocabulary.py",
    "backend/services/mission_composition/ability_vocab.py",
)
CONSUMER_PATHS = (
    "backend/services/mission_composition/action_input",
    "backend/services/mission_composition/capability_resolver.py",
    "backend/services/mission_composition/plan_compiler.py",
    "backend/services/mission_composition/proposal_phase.py",
    "backend/services/mission_composition/confirmation_phase.py",
    "backend/services/mission_composition/compile_phase.py",
    "backend/services/mission_composition/service.py",
    "backend/services/mission_composition/contracts.py",
    "backend/services/mission_composition/coverage.py",
    "backend/services/mission_composition/epistemic.py",
    "backend/services/mission_intake_quality.py",
)
OBSERVER_PATHS = (
    "scripts/validation/shadow",
    "scripts/validation/mission_information_flow.py",
    "scripts/validation/graph_",
    "scripts/validation/graft_",
    "backend/services/mission_runtime_evidence_projection.py",
    "backend/services/runtime_reconciliation_contract.py",
)
RUNTIME_PATHS = (
    "backend/services/worker_runtime",
    "backend/services/mission_runtime",
    "backend/services/mission_acceptance.py",
    "backend/services/tools/mission_input_binding.py",
    "backend/services/tools/web_action",
    "backend/services/tools/sales_action",
    "backend/api/routes/mission",
)


class GitHubReadError(RuntimeError):
    """A source or authorization failure in read-only evidence collection."""


class GitHubClient:
    """Bounded GitHub REST reader; never performs write requests."""

    def __init__(self, token: str) -> None:
        if not token:
            raise GitHubReadError("A GitHub read token is required")
        self.token = token
        self.request_count = 0

    def get(self, endpoint: str) -> Any:
        url = GITHUB_API + endpoint
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ajenda-pr569-forward-lineage-audit",
            },
            method="GET",
        )
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    self.request_count += 1
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code not in {429, 502, 503, 504} or attempt == 2:
                    raise GitHubReadError(
                        f"GitHub returned HTTP {exc.code} for {endpoint}"
                    ) from exc
                time.sleep(1 + attempt)
            except (TimeoutError, urllib.error.URLError) as exc:
                if attempt == 2:
                    raise GitHubReadError(
                        f"GitHub source unavailable for {endpoint}"
                    ) from exc
                time.sleep(1 + attempt)
        raise GitHubReadError(f"Source request exhausted retries: {endpoint}")


def _classify(path: str) -> tuple[str, ...]:
    """Classify touched file ownership, not the semantic correctness of a PR."""
    categories: list[str] = []
    if path.startswith(INTERPRETATION_PATHS):
        categories.append("interpretation")
    if path.startswith(CONSUMER_PATHS):
        categories.append("composition_consumer")
    if path.startswith(OBSERVER_PATHS):
        categories.append("observer")
    if path.startswith(RUNTIME_PATHS):
        categories.append("runtime_boundary")
    if path.startswith("tests/"):
        categories.append("tests")
    if path.startswith((".github/", "deploy/", "alembic/")):
        categories.append("platform")
    return tuple(categories)


def _files(client: GitHubClient, repo: str, number: int) -> list[dict[str, Any]]:
    """Read every changed-file page, not just the first hundred."""
    files: list[dict[str, Any]] = []
    for page in range(1, 21):
        result = client.get(
            f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}"
        )
        if not isinstance(result, list):
            raise GitHubReadError(f"Unexpected file response for PR #{number}")
        for item in result:
            path = str(item["filename"])
            categories = _classify(path)
            is_scoped = bool(
                {"interpretation", "composition_consumer", "observer", "runtime_boundary"}
                & set(categories)
            )
            patch = item.get("patch")
            files.append(
                {
                    "path": path,
                    "status": item.get("status"),
                    "additions": item.get("additions", 0),
                    "deletions": item.get("deletions", 0),
                    "blob_sha": item.get("sha"),
                    "source_url": item.get("blob_url"),
                    "categories": list(categories),
                    "patch_excerpt": patch[:6000] if is_scoped and isinstance(patch, str) else None,
                    "patch_excerpt_is_truncated": (
                        is_scoped and isinstance(patch, str) and len(patch) > 6000
                    ),
                    "patch_unavailable": is_scoped and patch is None,
                }
            )
        if len(result) < 100:
            return files
    raise GitHubReadError(f"PR #{number} changed-file pagination exceeded limit")


def _prs(client: GitHubClient, repo: str) -> list[dict[str, Any]]:
    """Load the complete PR list instead of assuming PR numbers are contiguous."""
    found: list[dict[str, Any]] = []
    for page in range(1, 31):
        items = client.get(
            f"/repos/{repo}/pulls?state=all&sort=created&direction=asc"
            f"&per_page=100&page={page}"
        )
        if not isinstance(items, list):
            raise GitHubReadError("Unexpected repository pull list response")
        found.extend(
            item for item in items if START_PR <= int(item["number"]) <= END_PR
        )
        if len(items) < 100:
            return sorted(found, key=lambda item: int(item["number"]))
    raise GitHubReadError("PR listing reached its protective pagination limit")


def collect(client: GitHubClient, repo: str) -> dict[str, Any]:
    """Preserve the historical PR order, branch ownership, and exact source pointers."""
    prs = _prs(client, repo)
    entries: list[dict[str, Any]] = []
    for i, item in enumerate(prs, start=1):
        number = int(item["number"])
        paths = _files(client, repo, number)
        categories = sorted({category for path in paths for category in path["categories"]})
        base = item["base"]["ref"]
        merged = item.get("merged_at") is not None
        entry = {
            "number": number,
            "title": item.get("title"),
            "url": item.get("html_url"),
            "base_branch_at_merge_request": base,
            "status": (
                "merged_to_main"
                if merged and base == "main"
                else "merged_to_intermediate_branch"
                if merged
                else item.get("state", "unknown")
            ),
            "merged_at": item.get("merged_at"),
            "merge_commit_sha": item.get("merge_commit_sha"),
            "source_head_sha": item["head"].get("sha"),
            "created_at": item.get("created_at"),
            "body_excerpt_author_claims_not_verified": (item.get("body") or "")[:3500],
            "changed_files": paths,
            "classification_by_changed_paths": categories,
            "relevant_to_interpreter_relationships": any(
                c in categories
                for c in (
                    "interpretation",
                    "composition_consumer",
                    "observer",
                    "runtime_boundary",
                )
            ),
            "ci_status_verified": False,
            "runtime_mission_verified": False,
        }
        entries.append(entry)
        print(
            f"PR_LINEAGE {i}/{len(prs)} #{number} {entry['status']} "
            f"files={len(paths)} paths={','.join(categories)}",
            flush=True,
        )
    counts: dict[str, int] = {}
    for entry in entries:
        status = entry["status"]
        counts[status] = counts.get(status, 0) + 1
    return {
        "schema_version": 1,
        "repository": repo,
        "range_inclusive": [START_PR, END_PR],
        "observation_scope": "historical_pull_request_metadata_and_diff",
        "does_not_prove": [
            "merge_commit_ancestry_for_intermediate_branches",
            "successful_runtime_missions",
            "actual_dynamic_consumer_exhaustiveness",
            "semantic correctness of a PR",
            "CI state at exact merge SHA",
        ],
        "counts": counts,
        "pr_count": len(entries),
        "prs_in_number_order": entries,
    }


def markdown_index(data: dict[str, Any]) -> str:
    """Render one auditable line for every PR, with a transparent evidence level."""
    lines = [
        "# Ajenda PR #570 forward: source-change lineage",
        "",
        "Generated from GitHub PR metadata and **all changed-file pages**.",
        "This is an index, not a conclusion that any PR passed its runtime contract.",
        "Merge-base labels are request-time base branches; intermediate branch",
        "reachability into main requires separate commit ancestry verification.",
        "",
        f"Range: PR #{START_PR}–#{END_PR}. Records: {data['pr_count']}.",
        "",
        "## Every PR, numerical order",
        "",
    ]
    for item in data["prs_in_number_order"]:
        scoped_paths = [
            f["path"]
            for f in item["changed_files"]
            if {"interpretation", "composition_consumer", "observer", "runtime_boundary"}
            & set(f["categories"])
        ]
        category = ",".join(item["classification_by_changed_paths"]) or "outside_scoped_paths"
        paths_text = "; ".join(scoped_paths[:12]) or "none"
        if len(scoped_paths) > 12:
            paths_text += f"; and {len(scoped_paths)-12} further source paths"
        lines.extend(
            [
                f"### PR #{item['number']}: {item['title']}",
                f"- Link: {item['url']}",
                f"- Merge: {item['status']}; date: {item['merged_at'] or 'not merged'}; "
                f"merge SHA: {item['merge_commit_sha'] or 'unknown'}",
                f"- Changed files: {len(item['changed_files'])}; classes: {category}",
                f"- Scoped paths: {paths_text}",
                "",
            ]
        )
    lines.extend(
        [
            "## Interpretation",
            "",
            "The JSON evidence includes each changed file, blob URL, SHA, additions/deletions,",
            "and scoped patch excerpts. These are **source observations**, not proof of",
            "behavior preservation. All further design decisions must compare the",
            "successive merged code states and verify downstream tests and runtime paths.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--repository",
        default=os.environ.get("GITHUB_REPOSITORY", "1devteam/ajenda-ai"),
    )
    args = parser.parse_args()
    if args.repository != "1devteam/ajenda-ai":
        raise GitHubReadError("Unexpected repository for PR569 lineage audit")
    client = GitHubClient(os.environ.get("GITHUB_TOKEN", ""))
    data = collect(client, args.repository)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "pr569-forward-pr-lineage.json").write_text(
        json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
    )
    (args.output_dir / "pr569-forward-pr-lineage.md").write_text(
        markdown_index(data), encoding="utf-8"
    )
    print("PR_LINEAGE_SUMMARY", json.dumps({
        "count": data["pr_count"],
        "statuses": data["counts"],
        "source_reads": client.request_count,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
