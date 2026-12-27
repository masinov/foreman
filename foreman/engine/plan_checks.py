"""Finding a plan's test checks in the reports of the test step (ADR the-plans-checks-are-in-the-test-report).

A plan says ``tests/test_a.py::ShopTests::test_x``; a JUnit report says a
``classname`` and a ``name``, and each tool writes them its own way:

- pytest: the dotted path of the module and the classes, from the root it ran
  at (``tests.test_a.ShopTests``), and the function with its parameters
  (``test_x[1-a]``);
- unittest-xml-reporting: the same, from the directory it discovered in, so
  often without the first folders (``test_a.ShopTests``); a failed or skipped
  subtest is a case of its own (``test_x (i=1)``);
- vitest (and Playwright): the file's path from the root it ran at, which may
  be a folder of the repository, and the titles joined (``Shop > adds 1 to 2``).

So a name that is only written differently is not taken for a check that did
not run. Three things are known before a report is read, and bound what is
kept of it: the names the plan gives, the text of the file each is in (as
committed), and the repository's files. A check is ``absent`` only when it is
certain: its file is there, the reports' cases can be traced to files of the
repository, the whole name, its classes or describes too, is one the file has,
and no case that ran could be it under another class or title. Where one of
these does not hold Foreman cannot tell, and says so (``not_matched``).

A file that could not be loaded (a missing import) is one failed case of the
file's own name, whatever the tool: every check in it failed.

The same names are looked for in the run made before the work
(:meth:`PlanChecks.value_before`), where each must fail. There the planner can
still correct a name, so one that is not the test's is not let through.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..domain.facts import Fact
from ..domain.frozen import normal_path
from ..domain.models import Event, Run
from ..domain.plan_checks import ABSENT, FAILED, NOT_MATCHED, PASSED, SKIPPED, overall
from ..domain.plan_checks_before import NOT_ON_RECORD, NOT_RUN, PLAN_CHECKS_BEFORE
from ..domain.plan_checks_before import overall as overall_before
from .plan import latest_plan, named_test_file

#: How much of a check's own words the record keeps.
MAX_HOW_CHARS = 300

_PYTHON = (".py",)
_SCRIPT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte")

_REPORT_HELP = (
    "have the project's test_command write JUnit XML reports to $FOREMAN_TEST_REPORT_DIR "
    "(MANUAL, \"How many tests ran\")"
)


@dataclass(frozen=True, slots=True)
class Case:
    """One ``<testcase>`` of a report."""

    suite: str
    name: str
    #: The ``file`` attribute, which some tools write.
    file: str
    #: ``passed``, ``failed`` or ``skipped``.
    outcome: str
    #: The type a ``<skipped>`` gives: an expected failure is written as one.
    skipped_as: str = ""
    #: What the test runner says of a failed one, its end when it is long.
    failure: str = ""


# ── the names a check gives ──────────────────────────────────────────────


def _made_from(name: str, written: str) -> bool:
    """Whether ``name`` is one `parameterized` or `ddt` makes of ``written``: ``X_0``, ``X_1_suffix``."""

    return re.fullmatch(re.escape(written) + r"_\d+(_.*)?", name) is not None


class _PythonFile:
    """The tests a Python file has, and in which classes, as its text says."""

    def __init__(self, source: str, path: str) -> None:
        self.module = posixpath.splitext(posixpath.basename(path))[0]
        self.functions = frozenset(_PYTHON_DEF.findall(source))
        self.classes = frozenset(_PYTHON_CLASS.findall(source))
        #: The functions of each class, by its path (``("TestShop", "TestCart")``).
        self._methods: dict[tuple[str, ...], set[str]] = {}
        #: The names each class's bases are written with, by the class's own name.
        self._bases: dict[str, set[str]] = {}
        try:
            self._read(ast.parse(source), ())
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            # Which class has which test is not known, so no name with a class is certain.
            self._methods.clear()

    def _read(self, node: ast.AST, inside: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                path = (*inside, child.name)
                self._methods.setdefault(path, set())
                self._bases.setdefault(child.name, set()).update(
                    part.id if isinstance(part, ast.Name) else part.attr
                    for base in child.bases
                    for part in ast.walk(base)
                    if isinstance(part, (ast.Name, ast.Attribute))
                )
                self._read(child, path)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if inside:
                    self._methods[inside].add(child.name)
            elif isinstance(child, (ast.stmt, ast.ExceptHandler)):
                self._read(child, inside)

    def _ancestors(self, name: str) -> set[str]:
        found: set[str] = set()
        left = [name]
        while left:
            new = self._bases.get(left.pop(), set()) - found
            found |= new
            left.extend(new)
        return found

    def has(self, classes: tuple[str, ...], function: str | None) -> bool:
        """Whether the file has this class, and this test in it or in a class of the file it inherits from."""

        if not classes:
            return function in self.functions
        paths = [path for path in self._methods if path[-len(classes) :] == classes]
        if function is None or not paths:
            return bool(paths)
        inherited = self._ancestors(classes[-1])
        return any(
            function in methods for path, methods in self._methods.items() if path in paths or path[-1] in inherited
        )

    def is_class(self, reported: str, name: str) -> bool:
        """Whether a report's class is ``name``, or one made from it with parameters."""

        return reported == name or (reported not in self.classes and _made_from(reported, name))

    def could_be(self, suite: tuple[str, ...], name: str) -> bool:
        """Whether the class of a case may stand for the file's class ``name``.

        One that inherits from it may, and one the file's text does not have
        (made as it runs). Another class of the file is another class.
        """

        reported = suite[-1]
        if reported == self.module:
            return False
        written = [own for own in self.classes if self.is_class(reported, own)]
        return not written or any(name in self._ancestors(own) for own in written)


