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
repository, and the name is one the file has. Where one of these does not
hold Foreman cannot tell, and says so (``not_matched``).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..domain.frozen import normal_path
from ..domain.plan_checks import ABSENT, FAILED, NOT_MATCHED, PASSED, SKIPPED, overall
from .plan import named_test_file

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


# ── the names a check gives ──────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _PythonName:
    classes: tuple[str, ...]
    #: None for a whole class.
    function: str | None
    parameters: str = ""
    #: Whether the file has a test, or a class, of this name.
    in_file: bool = False
    #: The file's functions, to tell ``test_x_0`` (a case made from ``test_x``) from a test called that.
    functions: frozenset[str] = frozenset()

    def text(self) -> str:
        return "::".join([*self.classes, *([self.function] if self.function else [])]) + self.parameters

    def matches(self, case: Case) -> str | None:
        """``exact``, ``other`` (another set of parameters than the one named) or None."""

        suite = tuple(case.suite.split("."))
        size = len(self.classes)
        if self.function is None:
            held = any(suite[at : at + size] == self.classes for at in range(len(suite)))
            return "exact" if held else None
        if size and suite[-size:] != self.classes:
            return None
        found = re.match(r"\w+", case.name)
        base = found.group() if found else ""
        # `parameterized` and `ddt` write a case of `test_x` as `test_x_0` or `test_x_1_name`.
        expanded = base not in self.functions and re.fullmatch(
            re.escape(self.function) + r"_\d+(_.*)?", base
        )
        if base != self.function and not expanded:
            return None
        if self.parameters and case.name[len(base) :].strip() != self.parameters:
            return "other"
        return "exact"


@dataclass(frozen=True, slots=True)
class _TitleName:
    titles: tuple[str, ...]
    #: Whether it is a ``describe``'s: every test in it.
    group: bool = False
    #: Whether the file has this very title: one that only fits a parametrised title may be another's.
    in_file: bool = False
    #: The same without a remark in brackets at its end, which may be the planner's or the title's.
    or_titles: tuple[str, ...] = ()

    def text(self) -> str:
        return " > ".join(self.titles)

    def matches(self, case: Case) -> str | None:
        """Whether the case's titles end with the last one named, and have the others before it, in order."""

        titles = _titles(case.name)
        forms = [form for form in (self.titles, self.or_titles) if form]
        return "exact" if any(self._fits(form, titles) for form in forms) else None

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

    functions = frozenset(_PYTHON_DEF.findall(source))
    classes = set(_PYTHON_CLASS.findall(source))
    module = posixpath.splitext(posixpath.basename(path))[0]
    names: dict[_PythonName, None] = {}
    named_first = rest.lstrip(" `'\"").startswith("::")
    for number, token in enumerate(_PYTHON_TOKEN.finditer(rest)):
        parameters = token.group(1) or ""
        parts = re.split(r"::|\.", token.group()[: -len(parameters) or None])
        if module in parts[:-1]:
            parts = parts[parts.index(module) + 1 :]
        *before, last = parts
        first = number == 0 and named_first
        if last in classes:
            if first or (not names and "test" in last.casefold()):
                names[_PythonName((*before, last), None, in_file=True)] = None
        elif first or (last.startswith("test") if last in functions else not names and _READS_AS_TEST.match(last)):
            names[
                _PythonName(tuple(before), last, parameters, in_file=last in functions, functions=functions)
            ] = None
    return tuple(names)


_SCRIPT_TITLE = re.compile(
    r"(?<![.\w])(describe|suite|it|test)(?:\s*\.\s*\w+)*\s*(?:\((?:[^()]|\([^()]*\))*\)\s*|`[^`]*`\s*)?"
    r"\(\s*(?:\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`)"
)


def _script_titles(source: str) -> dict[str, bool]:
    """The titles written in a test file, each with whether it is a ``describe``'s."""

    found: dict[str, bool] = {}
    for match in _SCRIPT_TITLE.finditer(source):
        text = re.sub(r"\\(.)", r"\1", next(filter(None, match.groups()[1:]), ""))
        title = " ".join(text.split())
        if title:
            found[title] = match.group(1) in ("describe", "suite") and found.get(title, True)
    return found


def _script_names(rest: str, source: str) -> tuple[_TitleName, ...]:
    """The tests ``rest`` names; none for the whole file."""

    in_file = _script_titles(source)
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
            return (_TitleName(form, group=last[form[-1].casefold()], in_file=True),)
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
        names.append(_TitleName(_titles(title), group=group, in_file=True))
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

    def add(self, case: Case) -> None:
        setattr(self, case.outcome, getattr(self, case.outcome) + 1)
        self.expected_failure |= "xfail" in case.skipped_as.casefold()

    def join(self, other: "_Seen") -> None:
        self.passed += other.passed
        self.failed += other.failed
        self.skipped += other.skipped
        self.expected_failure |= other.expected_failure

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
            checks.append({
                "criterion": check.criterion[:MAX_HOW_CHARS],
                "how": check.how[:MAX_HOW_CHARS],
                "outcome": outcome,
                "detail": detail,
            })
        return {"plan_run_id": self.plan_run_id, "outcome": overall(checks), "checks": checks}

    def _judge(
        self, target: _Target, name: _Name | None, lookup: Lookup, tests: int | None, unread: Sequence[str]
    ) -> tuple[str, str]:
        path = target.path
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
        if name is not None and name.in_file:
            return ABSENT, f"it is not among {others}"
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


__all__ = ["Case", "Lookup", "PlanChecks"]
