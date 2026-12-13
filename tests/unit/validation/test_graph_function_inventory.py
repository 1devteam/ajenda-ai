"""PR584 and PR597 capability contracts without importing application runtime."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from textwrap import dedent

import pytest

VALIDATION = Path(__file__).resolve().parents[3] / "scripts/validation"
SPEC = importlib.util.spec_from_file_location(
    "ajenda_graft_symbol_test_builder", VALIDATION / "build_dependency_graph.py"
)
assert SPEC is not None and SPEC.loader is not None
BUILDER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = BUILDER
SPEC.loader.exec_module(BUILDER)
from graph_function_inventory import collect_function_graph, collect_function_test_edges  # noqa: E402


def write(root: Path, name: str, source: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source), encoding="utf-8")
    return path


def triples(edges: list[dict[str, str]]) -> set[tuple[str, str, str]]:
    return {(edge["from"], edge["to"], edge["type"]) for edge in edges}


@pytest.fixture
def source_tree(tmp_path: Path) -> Path:
    write(
        tmp_path,
        "backend/services/worker_runtime_service.py",
        """
        class Worker:
            def start(self):
                return self.transition()
            def transition(self):
                return True
        class Other:
            def start(self):
                return self.transition()
            def transition(self):
                return False
        def shared():
            return 1
        def outer():
            def run():
                return shared()
            return run()
    """,
    )
    write(
        tmp_path,
        "backend/api/routes/mission.py",
        """
        router = APIRouter(prefix="/missions")
        @router.get("/{mission_id}")
        async def get_mission():
            return None
        @router.post(path="")
        def create_mission():
            return None
    """,
    )
    write(
        tmp_path,
        "backend/services/tools/gtm_actions.py",
        """
        def register_first(registry):
            def handle():
                return 1
            registry.register(ActionDefinition(name="gtm.first", handler=handle))
        def register_second(registry):
            def handle():
                return 2
            registry.register(ActionDefinition(name="gtm.second", handler=handle))
        def unselected(registry):
            registry.register(ActionDefinition(name="gtm.unresolved", handler=handle))
    """,
    )
    write(
        tmp_path,
        "backend/services/mission_composition/example.py",
        """
        from backend.services.worker_runtime_service import shared as worker_shared
        def interpret():
            return worker_shared()
    """,
    )
    write(tmp_path, "backend/services/unselected.py", "def unselected(): pass")
    write(
        tmp_path,
        "tests/unit/test_worker.py",
        """
        from backend.services.worker_runtime_service import Worker, Other as Alias, shared
        def test_worker():
            svc = Worker()
            svc.start()
        def test_other():
            svc = Alias()
            svc.transition()
        def test_direct():
            Worker().transition()
        def test_ambiguous():
            svc = Alias()
            svc = object()
            svc.start()
    """,
    )
    return tmp_path


def test_selected_methods_and_precise_nested_calls(source_tree: Path) -> None:
    nodes, edges = collect_function_graph(source_tree)
    ids = {str(node["id"]) for node in nodes}
    relationships = triples(edges)
    worker = "fn:backend.services.worker_runtime_service:"
    assert worker + "Worker.start" in ids
    assert (worker + "Worker.start", worker + "Worker.transition", "calls_function") in relationships
    assert (worker + "Worker.start", worker + "Other.transition", "calls_function") not in relationships
    assert (worker + "outer", worker + "outer.run", "calls_function") in relationships
    assert (worker + "outer.run", worker + "shared", "calls_function") in relationships
    assert (worker + "outer", worker + "shared", "calls_function") not in relationships
    assert (
        "fn:backend.services.mission_composition.example:interpret",
        worker + "shared",
        "calls_function",
    ) in relationships
    assert "fn:backend.services.unselected:unselected" not in ids
    assert len(ids) == len(nodes)


def test_route_and_action_handler_resolution(source_tree: Path) -> None:
    nodes, edges = collect_function_graph(source_tree)
    relationships = triples(edges)
    route = "route:backend.api.routes.mission:"
    handler = "fn:backend.api.routes.mission:"
    assert (route + "GET:/missions/{mission_id}", handler + "get_mission", "handled_by") in relationships
    assert (route + "POST:/missions", handler + "create_mission", "handled_by") in relationships
    gtm = "fn:backend.services.tools.gtm_actions:"
    assert ("action:gtm.first", gtm + "register_first.handle", "implemented_by") in relationships
    assert ("action:gtm.second", gtm + "register_second.handle", "implemented_by") in relationships
    assert not any(edge[0] == "action:gtm.unresolved" for edge in relationships)
    assert {node["type"] for node in nodes} >= {"python_function", "python_method", "http_route"}


def test_method_test_edges_are_scope_local(source_tree: Path) -> None:
    nodes, _ = collect_function_graph(source_tree)
    edges = collect_function_test_edges(source_tree, nodes)
    test = "test:tests/unit/test_worker.py"
    worker = "fn:backend.services.worker_runtime_service:"
    relationships = triples(edges)
    assert (test, worker + "Worker.start", "tests_function") in relationships
    assert (test, worker + "Worker.transition", "tests_function") in relationships
    assert (test, worker + "Other.transition", "tests_function") in relationships
    assert (test, worker + "Other.start", "tests_function") not in relationships
    assert (test, worker + "shared", "tests_function") in relationships


def test_symbol_and_test_results_are_deterministic(source_tree: Path) -> None:
    nodes, edges = collect_function_graph(source_tree)
    assert collect_function_graph(source_tree) == (nodes, edges)
    assert collect_function_test_edges(source_tree, nodes) == collect_function_test_edges(source_tree, nodes)


@pytest.mark.parametrize("content", [b"def broken(:", b"\xff\xfe\xfa"])
def test_unparseable_production_imports_are_explicit(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.py"
    path.write_bytes(content)
    with pytest.raises(ValueError, match=r"Cannot observe Python imports.*bad\.py"):
        BUILDER._python_imports(path, "backend.bad", {"backend.bad"})


def test_unreadable_production_imports_are_explicit(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"Cannot observe Python imports.*missing\.py"):
        BUILDER._python_imports(tmp_path / "missing.py", "backend.missing", {"backend.missing"})


def test_invalid_selected_source_is_not_silently_omitted(tmp_path: Path) -> None:
    write(tmp_path, "backend/services/worker_runtime_service.py", "def broken(:")
    with pytest.raises(ValueError, match=r"Cannot observe Python symbols.*worker_runtime_service\.py"):
        collect_function_graph(tmp_path)