@dataclass(frozen=True, slots=True)
class _PythonName:
    classes: tuple[str, ...]
    #: None for a whole class.
    function: str | None
    parameters: str = ""
    #: Whether the file has a test, or a class, of this whole name.
    in_file: bool = False
    file: _PythonFile = field(default_factory=lambda: _PythonFile("", ""), compare=False, repr=False)

    def text(self) -> str:
        return "::".join([*self.classes, *([self.function] if self.function else [])]) + self.parameters

    def matches(self, case: Case) -> str | None:
        """``exact``, ``other`` (another set of parameters than the one named), ``near`` or None.

        ``near`` is the same test under a class that may be the one named.
        """

        suite = tuple(case.suite.split("."))
        if self.function is None:
            if any(self._classes_are(suite[at : at + len(self.classes)]) for at in range(len(suite))):
                return "exact"
            if self.in_file:
                return "near" if self.file.could_be(suite, self.classes[-1]) else None
            return "near" if any(self.file.is_class(part, self.classes[-1]) for part in suite) else None
        found = re.match(r"\w+", case.name)
        base = found.group() if found else ""
        if base != self.function and (base in self.file.functions or not _made_from(base, self.function)):
            return None
        if self.classes and not self._classes_are(suite[-len(self.classes) :]):
            return "near" if not self.in_file or self.file.could_be(suite, self.classes[-1]) else None
        if self.parameters and case.name[len(base) :].strip() != self.parameters:
            return "other"
        return "exact"

    def _classes_are(self, reported: tuple[str, ...]) -> bool:
        return len(reported) == len(self.classes) and all(map(self.file.is_class, reported, self.classes))

    def is_absent(self, near: int) -> bool:
        """Whether the test certainly did not run, when no case is it and ``near`` ones may be."""

        return self.in_file and not near


@dataclass(frozen=True, slots=True)
class _TitleName:
    titles: tuple[str, ...]
    #: Whether it is a ``describe``'s: every test in it.
    group: bool = False
    #: Whether the file has this very title: one that only fits a parametrised title may be another's.
    in_file: bool = False
    #: How many times the file has the last title; 0 when it does not have the titles before it.
    written: int = 0
    #: The same without a remark in brackets at its end, which may be the planner's or the title's.
    or_titles: tuple[str, ...] = ()

    def text(self) -> str:
        return " > ".join(self.titles)

    def matches(self, case: Case) -> str | None:
        """``exact`` when the case's titles end with the last one named, and have the others before it, in order.

        ``near`` when only the last one fits: it ran under other titles than those named.
        """

        titles = _titles(case.name)
        forms = [form for form in (self.titles, self.or_titles) if form]
        if any(self._fits(form, titles) for form in forms):
            return "exact"
        return "near" if any(self._fits(form[-1:], titles) for form in forms) else None

    def is_absent(self, near: int) -> bool:
        """Whether the test certainly did not run, when no case is it and ``near`` ones may be.

        The text does not say which ``describe`` a test is in. But when fewer
        cases ran than the title is written times, one of them did not run.
        """

        return self.in_file and near < self.written

    def _fits(self, form: tuple[str, ...], titles: tuple[str, ...]) -> bool:
        wanted = list(form)
        if not self.group:
            if not titles or not _title_matches(wanted.pop(), titles[-1]):
                return False
            titles = titles[:-1]
        rest = iter(titles)
        return all(any(_title_matches(want, title) for title in rest) for want in wanted)


