"""A plan's test checks are looked up in the test step's reports by name (FOR-398)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from foreman.domain.facts import ENGINE_RAN, make_fact
from foreman.domain.merge_requirements import EvaluationContext, _eval_tests_passed
from foreman.domain.plan_checks import evidence_text, not_matched_text, not_passed_text
from foreman.engine.builtins.test_report import read_reports
from foreman.engine.plan_checks import Lookup, PlanChecks

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


def look_up(hows, reports, *, files, frozen=(), unread=()):
    """The outcomes of ``hows`` in the reports of a directory; ``files`` are the repository's, with their text."""

    checks = PlanChecks.of(
        "plan-1",
        {"criteria": [{"criterion": f"c{n}", "check": "test", "how": how} for n, how in enumerate(hows)]},
        files=files, read=files.get, frozen=frozen,
    )
    lookup = Lookup()
    report, problems = read_reports(reports, checks, lookup)
    return checks.value(lookup, tests=report.tests if report else None, unread=[*problems, *unread])


def outcomes(*args, **kwargs) -> list[str]:
    return [check["outcome"] for check in look_up(*args, **kwargs)["checks"]]


def report_of(directory: Path, cases: str, name: str = "r.xml") -> Path:
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")
    return directory


# ── pytest, as it writes ─────────────────────────────────────────────────

PYTEST_FILE = """
import pytest, unittest

@pytest.mark.parametrize("a,b", [(1, "x"), (2, "y::z[q]")])
def test_par(a, b): pass

@pytest.mark.parametrize("a", [1, 2])
def test_half(a): assert a == 1

def test_plain(): pass

class TestShop:
    def test_open(self): pass
    class TestCart:
        @pytest.mark.parametrize("a", [1, pytest.param(2, marks=pytest.mark.skip)])
        def test_empty(self, a): pass

class OldTests(unittest.TestCase):
    def test_old(self): pass

@pytest.mark.xfail
def test_expected(): assert 0

@pytest.mark.skip(reason="x")
def test_skipped(): pass

@pytest.fixture
def breaks():
    yield
    raise RuntimeError

def test_teardown(breaks): pass
"""

PATH = "tests/test_shop.py"


@pytest.fixture(scope="module")
def pytest_run(tmp_path_factory):
    """Real reports of one file: run from the repository's root, and from its tests folder."""

    root = tmp_path_factory.mktemp("repo")
    (root / "tests").mkdir()
    (root / PATH).write_text(PYTEST_FILE)
    (root / "pytest.ini").write_text("[pytest]\n")
    made = {}
    for name, cwd, extra in (("root", root, ()), ("xunit1", root, ("-o", "junit_family=xunit1")),
                             ("below", root / "tests", ("--rootdir=.",))):
        made[name] = root / f"reports-{name}"
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *extra,
             f"--junitxml={made[name]}/r.xml", "test_shop.py" if cwd != root else PATH],
            cwd=cwd, capture_output=True, check=False,
        )
    return made


@pytest.mark.parametrize("where", ["root", "xunit1", "below"])
@pytest.mark.parametrize(
    ("name", "outcome"),
    [
        ("::test_plain", "passed"),
        ("::test_par", "passed"),
        ("::test_par[1-x]", "passed"),
        ("::test_par[2-y::z[q]]", "passed"),
        ("::test_half", "failed"),
        ("::test_half[1]", "passed"),
        ("::test_half[2]", "failed"),
        ("::TestShop::test_open", "passed"),
        ("::TestShop::TestCart::test_empty", "skipped"),
        ("::TestShop::TestCart::test_empty[1]", "passed"),
        ("::OldTests::test_old", "passed"),
        ("::OldTests.test_old", "passed"),
        ("::test_old", "passed"),
        ("::OldTests", "passed"),
        ("::TestShop", "skipped"),
        ("::test_expected", "skipped"),
        ("::test_skipped", "skipped"),
        ("::test_teardown", "failed"),
        ("", "failed"),
        # As models write them.
        (": test_plain and test_open, which fail now", "passed"),
        (" (test_plain; test_skipped)", "skipped"),
    ],
)
def test_a_check_is_found_in_what_pytest_writes(pytest_run, where, name, outcome) -> None:
    assert outcomes([PATH + name], pytest_run[where], files={PATH: PYTEST_FILE}) == [outcome]


