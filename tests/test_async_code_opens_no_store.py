"""No async function of the API or the manager uses the database itself (FOR-377).

An async function runs on the dashboard's event loop with every other request,
so a slow statement in one, or a pool with no connection free, stops them all.
Such reads were found by reading twice (FOR-F345, FOR-F362). This test reads
every async function under ``foreman/api`` and ``foreman/manager`` instead: the
routes, the streams nested in them, their dependencies and the middleware.

It fails when one of them, by itself,

- calls something that opens a store, directly or through the plain functions
  it calls (followed by name, through imports and through names given to it,
  such as a router's ``with_api = ctx.with_api``), or
- uses a store it holds: calls a method of ``store``, or hands ``store`` to a call.

What it hands to a worker thread (``run_in_threadpool(_read, token)``) it does
not call, so that passes. So does a plain ``def`` route, which the server runs on a
worker thread. What cannot be seen by name (a store under another name, a
function handed over as an argument) is for the tests that watch the connection
(``test_live_updates_off_the_loop.py``, ``test_manager_chat_off_the_loop.py``).
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path

import pytest

from foreman.api.app import create_dashboard_app

ROOT = Path(__file__).resolve().parent.parent
SCANNED = ("foreman/api", "foreman/manager")

#: What opens a database connection when it is called.
OPENERS = {
    ("foreman.store", "ForemanStore"),
    ("foreman.store.postgres", "PostgresConnection"),
    ("foreman.store.postgres", "ChangeListener"),
}

Function = ast.FunctionDef | ast.AsyncFunctionDef


def own_calls(function: ast.AST) -> Iterator[ast.Call]:
    """The calls a function makes itself, not those of the functions and lambdas inside it."""

    waiting = list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            yield node
        waiting.extend(ast.iter_child_nodes(node))


class Module:
    def __init__(self, name: str, source: str, *, package: bool = False) -> None:
        self.name = name
        self.tree = ast.parse(source)
        self._package = name if package else name.rpartition(".")[0]

    @cached_property
    def functions(self) -> dict[str, list[Function]]:
        found: dict[str, list[Function]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.setdefault(node.name, []).append(node)
        return found

    @cached_property
    def assigned(self) -> dict[str, list[ast.expr]]:
        """What each name is assigned, anywhere in the module: ``with_api = ctx.with_api``."""

        found: dict[str, list[ast.expr]] = {}

        def assign(target: ast.expr, value: ast.expr) -> None:
            if isinstance(target, ast.Name):
                found.setdefault(target.id, []).append(value)
            elif isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple):
                for one, its_value in zip(target.elts, value.elts):
                    assign(one, its_value)

        for node in ast.walk(self.tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    assign(target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                assign(node.target, node.value)
        return found

    @cached_property
    def imports(self) -> dict[str, tuple[str, str]]:
        """Each imported name: the module it comes from and its name there."""

        found = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = self._package.split(".")
                    parts = parts[: len(parts) - node.level + 1]
                    base = ".".join([*parts, *([base] if base else [])])
                for alias in node.names:
                    found[alias.asname or alias.name] = (base, alias.name)
        return found


class Code:
    """Foreman's modules, read when they are first needed."""

    def __init__(self) -> None:
        self._modules: dict[str, Module | None] = {}
        self._opens: dict[tuple[Module, str], bool] = {}
        self._opening_methods: set[str] = set()
        self._find_opening_methods()

    def module(self, name: str) -> Module | None:
        if name not in self._modules:
            path = ROOT / Path(*name.split("."))
            package = path.is_dir()
            file = path / "__init__.py" if package else path.with_suffix(".py")
            known = name.startswith("foreman") and file.is_file()
            self._modules[name] = Module(name, file.read_text(), package=package) if known else None
        return self._modules[name]

    @cached_property
    def scanned(self) -> list[Module]:
        names = [
            ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
            for folder in SCANNED
            for path in sorted((ROOT / folder).rglob("*.py"))
        ]
        return [module for name in names if (module := self.module(name)) is not None]

    def _find_opening_methods(self) -> None:
        """The plain methods of the scanned classes that open a store (``ctx.with_store``).

        A method may open one through another, so they are looked for until no more are found.
        """

        while True:
            found = {
                item.name
                for module in self.scanned
                for node in ast.walk(module.tree)
                if isinstance(node, ast.ClassDef)
                for item in node.body
                if isinstance(item, ast.FunctionDef)
                and any(self.opening(module, call.func) for call in own_calls(item))
            }
            self._opens.clear()  # Answered while fewer methods were known.
            if found <= self._opening_methods:
                return
            self._opening_methods |= found

    def opens(self, module: Module, name: str) -> bool:
        """Whether calling what ``name`` means in this module opens a store."""

        key = (module, name)
        if key not in self._opens:
            self._opens[key] = False  # A function that calls itself is being answered already.
            self._opens[key] = (
                self.imported_opens(*module.imports[name])
                if name in module.imports
                else (module.name, name) in OPENERS
                or any(
                    self.opening(module, call.func)
                    for function in module.functions.get(name, [])
                    if isinstance(function, ast.FunctionDef)
                    for call in own_calls(function)
                )
                or any(self.opening(module, value) for value in module.assigned.get(name, []))
            )
        return self._opens[key]

    def imported_opens(self, module_name: str, name: str) -> bool:
        if (module_name, name) in OPENERS:
            return True
        module = self.module(module_name)
        return module is not None and self.opens(module, name)

    def opening(self, module: Module, called: ast.expr) -> bool:
        """Whether calling this expression opens a store."""

        if isinstance(called, ast.Name):
            return self.opens(module, called.id)
        if isinstance(called, ast.Attribute):
            if isinstance(called.value, ast.Name) and called.value.id in module.imports:
                package, name = module.imports[called.value.id]
                return self.imported_opens(f"{package}.{name}", called.attr)
            return called.attr in self._opening_methods
        if isinstance(called, ast.Lambda):
            return any(self.opening(module, call.func) for call in own_calls(called))
        if isinstance(called, ast.Call) and ast.unparse(called.func) in ("partial", "functools.partial"):
            return bool(called.args) and self.opening(module, called.args[0])
        return False

    def faults(self, module: Module) -> list[str]:
        """What the async functions of a module do with the database on the event loop."""

        found = []
        for functions in module.functions.values():
            for function in functions:
                if not isinstance(function, ast.AsyncFunctionDef):
                    continue
                for call in own_calls(function):
                    if self.opening(module, call.func) or _uses_a_store(call):
                        found.append(
                            f"{module.name}:{call.lineno} {function.name}: {ast.unparse(call.func)}(...)"
                        )
        return sorted(found)