_Name = _PythonName | _TitleName

#: What separates titles, as a report or a planner writes it.
_TITLE_SEPARATOR = re.compile(r"\s*(?:::|›|→)\s*|\s+>\s+")
#: What a parametrised title has in place of each value: printf's marks, ``$name`` and ``${name}``.
_PLACEHOLDER = re.compile(r"%[sdifjoOc#$]|\$\{[^}]*\}|\$[A-Za-z_#][\w.]*")


def _titles(text: str) -> tuple[str, ...]:
    parts = (" ".join(part.strip(" `'\"").split()) for part in _TITLE_SEPARATOR.split(text))
    return tuple(part for part in parts if part)


def _title_matches(wanted: str, title: str) -> bool:
    """Whether ``title`` is ``wanted``, whose placeholders stand for any text. Linear in both."""

    wanted, title = wanted.casefold(), title.casefold()
    if wanted == title:
        return True
    first, *others = _PLACEHOLDER.split(wanted)
    if not others or not title.startswith(first):
        return False
    at = len(first)
    for literal in others[:-1]:
        found = title.find(literal, at)
        if found < 0:
            return False
        at = found + len(literal)
    return len(title) - len(others[-1]) >= at and title.endswith(others[-1])


_PYTHON_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)", re.M)
_PYTHON_CLASS = re.compile(r"^\s*class\s+(\w+)", re.M)
_READS_AS_TEST = re.compile(r"test(_|[A-Z0-9])")
_PYTHON_TOKEN = re.compile(r"[A-Za-z_]\w*(?:(?:::|\.)[A-Za-z_]\w*)*(\[[^\s`]*\])?")


def _python_names(rest: str, source: str, path: str) -> tuple[_PythonName, ...]:
    """The tests ``rest`` names; none for the whole file.

    The first word after ``::`` is a name, whatever it is. Any other word is
    one only when it is a test of the file, or, with no name yet, reads as a
    test's or a test class's: the rest is prose.
    """

    file = _PythonFile(source, path)
    names: dict[_PythonName, None] = {}
    named_first = rest.lstrip(" `'\"").startswith("::")
    for number, token in enumerate(_PYTHON_TOKEN.finditer(rest)):
        parameters = token.group(1) or ""
        parts = re.split(r"::|\.", token.group()[: -len(parameters) or None])
        if file.module in parts[:-1]:
            parts = parts[parts.index(file.module) + 1 :]
        *before, last = parts
        first = number == 0 and named_first
        if last in file.classes:
            if first or (not names and "test" in last.casefold()):
                named = (*before, last)
                names[_PythonName(named, None, in_file=file.has(named, None), file=file)] = None
        elif first or (
            last.startswith("test") if last in file.functions else not names and _READS_AS_TEST.match(last)
        ):
            named = tuple(before)
            names[_PythonName(named, last, parameters, in_file=file.has(named, last), file=file)] = None
    return tuple(names)


_SCRIPT_TITLE = re.compile(
    r"(?<![.\w])(describe|suite|it|test)(?:\s*\.\s*\w+)*\s*(?:\((?:[^()]|\([^()]*\))*\)\s*|`[^`]*`\s*)?"
    r"\(\s*(?:\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`)"
)


def _script_titles(source: str) -> tuple[dict[str, bool], Counter[tuple[str, bool]]]:
    """The titles written in a test file, each with whether it is a ``describe``'s.

    And how many times each last title is written, a test's and a ``describe``'s apart.
    """

    found: dict[str, bool] = {}
    written: Counter[tuple[str, bool]] = Counter()
    for match in _SCRIPT_TITLE.finditer(source):
        text = re.sub(r"\\(.)", r"\1", next(filter(None, match.groups()[1:]), ""))
        title = " ".join(text.split())
        if title:
            group = match.group(1) in ("describe", "suite")
            found[title] = group and found.get(title, True)
            written["".join(_titles(title)[-1:]).casefold(), group] += 1
    return found, written