def test_what_happened_is_said_with_how_many_cases(pytest_run) -> None:
    value = look_up([f"{PATH}::test_half", f"{PATH}::test_expected"], pytest_run["root"], files={PATH: PYTEST_FILE})
    text = not_passed_text(value)
    assert f"{PATH}::test_half: failed (1 of its 2 cases)" in text
    assert f"{PATH}::test_expected: skipped (it is marked as expected to fail)" in text


def test_a_parameter_the_report_writes_otherwise_is_not_called_absent(pytest_run) -> None:
    [check] = look_up([f"{PATH}::test_par[1, x]", ], pytest_run["root"], files={PATH: PYTEST_FILE})["checks"]
    assert check["outcome"] == "passed"  # with a space it reads as the test, all its cases
    [check] = look_up([f"{PATH}::test_par[x-1]"], pytest_run["root"], files={PATH: PYTEST_FILE})["checks"]
    assert check["outcome"] == "not_matched" and "[x-1]" in check["detail"]


# ── absent, and what is not certain enough to be called that ─────────────

ONE = '<testcase classname="tests.test_shop" name="test_a"/>'
FILES = {PATH: "def test_a(): pass\ndef test_b(): pass\n", "tests/test_other.py": "def test_z(): pass\n"}


def test_a_test_or_a_file_the_report_leaves_out_is_absent(tmp_path) -> None:
    value = look_up([f"{PATH}::test_b", "tests/test_other.py::test_z"], report_of(tmp_path / "r", ONE), files=FILES)
    assert [check["outcome"] for check in value["checks"]] == ["absent", "absent"] and value["outcome"] == "failed"
    text = not_passed_text(value)
    assert "2 of the plan's 2 test checks did not pass" in text
    assert "test_b: not in the test report (it is not among the 1 test of tests/test_shop.py" in text
    assert "the reports have no test of tests/test_other.py" in text and "ask a person" in text


def test_a_report_with_no_test_at_all_has_none_of_the_plans(tmp_path) -> None:
    assert outcomes([f"{PATH}::test_a"], report_of(tmp_path / "r", ""), files=FILES) == ["absent"]


@pytest.mark.parametrize(
    ("how", "cases", "files", "unread", "said"),
    [
        (f"{PATH}::test_a", None, FILES, (), "wrote no report"),
        (f"{PATH}::test_b", ONE, FILES, ("x.xml: left out, more than 200 report files",), "not every report was read"),
        # A form Foreman does not know: nothing of it is a file of the repository.
        (f"{PATH}::test_a", '<testcase classname="Shop suite" name="a"/>', FILES, (), "can be traced"),
        ("Tests/ShopTests.cs::ShopTests.Adds", '<testcase classname="Shop.ShopTests" name="Adds"/>',
         {"Tests/ShopTests.cs": ""}, (), "can be traced"),
        # The plan's name is not one of the file's: a wrong name, or an inherited test.
        (f"{PATH}::test_c", ONE, FILES, (), "no test of the file is called 'test_c'"),
        ("tests/gone.py::test_a", ONE, FILES, (), "not a file of the commit"),
        ("a/tests/test_x.py::test_a", '<testcase classname="tests.test_x" name="test_a"/>',
         {"a/tests/test_x.py": "def test_a(): pass", "b/tests/test_x.py": ""}, (), "or of another file"),
    ],
    ids=["no report", "unread", "unknown form", "other language", "wrong name", "no file", "two files"],
)
def test_what_cannot_be_told_is_said_and_neither_passes_nor_fails(tmp_path, how, cases, files, unread, said) -> None:
    where = tmp_path / "r" if cases is None else report_of(tmp_path / "r", cases)
    value = look_up([how], where, files=files, unread=unread)
    assert value["outcome"] == "not_matched" and said in value["checks"][0]["detail"]
    assert not_passed_text(value) == "" and said in not_matched_text(value)
    assert "not shown to have passed" in evidence_text(value)


def test_a_wrong_name_in_a_file_where_a_test_was_skipped_does_not_pass(tmp_path) -> None:
    cases = ONE + '<testcase classname="tests.test_shop" name="test_b"><skipped/></testcase>'
    assert outcomes([f"{PATH}::test_c"], report_of(tmp_path / "r", cases), files=FILES) == ["skipped"]