def _is_store(node: ast.AST) -> bool:
    name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""
    return name.lstrip("_") == "store"


def _uses_a_store(call: ast.Call) -> bool:
    given = [*call.args, *(keyword.value for keyword in call.keywords)]
    return (isinstance(call.func, ast.Attribute) and _is_store(call.func.value)) or any(map(_is_store, given))


@pytest.fixture(scope="module")
def code() -> Code:
    return Code()


def test_no_async_function_uses_the_database_on_the_event_loop(code: Code) -> None:
    faults = [fault for module in code.scanned for fault in code.faults(module)]
    assert faults == [], (
        "these run on the dashboard's event loop: make the route a plain `def`, or run the "
        "call on a worker thread (run_in_threadpool, foreman.store.thread.StoreThread)"
    )


def test_every_async_route_of_the_dashboard_is_read(code: Code, database: str) -> None:
    read = {
        (module.name, name)
        for module in code.scanned
        for name, functions in module.functions.items()
        if any(isinstance(function, ast.AsyncFunctionDef) for function in functions)
    }

    def endpoints(routes: list) -> Iterator:
        for route in routes:
            if hasattr(route, "endpoint"):
                yield route.endpoint
            yield from endpoints(getattr(route, "routes", None) or [])

    found = {
        (endpoint.__module__, endpoint.__name__)
        for endpoint in endpoints(create_dashboard_app(database).routes)
        if inspect.iscoroutinefunction(endpoint) and endpoint.__module__.startswith("foreman")
    }
    assert ("foreman.api.app", "dashboard_shell") in found
    assert found <= read


ROUTER = """
from functools import partial
from starlette.concurrency import run_in_threadpool
from ...store import ForemanStore
from ..context import ApiContext, open_store
from .. import context

def _found(ctx, project_id):
    with open_store(ctx.db_path) as store:
        return store.get_project(project_id)

def _found_further(ctx, project_id):
    return _found(ctx, project_id)

def _found_by_method(ctx, project_id):
    return ctx.with_api(lambda api: api.projects.get_project(project_id))

def build_router(ctx, router):
    with_api = ctx.with_api
    with_store = ctx.with_store
    again = with_api
    read = lambda: with_store(lambda store: None)
    bound = partial(_found, ctx)
"""


@pytest.mark.parametrize(
    "body",
    [
        "with open_store(ctx.db_path) as store: pass",
        "ForemanStore(ctx.db_path)",
        "context.open_shared_store(ctx.db_path)",
        "ctx.with_store(lambda store: None)",
        "with_api(lambda api: api.projects.get_project('p1'))",
        "with_store(lambda store: None)",
        "again(lambda api: None)",
        "read()",
        "bound('p1')",
        "_found_further(ctx, 'p1')",
        "_found_by_method(ctx, 'p1')",
        "store.get_project('p1')",
        "events(store=store)",
    ],
)
def test_it_sees_a_store_used_on_the_event_loop(code: Code, body: str) -> None:
    route = f"    async def route():\n        {body}\n"
    stream = f"    def route():\n        async def _stream():\n            {body}\n"
    for written in (route, stream):
        assert len(code.faults(Module("foreman.api.routers.example", ROUTER + written))) == 1, written


@pytest.mark.parametrize(
    "module, route, uses",
    [
        ("projects", "stream_project_events", "with_api"),
        ("sprints", "stream_sprint_events", "with_api"),
        ("access", "list_tokens", "with_store"),
        ("meta", "meta_message", "open_store"),
        ("meta", "meta_supervise", "open_store"),
    ],
)
def test_it_names_a_real_route_that_is_made_async_again(code: Code, module: str, route: str, uses: str) -> None:
    name = f"foreman.api.routers.{module}"
    source = (ROOT / "foreman/api/routers" / f"{module}.py").read_text()
    plain = f"    def {route}("
    assert source.count(plain) == 1
    assert code.faults(Module(name, source)) == []
    faults = code.faults(Module(name, source.replace(plain, f"    async def {route}(")))
    assert any(f" {route}: {uses}(...)" in fault for fault in faults), faults


@pytest.mark.parametrize(
    "written",
    [
        "    async def route():\n        await run_in_threadpool(_found, ctx, 'p1')\n",
        "    def route():\n        return _found(ctx, 'p1')\n",
        "    async def route():\n        await run_in_threadpool(with_api, lambda api: api.projects.get_project('p1'))\n",
        "    async def route():\n        await run_in_threadpool(ctx.with_store, lambda store: store.get_project('p1'))\n",
        "    async def route():\n        def read():\n            return _found(ctx, 'p1')\n        await run_in_threadpool(read)\n",
    ],
)
def test_it_passes_what_runs_on_a_worker_thread(code: Code, written: str) -> None:
    assert code.faults(Module("foreman.api.routers.example", ROUTER + written)) == []
