import pytest

from scripts import preflight_demo2 as p
from scripts.preflight import Report


def verdicts(case, root):
    r = Report()
    p.check_case(case, r, root)
    return {s: v for s, v, _ in r.rows}


ROOT = p.store.FLOWS_ROOT
LOST, ACCOUNT, PRODUCT, PERSON, CHAT = p.CASES


def test_a_missing_flow_is_not_yet_not_a_failure(tmp_path):
    (v,) = verdicts(PERSON, tmp_path).values()
    assert v == "NOT YET"


def test_person_line_does_not_exist_yet_so_it_stays_not_yet():
    assert list(verdicts(PERSON, ROOT).values()) == ["NOT YET"]


@pytest.mark.parametrize("case", [LOST, PRODUCT, CHAT], ids=["lost_card", "product", "chat"])
def test_a_case_whose_flow_is_in_passes_every_check_so_a_regression_fails(case):
    got = verdicts(case, ROOT)
    assert got and set(got.values()) == {"PASS"}, got  # no NOT YET, no FAIL


@pytest.mark.parametrize("case", [ACCOUNT, PERSON], ids=["account", "person"])
def test_a_case_whose_owner_work_is_not_in_may_be_not_yet_but_never_fails(case):
    # owner flow-engine synapse-1a: account_line and person_line are not on integration-3 yet; tighten to all-PASS when they land
    got = verdicts(case, ROOT)
    assert got and set(got.values()) <= {"PASS", "NOT YET"}, got


def test_the_lost_card_case_reads_the_active_main_line_not_the_old_folder():
    assert LOST.flow == "main_line" and p.latest("main_line", ROOT) is not None


def test_account_is_read_only_and_needs_no_dispute_tool():
    assert ACCOUNT.read_only and "open_dispute" not in ACCOUNT.needs
    assert set(ACCOUNT.needs) == {"check_verification", "verify_caller", "check_balance", "list_transactions"}
    assert all(not p.DEFAULT.tool(t).state_changing for t in ("check_balance", "list_transactions"))


def test_an_account_flow_that_grants_a_state_changing_tool_fails_read_only(tmp_path):
    put(tmp_path, "account_line", "v001.yaml", (p.REPO / "flows/main_line/v002.yaml").read_text())  # grants request_freeze
    assert verdicts(ACCOUNT, tmp_path)[f"{ACCOUNT.name}: read-only"] == "FAIL"


def test_the_repo_person_line_flow_passes_its_case():
    got = verdicts(p.CASES[3], p.store.FLOWS_ROOT)
    assert got and set(got.values()) == {"PASS"}, got


def test_a_flow_that_grants_a_forbidden_tool_fails(tmp_path):
    put(tmp_path, "product_line", "v001.yaml", (p.REPO / "flows/main_line/v001.yaml").read_text())
    got = verdicts(PRODUCT, tmp_path)
    assert got[f"{PRODUCT.name}: does not grant check_verification"] == "FAIL"
    assert got[f"{PRODUCT.name}: read-only"] == "FAIL"


def put(tmp_path, folder, name, text):
    d = tmp_path / folder
    d.mkdir(exist_ok=True)
    (d / name).write_text(text)


def test_a_malformed_flow_file_fails_to_load(tmp_path):
    put(tmp_path, "account_line", "v001.yaml", "schema: [unclosed")
    assert list(verdicts(ACCOUNT, tmp_path).values()) == ["FAIL"]


def test_a_tool_missing_from_the_catalogue_is_not_yet(tmp_path):
    put(tmp_path, "f", "v001.yaml", (p.REPO / "flows/main_line/v001.yaml").read_text())
    got = verdicts(p.Case("x", "f", needs=("no_such_tool",)), tmp_path)
    assert got["x: grants no_such_tool"] == "NOT YET"


def test_the_handoff_edge_is_checked(tmp_path):
    put(tmp_path, "person_line", "v001.yaml", (p.REPO / "flows/main_line/v001.yaml").read_text())
    assert verdicts(PERSON, tmp_path)[f"{PERSON.name}: has a handoff_human edge"] == "FAIL"


def test_latest_sorts_versions_numerically(tmp_path):
    for v in ("v2", "v10", "v9"):
        put(tmp_path, "f", v + ".yaml", "")
    assert p.latest("f", tmp_path).name == "v10.yaml"


def test_strict_turns_not_yet_into_a_failing_exit(tmp_path, capsys):
    assert p.main([], tmp_path) == 0
    assert p.main(["--strict"], tmp_path) == 1
    assert "not demo-ready" in capsys.readouterr().out


def test_the_repo_has_no_fail(capsys):
    assert p.main([]) == 0
    out = capsys.readouterr().out
    assert ", 0 FAIL" in out and "flow loads and passes the static gate; not checked: published/bound" in out