def test_a_test_of_the_same_name_in_another_file_is_not_the_check(tmp_path) -> None:
    files = {"tests/a/test_x.py": "def test_a(): pass", "tests/b/test_x.py": "def test_a(): pass"}
    where = report_of(tmp_path / "r", '<testcase classname="tests.b.test_x" name="test_a"/>')
    assert outcomes(["tests/a/test_x.py::test_a", "tests/b/test_x.py::test_a"], where, files=files) == [
        "absent", "passed",
    ]


def test_a_broken_report_adds_nothing_to_the_checks(tmp_path) -> None:
    where = tmp_path / "r"
    where.mkdir()
    (where / "bad.xml").write_text(f"<testsuite>{ONE}")
    assert outcomes([f"{PATH}::test_a"], where, files=FILES) == ["not_matched"]


def test_a_check_of_two_files_the_plan_froze_needs_both(tmp_path) -> None:
    how = f"{PATH}::test_a and `tests/test_other.py::test_z`, see src/shop.py"
    where = report_of(tmp_path / "r", ONE)
    assert outcomes([how], where, files=FILES, frozen=list(FILES)) == ["absent"]
    report_of(where, '<testcase classname="tests.test_other" name="test_z"/>', "s.xml")
    assert outcomes([how], where, files=FILES, frozen=list(FILES)) == ["passed"]


def test_what_is_kept_does_not_grow_with_the_report(tmp_path) -> None:
    many = "".join(f'<testcase classname="tests.test_shop" name="test_n{n}"/>' for n in range(3000))
    checks = PlanChecks.of(
        "p", {"criteria": [{"check": "test", "how": f"{PATH}::test_a"}]}, files=FILES, read=FILES.get
    )
    lookup = Lookup()
    read_reports(report_of(tmp_path / "r", many + ONE), checks, lookup)
    assert len(lookup.seen) == 2  # the name's count, and its file's


# ── unittest, as xmlrunner writes it (unittest-xml-reporting 4.0.0, captured) ──

UNITTEST_FILE = '''
import unittest

class ShopTests(unittest.TestCase):
    def test_ok(self):
        """A docstring line."""
    def test_skip(self): ...
    def test_xf(self): ...
    def test_sub_ok(self): ...
    def test_sub_bad(self): ...
    def test_sub_skip(self): ...
    def test_gone(self): ...

class Child(Base): pass
'''


def _xmlrunner(directory: Path, module: str) -> Path:
    """One file for each class, a failed or skipped subtest as a case of its own; ``module`` as discovered."""

    suite = f'classname="{module}.ShopTests" time="0.000" file="tests/test_shop.py" line="3"'
    report_of(directory, f"""
        <testcase name="test_ok" {suite}><system-out/></testcase>
        <testcase name="test_sub_ok" {suite}/>
        <testcase name="test_sub_bad [m] (i=1)" {suite}><failure type="AssertionError" message="1 == 1"/></testcase>
        <testcase name="test_skip" {suite}><skipped type="skip" message="no"/></testcase>
        <testcase name="test_xf" {suite}><skipped type="XFAIL" message="expected failure"/></testcase>
        <testcase name="test_par_0" {suite}/><testcase name="test_par_1_named" {suite}/>
        """, f"TEST-{module}.ShopTests-20261227210246.xml")
    report_of(directory, f'<testcase name="test_sub_skip (i=1)" {suite}><skipped type="skip" message="s"/></testcase>',
              "TEST-unittest.case._SubTest-20261227210246.xml")
    return report_of(directory, f'<testcase classname="{module}.Child" name="test_inherited" file="tests/test_shop.py"/>',
                     f"TEST-{module}.Child-20261227210246.xml")


@pytest.mark.parametrize("module", ["tests.test_shop", "test_shop"], ids=["from the root", "discover -s tests"])
@pytest.mark.parametrize(
    ("name", "outcome"),
    [
        ("::ShopTests::test_ok", "passed"),
        ("::ShopTests.test_ok", "passed"),
        ("::test_ok", "passed"),
        (" (tests.test_shop.ShopTests.test_ok)", "passed"),
        ("::ShopTests::test_sub_ok", "passed"),
        ("::ShopTests::test_sub_bad", "failed"),
        ("::ShopTests::test_sub_skip", "skipped"),
        ("::ShopTests::test_skip", "skipped"),
        ("::ShopTests::test_xf", "skipped"),
        # A test the class inherits, and one `parameterized` made cases of.
        ("::Child::test_inherited", "passed"),
        ("::ShopTests::test_par", "passed"),
        ("::ShopTests::test_gone", "absent"),
    ],
)
def test_a_check_is_found_in_what_xmlrunner_writes(tmp_path, module, name, outcome) -> None:
    where = _xmlrunner(tmp_path / "r", module)
    assert outcomes([PATH + name], where, files={PATH: UNITTEST_FILE}) == [outcome]


