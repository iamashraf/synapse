"""A test that asserts a wall-clock upper bound fails on a loaded machine, so the bound itself runs in the load tier, not in a parallel run.
Two ways to say so: the test (or its class, or a `pytestmark` that names the mark) carries `timing` or `load_sensitive`, or it takes the
`clock_bound` fixture (tests/conftest.py) and guards the bound with it: `assert not clock_bound or took < 2`. The fixture runs the test
twice, and only the `bounded` run carries the mark: the other asserts everything but the clock. This scan finds an unguarded bound, and a
guard of any other shape. It reads `assert` statements in the test's own body: a bound in a helper outside the test, or `self.assertLess`,
is not seen (none in tests/ when this was written)."""
import ast
import re
import subprocess
import sys

from scan_roots import ROOT, scan

CLOCK = re.compile(r"monotonic|perf_counter|time\.time|elapsed|\btook\b|\bdt\b|wall|\blat\b|latenc")
MARK = re.compile(r"\bmark\.(timing|load_sensitive)\b")


def _marked(nodes) -> bool:
    return any(MARK.search(ast.unparse(n)) for n in nodes)


def _module_mark(tree: ast.Module) -> bool:
    return any(isinstance(s, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in s.targets) and _marked([s.value])
               for s in tree.body)


def _bounds_clock(node) -> bool:
    """A comparison that caps a clock reading, either way round: `took < 1`, `1 > elapsed`, `0.19 <= took < 0.6`."""
    for c in ast.walk(node):
        if isinstance(c, ast.Compare) and re.search(r"\d", ast.unparse(c)):
            sides = [c.left, *c.comparators]
            for left, op, right in zip(sides, c.ops, sides[1:]):
                clock = left if isinstance(op, (ast.Lt, ast.LtE)) else right if isinstance(op, (ast.Gt, ast.GtE)) else None
                if clock is not None and CLOCK.search(ast.unparse(clock)):
                    return True
    return False


def _is_guard(test) -> bool:
    """Exactly `not clock_bound or <clock compare>`."""
    return (isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or) and len(test.values) == 2
            and isinstance(first := test.values[0], ast.UnaryOp) and isinstance(first.op, ast.Not)
            and isinstance(first.operand, ast.Name) and first.operand.id == "clock_bound"
            and isinstance(test.values[1], ast.Compare) and _bounds_clock(test.values[1]) and _caps_only(test.values[1]))


def _caps_only(c: ast.Compare) -> bool:
    """Every link that names the clock caps it: a lower bound (`0.19 <= took`) holds under load, so it is a functional check."""
    sides = [c.left, *c.comparators]
    for left, op, right in zip(sides, c.ops, sides[1:]):
        capped = left if isinstance(op, (ast.Lt, ast.LtE)) else right if isinstance(op, (ast.Gt, ast.GtE)) else None
        if any(CLOCK.search(ast.unparse(x)) for x in (left, right)) and (capped is None or not CLOCK.search(ast.unparse(capped))):
            return False
    return True


def unmarked_clock_asserts(source: str) -> list[str]:
    tree = ast.parse(source)
    if _module_mark(tree):
        return []
    bad = []

    def visit(node, inherited):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, inherited or _marked(child.decorator_list) or _module_mark(child))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test"):
                if inherited or _marked(child.decorator_list):
                    continue
                guarded = "clock_bound" in {a.arg for a in child.args.args}
                for n in ast.walk(child):
                    if isinstance(n, ast.Assert) and not (guarded and _is_guard(n.test)):
                        if _bounds_clock(n.test) or any(isinstance(x, ast.Name) and x.id == "clock_bound" for x in ast.walk(n.test)):
                            bad.append(f"{child.name}:{n.lineno}")
                            break
            else:
                visit(child, inherited)
    visit(tree, False)
    return bad


BAD = "def test_a():\n    assert time.monotonic() - t < 1\n"


def test_the_matcher_flags_an_unmarked_bound_and_passes_a_marked_one():
    assert unmarked_clock_asserts(BAD) == ["test_a:2"]
    assert unmarked_clock_asserts("@pytest.mark.load_sensitive\n" + BAD) == []
    assert unmarked_clock_asserts("def test_a():\n    assert took_rows == 3\n") == []


