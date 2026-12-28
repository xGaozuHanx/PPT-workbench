"""AST-based architecture boundary, directory cleanliness, and acyclic DAG guardrails."""
from __future__ import annotations

import ast
import os
import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "artifacts",
    "data",
    "state_data",
    "docs",
    "tests",
    "scripts",
    "extras",
    "web",
}


def _is_type_checking_if(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _collect_project_graph() -> tuple[dict[str, str], dict[str, set[str]], dict[str, set[str]]]:
    """Return ``(module_to_relpath, internal_runtime_edges, all_runtime_imports)``."""
    py_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name.endswith(".py"):
                py_files.append(Path(dirpath) / name)

    module_to_path: dict[str, str] = {}
    path_to_module: dict[str, str] = {}
    for path in py_files:
        rel = path.relative_to(ROOT).as_posix()
        mod = ".".join(Path(rel).with_suffix("").parts)
        if mod.endswith(".__init__"):
            mod = mod[:-9]
        module_to_path[mod] = rel
        path_to_module[rel] = mod

    known_roots = {m.split(".")[0] for m in module_to_path}
    internal_edges: dict[str, set[str]] = defaultdict(set)
    all_imports: dict[str, set[str]] = defaultdict(set)

    for path in py_files:
        rel = path.relative_to(ROOT).as_posix()
        src = path_to_module[rel]
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))

        def _record(target: str) -> None:
            if not target:
                return
            all_imports[src].add(target)
            if target.split(".")[0] not in known_roots:
                return
            cand = target
            while cand and cand not in module_to_path:
                if "." not in cand:
                    break
                cand = cand.rsplit(".", 1)[0]
            if cand in module_to_path and cand != src:
                internal_edges[src].add(cand)

        def _walk(node: ast.AST) -> None:
            if _is_type_checking_if(node):
                for else_node in getattr(node, "orelse", ()):
                    _walk(else_node)
                return
            if isinstance(node, ast.Import):
                for alias in node.names:
                    _record(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    parts = src.split(".")
                    base = parts[: len(parts) - node.level + 1] if rel.endswith("__init__.py") else parts[: -node.level]
                    target = ".".join([p for p in base if p] + ([node.module] if node.module else []))
                else:
                    target = node.module or ""
                _record(target)
            for child in ast.iter_child_nodes(node):
                _walk(child)

        _walk(tree)

    return module_to_path, internal_edges, all_imports


def _find_sccs(nodes: set[str], edges: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def _strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in edges.get(v, ()):
            if w not in nodes:
                continue
            if w not in indices:
                _strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                sccs.append(sorted(comp))

    for node in sorted(nodes):
        if node not in indices:
            _strongconnect(node)
    return sccs


class ArchitectureBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module_to_path, cls.internal_edges, cls.all_imports = _collect_project_graph()

    def test_root_directory_contains_only_entry_script(self) -> None:
        root_pys = sorted(p.name for p in ROOT.glob("*.py"))
        self.assertEqual(root_pys, ["run_web.py"], f"Root directory should stay clean: {root_pys}")

    def test_entire_codebase_is_globally_acyclic_dag(self) -> None:
        all_mods = set(self.module_to_path.keys())
        sccs = _find_sccs(all_mods, self.internal_edges)
        self.assertEqual(sccs, [], f"Global circular dependencies detected across codebase: {sccs}")

    def test_core_package_has_no_upward_or_adapter_dependencies(self) -> None:
        forbidden = ("adapters", "engines", "workbench", "run_web")
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "core" and not mod.startswith("core."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if any(dep == p or dep.startswith(p + ".") for p in forbidden):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"core package layer violations: {violations}")

    def test_adapters_package_has_no_workbench_or_worker_dependencies(self) -> None:
        forbidden = ("workbench", "engines.register_worker", "engines.register_worker_pkg", "run_web")
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "adapters" and not mod.startswith("adapters."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if any(dep == p or dep.startswith(p + ".") for p in forbidden):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"adapters package upward dependencies: {violations}")

    def test_engines_do_not_depend_upward_on_workbench(self) -> None:
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "engines" and not mod.startswith("engines."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if dep == "workbench" or dep.startswith("workbench."):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"engines packages must not depend upward on workbench: {violations}")

    def test_storage_layer_has_no_upward_or_business_dependencies(self) -> None:
        forbidden_prefixes = (
            "workbench.api",
            "workbench.services",
            "workbench.jobs",
            "workbench.protocol",
            "workbench.browser",
            "engines",
            "adapters.icloud_auth_capture",
        )
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "workbench.storage" and not mod.startswith("workbench.storage."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if any(dep == p or dep.startswith(p + ".") for p in forbidden_prefixes):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"Storage layer upward dependencies found: {violations}")

    def test_services_layer_does_not_depend_on_api_or_fastapi_at_runtime(self) -> None:
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "workbench.services" and not mod.startswith("workbench.services."):
                continue
            for dep in sorted(self.all_imports.get(mod, ())):
                if dep == "fastapi" or dep.startswith("fastapi.") or dep == "workbench.api" or dep.startswith("workbench.api."):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"Services layer must be web-framework/API agnostic: {violations}")

    def test_protocol_layer_is_acyclic_and_zero_playwright(self) -> None:
        protocol_mods = {
            m for m in self.module_to_path if m == "workbench.protocol" or m.startswith("workbench.protocol.")
        }
        sccs = _find_sccs(protocol_mods, self.internal_edges)
        self.assertEqual(sccs, [], f"Circular dependencies inside workbench.protocol: {sccs}")

        forbidden = ("playwright", "workbench.api", "workbench.services", "workbench.jobs", "workbench.browser")
        violations: list[str] = []
        for mod in sorted(protocol_mods):
            for dep in sorted(self.all_imports.get(mod, ())):
                if any(dep == p or dep.startswith(p + ".") for p in forbidden):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"Protocol layer boundary violations: {violations}")

    def test_hero_sms_family_is_acyclic_dag(self) -> None:
        hero_mods = {
            m for m in self.module_to_path if m == "adapters.hero_sms" or m.startswith("adapters.hero_sms_")
        }
        self.assertGreaterEqual(len(hero_mods), 5)
        sccs = _find_sccs(hero_mods, self.internal_edges)
        self.assertEqual(sccs, [], f"Circular dependencies inside hero_sms family: {sccs}")

    def test_token_checker_family_is_acyclic_dag(self) -> None:
        tc_mods = {
            m for m in self.module_to_path if m == "adapters.token_checker" or m.startswith("adapters.token_checker_")
        }
        self.assertGreaterEqual(len(tc_mods), 3)
        sccs = _find_sccs(tc_mods, self.internal_edges)
        self.assertEqual(sccs, [], f"Circular dependencies inside token_checker family: {sccs}")

    def test_account_io_does_not_depend_on_paylink_core(self) -> None:
        deps = self.internal_edges.get("adapters.account_io", set())
        bad = [d for d in sorted(deps) if d.startswith(("engines.paylink_core", "engines.paylink_engine"))]
        self.assertEqual(bad, [], f"adapters.account_io must not depend on paylink: {bad}")

    def test_device_auth_utils_is_stdlib_only(self) -> None:
        stdlib = getattr(sys, "stdlib_module_names", set()) | {"__future__"}
        imports = self.all_imports.get("core.device_auth_utils", set())
        non_stdlib = sorted(imp for imp in imports if imp.split(".")[0] not in stdlib)
        self.assertEqual(non_stdlib, [], f"core.device_auth_utils must remain stdlib-only: {non_stdlib}")

    def test_chatgpt_http_transport_stays_below_engines(self) -> None:
        forbidden = (
            "engines",
            "adapters.token_checker",
            "adapters.token_checker_v4",
            "adapters.token_checker_common",
            "workbench",
        )
        deps = self.internal_edges.get("adapters.chatgpt_http_transport", set())
        bad = [d for d in sorted(deps) if any(d == p or d.startswith(p + ".") for p in forbidden)]
        self.assertEqual(bad, [], f"adapters.chatgpt_http_transport must stay below engines: {bad}")

    def test_protocol_login_core_does_not_depend_on_paylink_or_register_worker(self) -> None:
        forbidden = (
            "engines.paylink_core",
            "engines.paylink_core_pkg",
            "engines.paylink_engine",
            "engines.register_worker",
            "engines.register_worker_pkg",
        )
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "engines.protocol_login_core" and not mod.startswith("engines.protocol_login_core."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if any(dep == p or dep.startswith(p + ".") for p in forbidden):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"protocol_login_core upward/lateral leaks: {violations}")

    def test_paylink_core_pkg_does_not_depend_on_facade_or_paylink_engine(self) -> None:
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "engines.paylink_core_pkg" and not mod.startswith("engines.paylink_core_pkg."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if dep == "engines.paylink_core" or dep == "engines.paylink_engine" or dep.startswith("engines.paylink_engine."):
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"paylink_core_pkg reverse dependencies: {violations}")

    def test_paylink_engine_does_not_depend_on_paylink_core_facade(self) -> None:
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "engines.paylink_engine" and not mod.startswith("engines.paylink_engine."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if dep == "engines.paylink_core":
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"paylink_engine must not import engines.paylink_core facade: {violations}")

    def test_register_worker_pkg_does_not_depend_on_register_worker_facade(self) -> None:
        violations: list[str] = []
        for mod in sorted(self.module_to_path):
            if mod != "engines.register_worker_pkg" and not mod.startswith("engines.register_worker_pkg."):
                continue
            for dep in sorted(self.internal_edges.get(mod, ())):
                if dep == "engines.register_worker":
                    violations.append(f"{mod} -> {dep}")
        self.assertEqual(violations, [], f"register_worker_pkg must not import register_worker facade: {violations}")

    def test_worker_state_and_components_stay_decoupled_from_facade(self) -> None:
        self.assertEqual(self.internal_edges.get("engines.register_worker_pkg.state", set()), set())
        comp_deps = self.internal_edges.get("engines.register_worker_pkg.components", set())
        self.assertEqual(comp_deps, {"engines.register_worker_pkg.state"})

    def test_all_api_routes_do_not_spawn_thread_pools(self) -> None:
        violations: list[str] = []
        for path in sorted((ROOT / "workbench" / "api").glob("routes_*.py")):
            text = path.read_text(encoding="utf-8")
            if "ThreadPoolExecutor" in text:
                violations.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(
            violations,
            [],
            f"All workbench/api/routes_*.py must delegate concurrency to workbench/services: {violations}",
        )


if __name__ == "__main__":
    unittest.main()