# ── a class or a describe written differently ────────────────────────────

CLASSES_FILE = """
import unittest
from parameterized import parameterized_class

@parameterized_class([{"title": ""}, {"title": " "}])
class TitleTests(unittest.TestCase):
    def test_blank(self): pass

class Base:
    def test_a(self): pass
    class Deep:
        def test_deep(self): pass

class Child(Base, unittest.TestCase):
    pass

class GrandChild(
    Child,
):
    pass

class One(unittest.TestCase):
    def test_both(self): pass
    def test_one(self): pass

class Two(unittest.TestCase):
    def test_both(self): pass

class Two_0(unittest.TestCase):
    def test_zero(self): pass

def test_one(): pass
"""


def _classes_ran(directory: Path, *ran: str, module: str = "tests.test_shop") -> Path:
    """A report of these ``Class.test``, all passed; a ``-`` before one says that it was skipped."""

    cases = ""
    for one in ran:
        suite, _, name = f"{module}.{one.lstrip('-')}".rpartition(".")
        cases += f'<testcase classname="{suite}" name="{name}">{"<skipped/>" if one[0] == "-" else ""}</testcase>'
    return report_of(directory, cases)


@pytest.mark.parametrize("module", ["tests.test_shop", "test_shop"])
@pytest.mark.parametrize(
    ("name", "ran", "outcome"),
    [
        # A parametrised class, by its test or alone, with and without a suffix.
        ("TitleTests::test_blank", ["TitleTests_0.test_blank", "TitleTests_1.test_blank"], "passed"),
        ("TitleTests::test_blank", ["TitleTests_0.test_blank", "-TitleTests_1_x.test_blank"], "skipped"),
        ("TitleTests", ["TitleTests_0.test_blank", "TitleTests_1_x.test_blank"], "passed"),
        ("TitleTests::test_blank", ["One.test_one"], "absent"),
        ("TitleTests", ["One.test_one"], "absent"),
        # An inherited test, named by the class it is written in.
        ("Base::test_a", ["Child.test_a"], "not_matched"),
        ("Base::test_a", ["GrandChild.test_a"], "not_matched"),
        ("Base", ["Child.test_a"], "not_matched"),
        ("Base::test_a", ["-Child.test_a"], "skipped"),
        ("Base::test_a", ["One.test_one"], "absent"),
        ("Child::test_a", ["GrandChild.test_a"], "not_matched"),
        ("GrandChild::test_a", ["Child.test_a"], "absent"),
        # A class the file does not have, or that does not have the test.
        ("TitlesTests::test_blank", ["TitleTests_0.test_blank", "-One.test_one"], "not_matched"),
        ("TitlesTests::test_blank", ["-TitleTests_0.test_blank"], "skipped"),
        ("TitlesTests::test_blank", ["One.test_one"], "not_matched"),
        ("Two::test_blank", ["TitleTests_0.test_blank"], "not_matched"),
        ("Base::test_deep", ["Base.Deep.test_deep"], "not_matched"),
        ("Bass::Deep", ["Base.Deep.test_deep"], "not_matched"),
        # A class made as the module runs.
        ("Base::test_a", ["Made.test_a"], "not_matched"),
        # Deselected from one of two places that both have it.
        ("One::test_both", ["Two.test_both", "One.test_one"], "absent"),
        ("One::test_one", ["test_one"], "absent"),
        ("Two::test_both", ["One.test_both", "Two_0.test_zero"], "absent"),
        ("Two", ["Two_0.test_zero"], "absent"),
    ],
)
def test_a_python_check_is_absent_only_when_its_class_is_certain(tmp_path, module, name, ran, outcome) -> None:
    where = _classes_ran(tmp_path / "r", *ran, module=module)
    assert outcomes([f"{PATH}::{name}"], where, files={PATH: CLASSES_FILE}) == [outcome]


