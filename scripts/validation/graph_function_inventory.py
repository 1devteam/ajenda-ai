"""Selective responsibility-level graph inventory for Ajenda.

The canonical graph remains module-first. Statically resolved function, method,
route, handler and test relationships are supplemental source observations, not
proof of execution, dispatch reachability or authority.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

MISSION_COMPOSITION_ROOT = Path("backend/services/mission_composition")
# PR584 responsibility surfaces, extended to the current recovery owners.
SELECTED_FILES = tuple(
    Path(path)
    for path in (
        "backend/services/worker_runtime_service.py",
        "backend/api/routes/mission.py",
        "backend/api/routes/ability_runtime.py",
        "backend/services/tools/web_actions.py",
        "backend/services/tools/sales_actions.py",
        "backend/services/tools/gtm_actions.py",
        "backend/services/execution_coordinator.py",
        "backend/services/runtime_queue_dispatcher.py",
        "backend/services/runtime_maintainer.py",
        "backend/services/tools/runtime_authority.py",
        "backend/services/mission_runtime_evidence_projection.py",
        "backend/services/continuous_assurance.py",
        "backend/api/routes/evidence.py",
        "backend/db/migration_authority.py",
    )
)
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head"})
Function = ast.FunctionDef | ast.AsyncFunctionDef
FUNCTION_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True, slots=True)
class FunctionNode:
    id: str
    type: str
    source: str
    module: str
    name: str
    role: str | None = None


@dataclass(frozen=True, slots=True)
class FunctionEdge:
    source: str
    target: str
    type: str
    evidence: str


def _module_for_path(repo_root: Path, path: Path) -> str:
    rel = path.relative_to(repo_root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _function_id(module: str, name: str) -> str:
    return f"fn:{module}:{name}"


def _decision_role(module: str, name: str) -> str | None:
    roles = {
        (
            "backend.services.mission_composition.intent_interpreter",
            "_segment_clauses",
        ): "segments_text",
        (
            "backend.services.mission_composition.intent_interpreter",
            "_classify_clause",
        ): "classifies_materiality",
        (
            "backend.services.mission_composition.intent_interpreter",
            "interpret_instruction",
        ): "interprets_mission",
        (
            "backend.services.mission_composition.ability_vocab",
            "match_outcome_phrases",
        ): "maps_outcome",
        (
            "backend.services.mission_composition.ability_vocab",
            "phrase_maps_to_outcome",
        ): "maps_outcome",
        (
            "backend.services.mission_composition.interpretation.fuzzy",
            "fuzzy_outcome_candidates",
        ): "maps_fuzzy_outcome",
        (
            "backend.services.mission_composition.interpretation.normalize",
            "normalize_instruction_text",
        ): "normalizes_text",
    }
    return roles.get((module, name))


def _selected_python_files(repo_root: Path) -> list[Path]:
    root = repo_root / MISSION_COMPOSITION_ROOT
    files = {path for path in root.rglob("*.py") if "__pycache__" not in path.parts}
    files.update(repo_root / path for path in SELECTED_FILES if (repo_root / path).is_file())
    return sorted(files)


def _parse(path: Path, *, strict: bool = True) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        if strict:
            raise ValueError(f"Cannot observe Python symbols in {path}: {type(exc).__name__}: {exc}") from exc
        return None


@dataclass(frozen=True, slots=True)
class Symbol:
    node: Function
    qualified_name: str
    enclosing_function: str | None = None
    owner_class: str | None = None


def _symbols(tree: ast.Module) -> dict[str, Symbol]:
    """Collect top-level functions, class methods and lexical nested handlers."""
    result: dict[str, Symbol] = {}

    def add(node: Function, qualified: str, parent: str | None = None, owner: str | None = None) -> None:
        if qualified in result:
            raise ValueError(f"Ambiguous selected symbol: {qualified}")
        result[qualified] = Symbol(node, qualified, parent, owner)
        # PR584 observes directly declared nested handlers. Do not claim that
        # conditional or dynamically constructed bindings have been resolved.
        for child in node.body:
            if isinstance(child, FUNCTION_TYPES):
                add(child, f"{qualified}.{child.name}", parent=qualified)

    for item in tree.body:
        if isinstance(item, FUNCTION_TYPES):
            add(item, item.name)
        elif isinstance(item, ast.ClassDef):
            for child in item.body:
                if isinstance(child, FUNCTION_TYPES):
                    add(child, f"{item.name}.{child.name}", owner=item.name)
    return result


def _scope_nodes(body: list[ast.stmt]) -> list[ast.AST]:
    """Visit one lexical body without attributing nested bodies to its parent."""
    nodes: list[ast.AST] = []
    pending: list[ast.AST] = list(reversed(body))
    while pending:
        node = pending.pop()
        nodes.append(node)
        if not isinstance(node, (*FUNCTION_TYPES, ast.ClassDef, ast.Lambda)):
            pending.extend(reversed(list(ast.iter_child_nodes(node))))
    return nodes


def _aliases(tree: ast.Module) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    direct: dict[str, tuple[str, str]] = {}
    modules: dict[str, str] = {}
    for item in tree.body:
        if isinstance(item, ast.ImportFrom) and item.level == 0 and item.module:
            for alias in item.names:
                direct[alias.asname or alias.name] = (item.module, alias.name)
        elif isinstance(item, ast.Import):
            for alias in item.names:
                modules[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
    return direct, modules


def _attribute_path(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _attribute_path(node.value)
        return f"{parent}.{node.attr}" if parent else None
    return None


def _resolve_name(name: str, scope: Symbol | None, symbols: dict[str, Symbol]) -> str | None:
    """Resolve a named local handler only through its actual enclosing scopes."""
    current = scope
    while current is not None:
        candidate = f"{current.qualified_name}.{name}"
        if candidate in symbols:
            return candidate
        current = symbols.get(current.enclosing_function or "")
    return name if name in symbols else None


def _literal_string(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((keyword.value for keyword in call.keywords if keyword.arg == name), None)


def _render_edges(edges: set[FunctionEdge]) -> list[dict[str, str]]:
    return [
        {"from": edge.source, "to": edge.target, "type": edge.type, "evidence": edge.evidence}
        for edge in sorted(edges, key=lambda item: (item.source, item.target, item.type, item.evidence))
    ]


def collect_function_graph(repo_root: Path) -> tuple[list[dict[str, object]], list[dict[str, str]]]:
    """Return selected source symbols, route contracts and static relationships."""
    parsed: dict[str, tuple[str, ast.Module, dict[str, Symbol]]] = {}
    for path in _selected_python_files(repo_root):
        tree = _parse(path)
        assert tree is not None  # strict parser either returns a tree or raises
        module = _module_for_path(repo_root, path)
        parsed[module] = (path.relative_to(repo_root).as_posix(), tree, _symbols(tree))

    known = {
        (module, name): _function_id(module, name) for module, (_, _, symbols) in parsed.items() for name in symbols
    }
    nodes: list[dict[str, object]] = []
    edges: set[FunctionEdge] = set()
    for module, (source, tree, symbols) in parsed.items():
        direct, imports = _aliases(tree)
        for name, symbol in symbols.items():
            node_id = known[module, name]
            node: dict[str, object] = {
                "id": node_id,
                "type": "python_method" if symbol.owner_class else "python_function",
                "source": source,
                "module": module,
                "name": symbol.node.name,
                "qualified_name": name,
            }
            if symbol.owner_class:
                node["owner_class"] = symbol.owner_class
            if symbol.enclosing_function:
                node["enclosing_function"] = symbol.enclosing_function
            if role := _decision_role(module, symbol.node.name):
                node["decision_role"] = role
            nodes.append(node)
            edges.add(FunctionEdge(node_id, f"py:{module}", "defined_in", source))
            for call in _scope_nodes(symbol.node.body):
                if not isinstance(call, ast.Call):
                    continue
                callee = call.func
                target = None
                if isinstance(callee, ast.Name):
                    local = _resolve_name(callee.id, symbol, symbols)
                    target = known.get((module, local)) if local else known.get(direct.get(callee.id, ("", "")))
                elif isinstance(callee, ast.Attribute):
                    path = _attribute_path(callee)
                    if path:
                        head, _, tail = path.partition(".")
                        if head in {"self", "cls"} and symbol.owner_class:
                            target = known.get((module, f"{symbol.owner_class}.{tail}"))
                        elif head in imports:
                            owner, _, member = f"{imports[head]}.{tail}".rpartition(".")
                            target = known.get((owner, member))
                        elif head in direct:
                            owner, member = direct[head]
                            target = known.get((owner, f"{member}.{tail}")) or known.get((f"{owner}.{member}", tail))
                        elif head in {item.owner_class for item in symbols.values()}:
                            target = known.get((module, path))
                if target and target != node_id:
                    edges.add(FunctionEdge(node_id, target, "calls_function", source))

        # Observe the literal router prefix and handler decorators, as in PR584.
        prefix = ""
        for item in tree.body:
            if (
                isinstance(item, ast.Assign)
                and isinstance(item.value, ast.Call)
                and any(isinstance(target, ast.Name) and target.id == "router" for target in item.targets)
            ):
                prefix = _literal_string(_keyword(item.value, "prefix")) or ""
        for item in tree.body:
            if not isinstance(item, FUNCTION_TYPES):
                continue
            for decorator in item.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                if not isinstance(decorator.func.value, ast.Name) or decorator.func.value.id != "router":
                    continue
                if decorator.func.attr not in HTTP_METHODS:
                    continue
                relative = _literal_string(decorator.args[0] if decorator.args else _keyword(decorator, "path"))
                if relative is None:
                    continue
                method = decorator.func.attr.upper()
                path = f"{prefix}{relative}" or "/"
                route_id = f"route:{module}:{method}:{path}"
                nodes.append(
                    {
                        "id": route_id,
                        "type": "http_route",
                        "source": source,
                        "module": module,
                        "method": method,
                        "path": path,
                        "handler": item.name,
                    }
                )
                edges.add(FunctionEdge(route_id, known[module, item.name], "handled_by", source))
                edges.add(FunctionEdge(route_id, f"py:{module}", "declared_in", source))

        # Bind ActionDefinition handlers in their lexical scope, not by suffix
        # matching across unrelated registration functions.
        for scope, body in [(None, tree.body), *((symbol, symbol.node.body) for symbol in symbols.values())]:
            for item in _scope_nodes(body):
                if not isinstance(item, ast.Call):
                    continue
                constructor = _attribute_path(item.func)
                if not constructor or constructor.rsplit(".", 1)[-1] != "ActionDefinition":
                    continue
                action = _literal_string(_keyword(item, "name"))
                handler = _keyword(item, "handler")
                if not action or not isinstance(handler, ast.Name):
                    continue
                local = _resolve_name(handler.id, scope, symbols)
                target = known.get((module, local)) if local else known.get(direct.get(handler.id, ("", "")))
                if target:
                    edges.add(FunctionEdge(f"action:{action}", target, "implemented_by", source))

    return sorted(nodes, key=lambda node: str(node["id"])), _render_edges(edges)


def collect_function_test_edges(repo_root: Path, function_nodes: list[dict[str, object]]) -> list[dict[str, str]]:
    """Preserve imported-function edges and add directly resolved method references.

    Instance names are local to each test function; ambiguous rebindings are
    omitted rather than guessed. These are proof-selection hints, not results.
    """
    top_level = {
        (str(node["module"]), str(node["name"])): str(node["id"])
        for node in function_nodes
        if node.get("type") == "python_function" and "." not in str(node.get("qualified_name", node["name"]))
    }
    classes: dict[tuple[str, str], dict[str, str]] = {}
    for node in function_nodes:
        if node.get("type") == "python_method":
            classes.setdefault((str(node["module"]), str(node["owner_class"])), {})[str(node["name"])] = str(node["id"])

    edges: set[FunctionEdge] = set()
    for path in sorted((repo_root / "tests").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = _parse(path, strict=False)
        if tree is None:
            continue
        source = path.relative_to(repo_root).as_posix()
        test_id = f"test:{source}"
        global_classes: dict[str, dict[str, str]] = {}
        for item in tree.body:
            if isinstance(item, ast.ImportFrom) and item.level == 0 and item.module:
                for alias in item.names:
                    if methods := classes.get((item.module, alias.name)):
                        global_classes[alias.asname or alias.name] = methods
        for item in ast.walk(tree):
            if isinstance(item, ast.ImportFrom) and item.level == 0 and item.module:
                for alias in item.names:
                    if target := top_level.get((item.module, alias.name)):
                        edges.add(FunctionEdge(test_id, target, "tests_function", source))
        scopes = [tree.body, *(item.body for item in ast.walk(tree) if isinstance(item, FUNCTION_TYPES))]
        for body in scopes:
            local_classes = dict(global_classes)
            items = _scope_nodes(body)
            for item in items:
                if isinstance(item, ast.ImportFrom) and item.level == 0 and item.module:
                    for alias in item.names:
                        if methods := classes.get((item.module, alias.name)):
                            local_classes[alias.asname or alias.name] = methods
            bindings: dict[str, list[dict[str, str] | None]] = {}
            for item in items:
                if not isinstance(item, (ast.Assign, ast.AnnAssign)):
                    continue
                value = item.value
                methods = (
                    local_classes.get(value.func.id)
                    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                    else None
                )
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        bindings.setdefault(target.id, []).append(methods)
            for item in items:
                if not isinstance(item, ast.Attribute):
                    continue
                receiver = item.value
                methods = None
                if isinstance(receiver, ast.Name):
                    candidates = bindings.get(receiver.id)
                    if candidates is not None:
                        if candidates and all(candidate == candidates[0] for candidate in candidates):
                            methods = candidates[0]
                    else:
                        methods = local_classes.get(receiver.id)
                elif isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Name):
                    methods = local_classes.get(receiver.func.id)
                if methods and (target := methods.get(item.attr)):
                    edges.add(FunctionEdge(test_id, target, "tests_function", source))
    return _render_edges(edges)
