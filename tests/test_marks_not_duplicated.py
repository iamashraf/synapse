"""A mark written twice on one test does nothing the first one did not, and hides which mark was meant."""
import ast

from scan_roots import ROOT, scan


def duplicated_marks(source: str) -> list[str]:
    bad = []
    for fn in ast.walk(ast.parse(source)):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            marks = [ast.unparse(d) for d in fn.decorator_list if ast.unparse(d).startswith("pytest.mark.")]
            bad += [f"{fn.name}:{m}" for m in sorted(set(marks)) if marks.count(m) > 1]
    return bad


def test_the_matcher_flags_a_repeated_mark_and_passes_distinct_ones():
    assert duplicated_marks("@pytest.mark.a\n@pytest.mark.a\ndef test_x(): pass\n") == ["test_x:pytest.mark.a"]
    assert duplicated_marks("@pytest.mark.a\n@pytest.mark.b\ndef test_x(): pass\n") == []


def test_no_test_repeats_a_mark():
    found = {p.name: duplicated_marks(p.read_text()) for p in scan(ROOT / "tests", "test_*.py", 700, recursive=False)}
    assert {k: v for k, v in found.items() if v} == {}