def test_a_test_under_another_class_says_what_to_look_at(tmp_path) -> None:
    where = _classes_ran(tmp_path / "r", "TitleTests_0.test_blank")
    value = look_up([f"{PATH}::TitlesTests::test_blank"], where, files={PATH: CLASSES_FILE})
    assert not_passed_text(value) == ""
    assert "under another class or title than 'TitlesTests::test_blank'" in not_matched_text(value)


def test_in_a_file_that_does_not_parse_no_class_is_certain(tmp_path) -> None:
    files = {PATH: CLASSES_FILE + "\ndef broken(:\n"}
    where = _classes_ran(tmp_path / "r", "Two.test_both")
    assert outcomes([f"{PATH}::One::test_both", f"{PATH}::Two::test_both", f"{PATH}::test_zero"], where, files=files) == [
        "not_matched", "passed", "absent",
    ]


DESCRIBES_FILE = """
describe("Shop", () => { it("says so", () => {}); it("only here", () => {}); });
describe("Cart", () => { it("says so", () => {}); });
describe.each([1, 2])("with %i", () => { it("counts", () => {}); });
"""


@pytest.mark.parametrize(
    ("name", "ran", "outcome"),
    [
        # A describe the file does not have, and one that does not have the test.
        ("Shops > only here", ["Shop > only here"], "not_matched"),
        ("Cart > only here", ["Shop > only here"], "not_matched"),
        ("Shops > says so", ["Shop > says so"], "not_matched"),
        ("Shops > says so", ["-Shop > says so"], "skipped"),
        ("Shops > only here", ["Shop > says so"], "not_matched"),
        ("with 3 > counts", ["with 1 > counts", "with 2 > counts"], "not_matched"),
        ("with 1 > counts", ["with 1 > counts"], "passed"),
        # Deselected: from one of the two that have it, or altogether.
        ("Shop > says so", ["Cart > says so"], "absent"),
        ("Shop > only here", ["Shop > says so"], "absent"),
        ("with 1 > counts", ["Shop > says so"], "absent"),
        ("Shop", ["Cart > says so"], "absent"),
    ],
)
def test_a_script_check_is_absent_only_when_its_describe_is_certain(tmp_path, name, ran, outcome) -> None:
    cases = "".join(
        f'<testcase classname="src/a.test.js" name="{one.lstrip("-").replace(">", "&gt;")}">'
        f'{"<skipped/>" if one[0] == "-" else ""}</testcase>'
        for one in ran
    )
    files = {"src/a.test.js": DESCRIBES_FILE}
    assert outcomes([f"src/a.test.js::{name}"], report_of(tmp_path / "r", cases), files=files) == [outcome]


# ── vitest, as it writes ─────────────────────────────────────────────────

VITEST_FILE = """
import { describe, it, expect, test } from "vitest";
describe("Shop", () => {
  describe("empty > cart", () => { it("says so", () => {}); it('doesn\\'t fail', () => { expect(1).toBe(2); }); });
  it.skip("is skipped", () => {});
  it.todo("is to do");
  it.each([[1, 2], [3, 4]])("adds %i to %i", () => {});
  it.each([{ a: 1 }])("has $a", () => {});
});
test("top level (always)", () => {});
"""
VITEST_CASES = "".join(
    f'<testcase classname="src/pages/Shop.test.jsx" name="{name}" time="0">{inside}</testcase>'
    for name, inside in [
        ("Shop &gt; empty &gt; cart &gt; says so", ""),
        ("Shop &gt; empty &gt; cart &gt; doesn&apos;t fail", '<failure message="x" type="AssertionError"/>'),
        ("Shop &gt; is skipped", "<skipped/>"), ("Shop &gt; is to do", "<skipped/>"),
        ("Shop &gt; adds 1 to 2", ""), ("Shop &gt; adds 3 to 4", ""), ("Shop &gt; has 1", ""),
        ("top level (always)", ""),
    ]
)
VITEST_PATH = "frontend/src/pages/Shop.test.jsx"