def _script_names(rest: str, source: str) -> tuple[_TitleName, ...]:
    """The tests ``rest`` names; none for the whole file."""

    in_file, times = _script_titles(source)
    parts = {part for title in in_file for part in _titles(title)}

    def name_of(titles: tuple[str, ...], group: bool) -> _TitleName:
        known = all(any(_title_matches(part, before) for part in parts) for before in titles[:-1])
        written = times[titles[-1].casefold(), group] if known else 0
        return _TitleName(titles, group=group, in_file=True, written=written)

    rest = rest.strip().lstrip(" `'\"")
    written_as_a_name = rest.startswith(":")
    rest = rest.lstrip(":")
    asked = _titles(rest)
    if not asked:
        return ()
    # The tests' after the describes', so that a title both have is a test's.
    last = {
        "".join(_titles(title)[-1:]).casefold(): group
        for title, group in sorted(in_file.items(), key=lambda item: not item[1])
    }
    bare = _titles(re.sub(r"\s*\([^()]*\)[\s.`'\"]*$", "", rest))
    for form in filter(None, (asked, bare)):
        if form[-1].casefold() in last:
            return (name_of(form, last[form[-1].casefold()]),)
    # One case of a parametrised title. A title that is all placeholders is like any other, and says nothing.
    if any(
        _PLACEHOLDER.sub("", title).strip() and _title_matches(title, form[-1])
        for title in last
        for form in filter(None, (asked, bare))
    ):
        return (_TitleName(asked, or_titles=bare),)
    # The name with other words around it: the titles of the file it has, the longest first.
    text, names = " ".join(rest.split()), list[_TitleName]()
    for title, group in sorted(in_file.items(), key=lambda item: (item[1], -len(item[0]))):
        written = re.compile(rf"(?<!\w){re.escape(title)}(?!\w)", re.I)
        if (group and names) or not written.search(text):
            continue
        text = written.sub("\0", text)
        names.append(name_of(_titles(title), group))
    if names:
        return tuple(names)
    return (_TitleName(asked),) if written_as_a_name else ()


# ── the file a case is of ────────────────────────────────────────────────


def _parts(path: str) -> tuple[str, ...]:
    return tuple(posixpath.splitext(path)[0].split("/"))


def _ends(path: str, end: str) -> bool:
    return path == end or path.endswith("/" + end)


class _Tree:
    """The repository's files, as a report's cases may name them."""

    def __init__(self, files: Iterable[str]) -> None:
        self.modules: dict[str, list[tuple[str, ...]]] = {}
        self.by_name: dict[str, list[str]] = {}
        for path in files:
            self.by_name.setdefault(posixpath.basename(path), []).append(path)
            if path.endswith(_PYTHON):
                parts = _parts(path)
                self.modules.setdefault(parts[-1], []).append(parts)

    def has(self, path: str) -> bool:
        return path in self.by_name.get(posixpath.basename(path), ())

    def others_named(self, path: str, end: tuple[str, ...]) -> bool:
        """Whether a module other than ``path`` ends with ``end``."""

        own = _parts(path)
        return any(m != own and m[-len(end) :] == end for m in self.modules.get(end[-1], ()))

    def others_ending(self, path: str, end: str) -> bool:
        return any(p != path and _ends(p, end) for p in self.by_name.get(posixpath.basename(end), ()))

    def traces(self, case: Case, endings: Sequence[str]) -> bool:
        """Whether the case can be traced to any file of the repository of these ``endings``."""

        if endings == _PYTHON:
            suite = tuple(case.suite.split("."))
            for at, part in enumerate(suite, start=1):
                if any(m[-at:] == suite[:at] for m in self.modules.get(part, ())):
                    return True
        return any(
            written.endswith(tuple(endings))
            and any(_ends(p, written) or _ends(written, p) for p in self.by_name.get(posixpath.basename(written), ()))
            for written in _paths_of(case)
        )


def _paths_of(case: Case) -> list[str]:
    return [normal_path(text) for text in (case.file, case.suite) if text]


def _is_whole_file(case: Case, path: str, tree: _Tree) -> str | None:
    """Whether a case says that the file ``path`` itself could not be loaded: as :func:`_is_of` answers.

    pytest names the module in ``name`` with no class, unittest gives it the
    class ``_FailedTest``, and vitest writes the file's path as both.
    """

    if case.outcome != FAILED:
        return None
    if path.endswith(_PYTHON):
        if case.suite and not case.suite.endswith("._FailedTest"):
            return None
        return _is_of(Case(case.name, "", "", FAILED), path, tree)
    return _is_of(case, path, tree) if case.name and case.name in (case.suite, case.file) else None


