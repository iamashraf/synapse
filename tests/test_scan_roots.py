from pathlib import Path

import pytest

import scan_roots


def test_every_named_root_is_a_folder():
    roots = {k: v for k, v in vars(scan_roots).items() if k.isupper() and isinstance(v, Path) and k != "ROOT"}
    assert roots and all(v.is_dir() for v in roots.values())


def test_scan_returns_the_sorted_matches(tmp_path):
    for n in ("b.py", "a.py"):
        (tmp_path / n).write_text("")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "c.py").write_text("")
    assert [p.name for p in scan_roots.scan(tmp_path, "*.py", 3)] == ["a.py", "b.py", "c.py"]
    assert [p.name for p in scan_roots.scan(tmp_path, "*.py", 2, recursive=False)] == ["a.py", "b.py"]


def test_scan_fails_below_its_floor(tmp_path):
    (tmp_path / "a.py").write_text("")
    with pytest.raises(AssertionError, match="expected at least 2"):
        scan_roots.scan(tmp_path, "*.py", 2)


def test_scan_fails_on_a_missing_folder(tmp_path):
    with pytest.raises(AssertionError, match="missing"):
        scan_roots.scan(tmp_path / "gone", "*.py", 0)


def test_web_files_names_its_roots_and_floors_them(tmp_path):
    assert len(scan_roots.web_files("synapse/console/web/src")) >= 30
    assert len(scan_roots.web_files("synapse/console/web/customer/src")) >= 1
    with pytest.raises(AssertionError, match="missing"):
        scan_roots.web_files("synapse/console/web/gone")


def test_package_files_hold_a_named_floor():
    for root in (scan_roots.VOICEPRINT, scan_roots.CUSTOMER, scan_roots.KNOWLEDGE):
        assert scan_roots.package_files(root)
    with pytest.raises(AssertionError, match="no floor"):
        scan_roots.package_files(scan_roots.ROOT / "tests")