@pytest.fixture(scope="module")
def vitest_reports(tmp_path_factory) -> list[Path]:
    """The report as captured (vitest 3.2.4) and, where the frontend's packages are, one vitest writes now."""

    found = [report_of(tmp_path_factory.mktemp("captured") / "r", VITEST_CASES)]
    program = FRONTEND / "node_modules" / "vitest" / "vitest.mjs"
    if shutil.which("node") and program.is_file():
        root = tmp_path_factory.mktemp("repo") / "frontend"
        (root / "src/pages").mkdir(parents=True)
        (root / "src/pages/Shop.test.jsx").write_text(VITEST_FILE)
        (root / "package.json").write_text('{"type": "module"}')
        (root / "node_modules").symlink_to(FRONTEND / "node_modules")
        subprocess.run(
            ["node", str(program), "run", "--reporter=junit", "--outputFile.junit=reports/v.xml"],
            cwd=root, capture_output=True, check=False, timeout=120,
        )
        found.append(root / "reports")
    return found


@pytest.mark.parametrize(
    ("name", "outcome"),
    [
        ("::Shop > empty > cart > says so", "passed"),
        ("::Shop::says so", "passed"),
        ("::says so", "passed"),
        (' "says so" (fails now)', "passed"),
        ("::Shop > doesn't fail", "failed"),
        ("::is skipped", "skipped"),
        ("::Shop > is to do", "skipped"),
        ("::Shop > adds %i to %i", "passed"),
        ("::Shop > adds 3 to 4", "passed"),
        ("::Shop > adds 3 to 4 (fails now)", "passed"),
        ("::has $a", "passed"),
        ("::top level (always)", "passed"),
        ("::Shop", "failed"),
        ("::Shop > adds 5 to 6", "failed"),  # not a case of it, and not all of the file's tests passed
        ("", "failed"),
    ],
)
def test_a_check_is_found_in_what_vitest_writes(vitest_reports, name, outcome) -> None:
    for where in vitest_reports:
        assert outcomes([VITEST_PATH + name], where, files={VITEST_PATH: VITEST_FILE}) == [outcome]


def test_a_vitest_test_or_file_left_out_is_absent(tmp_path) -> None:
    files = {VITEST_PATH: VITEST_FILE, "frontend/src/b.test.js": 'it("b", () => {})'}
    where = report_of(tmp_path / "r", '<testcase classname="src/b.test.js" name="b"/>')
    assert outcomes([f"{VITEST_PATH}::Shop > says so"], where, files=files) == ["absent"]
    report_of(where, '<testcase classname="src/pages/Shop.test.jsx" name="top level (always)"/>', "s.xml")
    assert outcomes([f"{VITEST_PATH}::Shop > says so"], where, files=files) == ["absent"]


def test_python_and_script_tests_in_one_run_are_told_apart(tmp_path) -> None:
    """The reports hold only the script's tests: whether the Python file ran is not known."""

    files = {**FILES, VITEST_PATH: VITEST_FILE}
    where = report_of(tmp_path / "r", VITEST_CASES)
    assert outcomes([f"{PATH}::test_a", f"{VITEST_PATH}::says so"], where, files=files) == ["not_matched", "passed"]


# ── the merge ────────────────────────────────────────────────────────────


def _fact(name, value, run="run-1"):
    return make_fact(
        project_id="p", owner_id="t", name=name, value=value, level=ENGINE_RAN, actor="_builtin:run_tests",
        run_id=run, subject="abc",
    )


@pytest.mark.parametrize(
    ("outcome", "run", "status"),
    [("absent", "run-1", "unmet"), ("not_matched", "run-1", "met"), ("passed", "run-1", "met"),
     ("absent", "run-0", "met")],
    ids=["absent", "not matched", "passed", "of an earlier run"],
)
def test_the_merge_does_not_take_exit_0_for_passed_tests(outcome, run, status) -> None:
    value = {
        "plan_run_id": "p", "outcome": "failed" if outcome == "absent" else outcome,
        "checks": [{"criterion": "c", "how": f"{PATH}::test_a", "outcome": outcome, "detail": ""}],
    }
    facts = [
        _fact("tests.plan_checks", value, run),
        _fact("tests.result", {"command": "x", "exit_code": 0, "timed_out": False}),
    ]
    result = _eval_tests_passed(
        EvaluationContext(
            task_type="feature", has_criteria=True, head_sha="abc", facts=facts, transitions=[], evidence=None,
            pass_over_for=lambda name: None,
        ),
        ENGINE_RAN,
    )
    assert result.status == status
    if status == "unmet":
        assert f"{PATH}::test_a: not in the test report" in result.reason