def _is_of(case: Case, path: str, tree: _Tree) -> str | None:
    """Whether a case is of the file ``path``: ``yes``, ``maybe`` (another file fits as well), or None."""

    if path.endswith(_PYTHON):
        suite, module = tuple(case.suite.split(".")), _parts(path)
        size = len(module)
        if suite[:size] == module:
            return "yes"
        # Folders before it: `--junitprefix`, or a root above the repository.
        for at in range(1, len(suite) - size + 1 if size > 1 else 1):
            if suite[at : at + size] == module and not tree.others_named(path, suite[: at + size]):
                return "yes"
        # Folders left out: the tool ran, or discovered, below the repository's root.
        for left_out in range(1, size):
            end = module[left_out:]
            if suite[: len(end)] != end:
                continue
            written = normal_path(case.file) if case.file else ""
            if written and (written == path or _ends(written, path)):
                return "yes"
            if written and not _ends(path, written) and _parts(written)[-len(end) :] == end and tree.has(written):
                return None
            return "maybe" if tree.others_named(path, end) else "yes"
    for written in _paths_of(case):
        if _ends(written, path):
            return "yes"
        if _ends(path, written):
            return "maybe" if tree.others_ending(path, written) else "yes"
    return None


# ── looking the checks up ────────────────────────────────────────────────


@dataclass(slots=True)
class _Seen:
    """How the cases of one name, or of one file, ended."""

    passed: int = 0
    failed: int = 0
    skipped: int = 0
    #: Whether a skipped one is an expected failure.
    expected_failure: bool = False
    #: What the first failed one says.
    failure: str = ""

    def add(self, case: Case) -> None:
        self.failure = self.failure or case.failure
        setattr(self, case.outcome, getattr(self, case.outcome) + 1)
        self.expected_failure |= "xfail" in case.skipped_as.casefold()

    def join(self, other: "_Seen") -> None:
        self.passed += other.passed
        self.failed += other.failed
        self.skipped += other.skipped
        self.expected_failure |= other.expected_failure
        self.failure = self.failure or other.failure

    @property
    def total(self) -> int:
        return self.passed + self.failed + self.skipped

    def outcome(self) -> tuple[str, str]:
        """The outcome, and what to say of it: one case that did not pass is enough."""

        said = f"{{}} of its {self.total} cases" if self.total > 1 else ""
        if self.failed:
            return FAILED, said.format(self.failed)
        if self.skipped:
            why = "it is marked as expected to fail" if self.expected_failure else ""
            return SKIPPED, ", ".join(filter(None, (said.format(self.skipped), why)))
        return PASSED, ""


@dataclass(frozen=True, slots=True)
class _Target:
    """One file a check names, and the tests of it."""

    path: str
    names: tuple[_Name, ...]


@dataclass(frozen=True, slots=True)
class _Check:
    criterion: str
    how: str
    targets: tuple[_Target, ...]


@dataclass(slots=True)
class Lookup:
    """What the reports read so far say of the checks: a fixed number of counts, however large the reports."""

    #: By file, and by name in a file.
    seen: dict[Any, _Seen] = field(default_factory=dict)
    #: The kinds of file some case was traced to.
    traced: set[tuple[str, ...]] = field(default_factory=set)

    def count(self, key: Any, case: Case) -> None:
        self.seen.setdefault(key, _Seen()).add(case)

    def of(self, *key: Any) -> _Seen:
        return self.seen.get(key) or _Seen()

    def join(self, other: "Lookup") -> None:
        for key, seen in other.seen.items():
            self.seen.setdefault(key, _Seen()).join(seen)
        self.traced |= other.traced


#: What stands in a key of the counts for a file that could not be loaded.
_WHOLE_FILE = "whole file"
_NOT_LOADED = "its file could not be loaded"


def _endings(path: str) -> tuple[str, ...]:
    for endings in (_PYTHON, _SCRIPT):
        if path.endswith(endings):
            return endings
    return (posixpath.splitext(path)[1],)


