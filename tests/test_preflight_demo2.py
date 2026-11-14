from scripts import preflight_demo2 as p
from scripts.preflight import Report


def verdicts(case, root):
    r = Report()
    p.check_case(case, r, root)
    return {s: v for s, v, _ in r.rows}


def test_a_missing_flow_is_not_yet_not_a_failure(tmp_path):
    (v,) = verdicts(p.CASES[1], tmp_path).values()
    assert v == "NOT YET"


def test_the_repo_lost_card_flow_passes_its_case():
    got = verdicts(p.CASES[0], p.store.FLOWS_ROOT)
    assert got and set(got.values()) <= {"PASS", "NOT YET"} and "FAIL" not in got.values(), got  # order_replacement_card is unbuilt


def test_a_flow_that_grants_a_forbidden_tool_fails(tmp_path):
    d = tmp_path / "product_line"
    d.mkdir()
    (d / "v001.yaml").write_text((p.REPO / "flows/lost_card_line/v002.yaml").read_text())
    got = verdicts(p.CASES[2], tmp_path)
    assert got[f"{p.CASES[2].name}: does not grant check_verification"] == "FAIL"
    assert got[f"{p.CASES[2].name}: read-only"] == "FAIL"
