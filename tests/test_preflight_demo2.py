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


def put(tmp_path, folder, name, text):
    d = tmp_path / folder
    d.mkdir(exist_ok=True)
    (d / name).write_text(text)


def test_a_malformed_flow_file_fails_to_load(tmp_path):
    put(tmp_path, "account_line", "v001.yaml", "schema: [unclosed")
    assert list(verdicts(p.CASES[1], tmp_path).values()) == ["FAIL"]


def test_a_tool_missing_from_the_catalogue_is_not_yet(tmp_path):
    put(tmp_path, "account_line", "v001.yaml", (p.REPO / "flows/lost_card_line/v002.yaml").read_text())
    assert verdicts(p.CASES[1], tmp_path)[f"{p.CASES[1].name}: grants check_balance"] == "NOT YET"


def test_the_handoff_edge_is_checked(tmp_path):
    put(tmp_path, "person_line", "v001.yaml", (p.REPO / "flows/lost_card_line/v002.yaml").read_text())
    assert verdicts(p.CASES[3], tmp_path)[f"{p.CASES[3].name}: has a handoff_human edge"] == "FAIL"


def test_latest_sorts_versions_numerically(tmp_path):
    for v in ("v2", "v10", "v9"):
        put(tmp_path, "f", v + ".yaml", "")
    assert p.latest("f", tmp_path).name == "v10.yaml"


def test_strict_turns_not_yet_into_a_failing_exit(tmp_path, capsys):
    assert p.main([], tmp_path) == 0
    assert p.main(["--strict"], tmp_path) == 1
    assert "not demo-ready" in capsys.readouterr().out