class PlanChecks:
    """The ``test`` checks of a task's applied plan, ready to be found in the reports."""

    def __init__(self, plan_run_id: str, checks: Sequence[_Check], tree: _Tree | None) -> None:
        self.plan_run_id = plan_run_id
        self.checks = tuple(checks)
        #: None when git could not read the commit: its files are not known then.
        self._files_known = tree is not None
        self._tree = tree or _Tree(())
        self._targets = {target for check in checks for target in check.targets}
        self._names = {target.path: set[_Name]() for target in self._targets}
        for target in self._targets:
            self._names[target.path].update(target.names)
        self._kinds = {_endings(path) for path in self._names}

    @classmethod
    def of(
        cls,
        plan_run_id: str,
        fields: Mapping[str, Any],
        *,
        files: Collection[str] | None,
        read: Callable[[str], str | None],
        frozen: Collection[str] = (),
    ) -> "PlanChecks | None":
        """The plan's ``test`` checks; None when it has none.

        ``files`` are the repository's at the commit tested (None when git
        cannot say), ``read`` gives
        the text of one, and ``frozen`` are the planner's own: only of these
        may a check name more than one.
        """

        checks = []
        for entry in fields.get("criteria") or []:
            if not isinstance(entry, Mapping) or entry.get("check") != "test":
                continue
            how = " ".join(str(entry.get("how") or "").split())
            targets = []
            for path, rest in _files_named(how, frozen):
                source = read(path) or ""
                if path.endswith(_PYTHON):
                    names: tuple[_Name, ...] = _python_names(rest, source, path)
                else:
                    names = _script_names(rest, source)
                targets.append(_Target(path, names))
            checks.append(_Check(" ".join(str(entry.get("criterion") or "").split()), how, tuple(targets)))
        return cls(plan_run_id, checks, None if files is None else _Tree(files)) if checks else None

    def look(self, case: Case, lookup: Lookup) -> None:
        """Count one case for the names and the files it is of."""

        for path in self._names:
            is_of = _is_whole_file(case, path, self._tree)
            if is_of is not None:
                lookup.traced.add(_endings(path))
                lookup.count((is_of, path, _WHOLE_FILE), case)
                if is_of == "yes":
                    return
        for kind in self._kinds - lookup.traced:
            if self._tree.traces(case, kind):
                lookup.traced.add(kind)
        for path, names in self._names.items():
            is_of = _is_of(case, path, self._tree)
            if is_of is None:
                continue
            lookup.count((is_of, path), case)
            for name in names:
                matched = name.matches(case)
                if matched:
                    lookup.count((is_of, path, name, matched), case)

    def value(self, lookup: Lookup, *, tests: int | None, unread: Sequence[str]) -> dict[str, Any]:
        """The value of the fact ``tests.plan_checks``.

        ``tests`` is how many cases the reports hold, None when none could be
        read; ``unread`` says why a report was left out.
        """

        checks = []
        for check in self.checks:
            found = [
                self._judge(target, name, lookup, tests, unread)
                for target in check.targets
                for name in target.names or (None,)
            ]
            # The one that says most of the check: what did not pass, then what is not known.
            order = (FAILED, SKIPPED, ABSENT, NOT_MATCHED, PASSED)
            outcome, detail = min(found, key=lambda one: order.index(one[0]))
            checks.append(self._entry(check, outcome, detail))
        return {"plan_run_id": self.plan_run_id, "outcome": overall(checks), "checks": checks}

    @property
    def paths(self) -> tuple[str, ...]:
        """The files the checks are in, each once, in the plan's order."""

        return tuple(self._names)

    def _entry(self, check: _Check, outcome: str, detail: str = "", failure: str = "") -> dict[str, Any]:
        entry = {
            "criterion": check.criterion[:MAX_HOW_CHARS],
            "how": check.how[:MAX_HOW_CHARS],
            "outcome": outcome,
            "detail": detail,
        }
        return {**entry, "failure": failure} if failure else entry

    def value_before(
        self, lookup: Lookup, *, tests: int | None, unread: Sequence[str], timed_out: bool, uncommitted: bool = False
    ) -> dict[str, Any]:
        """The value of the fact ``tests.plan_checks_before``, of a run made before the work.

        Every test a check names must have failed, so the one that shows the
        least is the check's outcome.
        """

        order = (PASSED, SKIPPED, ABSENT, NOT_MATCHED, FAILED)
        checks = []
        for check in self.checks:
            found = [
                self._judge_before(target, name, lookup, tests, unread, timed_out)
                for target in check.targets
                for name in target.names or (None,)
            ]
            checks.append(self._entry(check, *min(found, key=lambda one: order.index(one[0]))))
        return {
            "plan_run_id": self.plan_run_id,
            "outcome": overall_before(checks, uncommitted=uncommitted),
            "checks": checks,
            **({"uncommitted": True} if uncommitted else {}),
        }

    def value_refused(self, refused: Mapping[str, str]) -> dict[str, Any]:
        """The value when nothing was run because of the files' names: ``refused`` says why, by file."""

        checks = [
            self._entry(check, ABSENT, why)
            if (why := next((refused[t.path] for t in check.targets if t.path in refused), ""))
            else self._entry(check, NOT_RUN)
            for check in self.checks
        ]
        return {"plan_run_id": self.plan_run_id, "outcome": overall_before(checks), "checks": checks}

    def value_not_run(
        self, why: str, earlier: Sequence[Fact] = (), same_file: Callable[[str, str], bool] = lambda path, commit: False
    ) -> dict[str, Any]:
        """The value when the checks were not run, and ``why``.

        A check that an ``earlier`` run before the work showed to fail keeps
        that, with the commit it was shown at (``shown_at``), while its files
        are the same (``same_file``): a plan made again after the work began
        does not lose what was shown.
        """

        checks = []
        for check in self.checks:
            entry = self._entry(check, NOT_RUN)
            for fact in reversed(earlier):
                shown = next(
                    (one for one in _shown_in(fact) if one.get("how") == entry["how"]), None
                )
                commit = shown and (shown.get("shown_at") or fact.subject.commit)
                if shown and commit and all(same_file(target.path, commit) for target in check.targets):
                    entry = {**entry, **shown, "criterion": entry["criterion"], "shown_at": commit}
                    break
            checks.append(entry)
        return {"plan_run_id": self.plan_run_id, "outcome": overall_before(checks), "checks": checks, "why": why}

    def _judge_before(
        self,
        target: _Target,
        name: _Name | None,
        lookup: Lookup,
        tests: int | None,
        unread: Sequence[str],
        timed_out: bool,
    ) -> tuple[str, str, str]:
        path = target.path
        whole, maybe = lookup.of("yes", path, _WHOLE_FILE), lookup.of("maybe", path, _WHOLE_FILE)
        alike = [other for other in self._names if lookup.of("maybe", other, _WHOLE_FILE).total]
        if whole.total or (maybe.total and len(alike) == 1):
            # Only these files were run, so one that fits a single one of them is its.
            return FAILED, _NOT_LOADED, whole.failure or maybe.failure
        of_file = lookup.of("yes", path)
        seen = of_file if name is None else lookup.of("yes", path, name, "exact")
        if seen.total:
            return (*seen.outcome(), seen.failure)
        if unread:
            return NOT_MATCHED, f"not every report was read: {'; '.join(unread)[:MAX_HOW_CHARS]}", ""
        if of_file.total and name is not None:
            called = name.text()[:MAX_HOW_CHARS]
            if lookup.of("yes", path, name, "other").total:
                why = f"the reports have this test, and no case of it is written {getattr(name, 'parameters', '')}"
            elif lookup.of("yes", path, name, "near").total:
                why = f"the reports have a test of that name under another class or title than {called!r}"
            else:
                why = f"the reports have tests of the file, and none is called {called!r}"
            return ABSENT, why, ""
        if timed_out:
            return ABSENT, "the run was ended at its time limit before the reports had it: a check must end by itself", ""
        if tests is None:
            return NOT_MATCHED, (
                "the command wrote no report; have the project's chosen_tests_command write JUnit XML reports to "
                "$FOREMAN_TEST_REPORT_DIR, as its test_command does"
            ), ""
        if lookup.of("maybe", path).total or maybe.total:
            return NOT_MATCHED, "the reports have tests that may be of its file or of another whose path ends alike", ""
        if tests == 0:
            return ABSENT, "the reports hold no test at all", ""
        if any(lookup.of(sure, other, _WHOLE_FILE).total for other in self._names for sure in ("yes", "maybe")):
            return NOT_MATCHED, (
                "another check's file could not be loaded, and the test runner stopped there; have the project's "
                "chosen_tests_command go on (pytest: --continue-on-collection-errors)"
            ), ""
        if _endings(path) not in lookup.traced:
            return NOT_MATCHED, (
                f"no test of the reports can be traced to a {_endings(path)[0]} file of the repository"
            ), ""
        return ABSENT, f"the reports have no test of {path}", ""

    def _judge(
        self, target: _Target, name: _Name | None, lookup: Lookup, tests: int | None, unread: Sequence[str]
    ) -> tuple[str, str]:
        path = target.path
        if lookup.of("yes", path, _WHOLE_FILE).total:
            return FAILED, _NOT_LOADED
        of_file = lookup.of("yes", path)
        if name is None and of_file.total:
            return of_file.outcome()
        if name is not None:
            seen, other = lookup.of("yes", path, name, "exact"), lookup.of("yes", path, name, "other")
            if seen.total:
                return seen.outcome()
            if other.total:
                outcome, detail = other.outcome()
                return (outcome, detail) if outcome != PASSED else (
                    NOT_MATCHED,
                    "the reports have this test, and none of its cases is written "
                    f"{getattr(name, 'parameters', '')}; those they have passed",
                )
        # Not found. It is absent only where nothing else explains it.
        if unread:
            return NOT_MATCHED, f"not every report was read: {'; '.join(unread)[:MAX_HOW_CHARS]}"
        if tests is None:
            return NOT_MATCHED, f"the test command wrote no report; {_REPORT_HELP}"
        if not self._files_known:
            return NOT_MATCHED, "git could not read the commit tested; unblock or move the task to the test step to run it again"
        if not self._tree.has(path):
            return NOT_MATCHED, f"{path} is not a file of the commit tested; the plan and the branch differ"
        if tests == 0:
            return ABSENT, "the reports hold no test at all"
        if lookup.of("maybe", path).total and not of_file.total:
            return NOT_MATCHED, (
                f"the reports have tests that may be of {path} or of another file whose path ends alike; "
                "have the test command run from the repository's root"
            )
        if not of_file.total:
            if _endings(path) not in lookup.traced:
                return NOT_MATCHED, (
                    f"no test of the reports can be traced to a {_endings(path)[0]} file of the repository, "
                    f"so {path} cannot be looked for; Foreman reads what pytest, unittest-xml-reporting and "
                    f"vitest write, and any report whose cases name their file: {_REPORT_HELP}"
                )
            return ABSENT, f"the reports have no test of {path}"
        others = f"the {of_file.total} test{'' if of_file.total == 1 else 's'} of {path} in the reports"
        if name is not None:
            near = lookup.of("yes", path, name, "near")
            if name.is_absent(near.total):
                return ABSENT, f"it is not among {others}"
            if near.total:
                # The same test, under another class or title: what is known is how it ended there.
                outcome, detail = near.outcome()
                called = name.text()[:MAX_HOW_CHARS]
                if outcome != PASSED:
                    return outcome, f"the reports have it under another class or title than {called!r}" + (
                        f"; {detail}" if detail else ""
                    )
                return NOT_MATCHED, (
                    f"the reports have a test of that name in the file, and passed, under another class or title "
                    f"than {called!r}. See whether it is the check"
                )
        # The file has no test written like that: what is known is how the file's tests ended.
        outcome, detail = of_file.outcome()
        called = name.text()[:MAX_HOW_CHARS] if name is not None else ""
        if outcome != PASSED:
            return outcome, f"no test of the file is called {called!r}, and not all of {others} passed"
        return NOT_MATCHED, (
            f"no test of the file is called {called!r}; {others} passed. "
            "See whether the check is one of them"
        )