def test_a_mark_counts_only_where_it_is_applied():
    """A file that merely mentions the word, a pytestmark that is not the mark, a parametrize id: none exempts a bound."""
    assert unmarked_clock_asserts("import pytest\npytestmark = pytest.mark.skipif(True, reason='timing')\n" + BAD) == ["test_a:4"]
    assert unmarked_clock_asserts("pytestmark = pytest.mark.usefixtures('x')\n# load_sensitive\n" + BAD) == ["test_a:4"]
    assert unmarked_clock_asserts("@pytest.mark.parametrize('timing', [1])\n" + BAD) == ["test_a:3"]
    assert unmarked_clock_asserts("pytestmark = pytest.mark.timing\n" + BAD) == []
    assert unmarked_clock_asserts("pytestmark = [pytest.mark.skipif(True, reason='x'), pytest.mark.load_sensitive]\n" + BAD) == []
    other = "class TestA:\n    def test_a(self):\n        assert time.monotonic() - t < 1\n"
    assert unmarked_clock_asserts(other) == ["test_a:3"]
    assert unmarked_clock_asserts("@pytest.mark.load_sensitive\n" + other) == []
    assert unmarked_clock_asserts(other.replace("    def", "    @pytest.mark.timing\n    def")) == []


def test_a_bound_is_exempt_only_when_the_clock_bound_fixture_guards_it():
    guarded = "def test_a(clock_bound):\n    assert not clock_bound or time.monotonic() - t < 1\n"
    assert unmarked_clock_asserts(guarded) == []
    assert unmarked_clock_asserts(guarded.replace("(clock_bound)", "()")) == ["test_a:2"]  # the name without the fixture is not a guard
    assert unmarked_clock_asserts(guarded.replace("not clock_bound or ", "")) == ["test_a:2"]  # the fixture taken, the bound not guarded
    mixed = "def test_a(clock_bound):\n    assert not clock_bound or took < 2\n    assert time.monotonic() - t < 1\n"
    assert unmarked_clock_asserts(mixed) == ["test_a:3"]


def test_the_guard_has_one_shape_and_holds_only_the_clock():
    """`not clock_bound or <clock compare>` and nothing else: an inverted guard runs the bound in every tier and checks nothing in
    the bounded run; a functional check folded into the guard runs only in the load tier."""
    def one(line):
        return unmarked_clock_asserts(f"def test_a(clock_bound):\n    {line}\n")
    assert one("assert not clock_bound or took < 1") == []
    assert one("assert not clock_bound or 1 > took") == []
    assert one("assert not clock_bound or 0.19 <= took < 0.6") == ["test_a:2"]  # the lower bound is functional: assert it apart
    assert one("assert -clock_bound or took < 1") == ["test_a:2"]
    assert one("assert ~clock_bound or took < 1") == ["test_a:2"]
    assert one("assert clock_bound or took < 1") == ["test_a:2"]  # inverted
    assert one("assert not clock_bound or (took < 1 and len(out) == 2)") == ["test_a:2"]  # folded
    assert one("assert not clock_bound or len(out) == 2") == ["test_a:2"]  # a functional check guarded
    assert one("assert took < 1 or not clock_bound") == ["test_a:2"]
    assert one("assert not (clock_bound and took > 1)") == ["test_a:2"]


def test_a_bound_written_either_way_round_is_found():
    assert unmarked_clock_asserts("def test_a():\n    assert 1 > time.monotonic() - t\n") == ["test_a:2"]
    assert unmarked_clock_asserts("def test_a():\n    assert 2 >= took\n") == ["test_a:2"]
    assert unmarked_clock_asserts("def test_a():\n    assert took > 0.5\n") == []  # a lower bound holds under load
    assert unmarked_clock_asserts("def test_a():\n    assert 0.5 < took\n") == []


def test_the_clock_bound_fixture_marks_only_its_bounded_run():
    """The bounded run is load_sensitive (the load tier); the functional run is not (every other tier)."""
    def collect(marks):
        out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-m", marks, "tests/test_network_guard.py"],
                             cwd=ROOT, capture_output=True, text=True, timeout=300).stdout
        return {line.split("::")[1] for line in out.splitlines() if "::" in line and "connect_outside_loopback_fails_fast" in line}
    assert collect("load_sensitive") == {"test_connect_outside_loopback_fails_fast_with_the_address[bounded]"}
    assert collect("not load_sensitive") == {"test_connect_outside_loopback_fails_fast_with_the_address[functional]"}


def test_every_wall_clock_assert_carries_a_mark():
    found = {p.name: unmarked_clock_asserts(p.read_text()) for p in scan(ROOT / "tests", "test_*.py", 700, recursive=False)}
    assert {k: v for k, v in found.items() if v} == {}
