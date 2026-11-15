"""The observer profile's file mounts must name files scripts/stack.sh creates (a missing bind source becomes a directory)."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"]["observer"]
STACK_SH = (ROOT / "scripts/stack.sh").read_text()
FILE_MOUNTS = [v.split(":") for v in OBSERVER["volumes"]]


def test_every_observer_file_mount_is_made_by_stack_sh():
    assert FILE_MOUNTS
    for src, _dst, *_ in FILE_MOUNTS:
        m = re.fullmatch(r"\.\./results/stack/(\w+)", src)
        assert m, f"{src}: not under results/stack, which stack.sh creates"
        assert f'"$OUT/{m[1]}"' in STACK_SH, f"stack.sh never creates {src}"


def test_observer_mounts_are_read_only_and_the_staff_token_is_one_of_them():
    assert all(m[2] == "ro" for m in FILE_MOUNTS)
    assert ["../results/stack/staff_token", "/run/observer/staff", "ro"] in FILE_MOUNTS


def test_no_control_token_is_required():
    assert "CONTROL_TOKEN_FILE" not in OBSERVER["environment"]
    assert "CONTROL_TOKEN_FILE" not in (ROOT / "synapse/control/__main__.py").read_text().split('"""')[2]