def _files_named(how: str, frozen: Collection[str]) -> list[tuple[str, str]]:
    """The files a check names, each with the words after it: its first, and any other the plan froze."""

    first = named_test_file(how)
    at = how.find("::")
    word_end = len(how.split(" ", 1)[0]) if how else 0
    start = at if 0 <= at < word_end else word_end
    known = {normal_path(path) for path in frozen}
    named = [(first, start, start)]
    for match in re.finditer(r"[^\s`'\",;:()]+", how[start:]):
        path = normal_path(match.group())
        if path in known:
            named.append((path, start + match.start(), start + match.end()))
    ends = [begin for _, begin, _ in named[1:]] + [len(how)]
    return [(path, how[after:end]) for (path, _, after), end in zip(named, ends)]


def _shown_in(fact: Fact) -> list[Mapping[str, Any]]:
    """The checks a recorded ``tests.plan_checks_before`` shows to have failed, of its commit or an earlier one."""

    if fact.value.get("uncommitted"):
        return []
    return [check for check in fact.value.get("checks") or [] if check.get("outcome") == FAILED]


def recorded_before(
    facts: Sequence[Fact], runs: Sequence[Run], events: Sequence[Event]
) -> tuple[dict[str, Any], str | None] | None:
    """Whether the applied plan's checks were shown to fail first, and the commit; None without such a check.

    ``facts`` are the task's ``tests.plan_checks_before``. A plan with none of
    its own on record was not shown to, and is said so.
    """

    found = latest_plan(runs, events)
    if found is None:
        return None
    run, fields = found
    for fact in reversed(facts):
        if fact.name == PLAN_CHECKS_BEFORE and fact.value.get("plan_run_id") == run.id:
            return fact.value, fact.subject.commit
    checks = PlanChecks.of(run.id, fields, files=None, read=lambda path: None)
    return (checks.value_not_run(NOT_ON_RECORD), None) if checks is not None else None


__all__ = ["Case", "Lookup", "PlanChecks", "recorded_before"]
