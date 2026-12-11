"""The observer's mounts: files stack.sh creates (a missing bind source becomes a directory), all read-only, plus the
read-only model login and config, and one writable named volume for the day's spend."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"]["observer"]


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!override", lambda ld, n: ld.construct_sequence(n))  # compose's replace-not-merge tag
LOCAL = yaml.load((ROOT / "deploy/compose.local-models.yaml").read_text(), Loader=_Loader)["services"]["observer"]
STACK_SH = (ROOT / "scripts/stack.sh").read_text()
MOUNTS = [v.split(":") for v in OBSERVER["volumes"]]
LOGIN = ["${HOME}/.config/anthropic", "/home/app/.config/anthropic", "ro"]


def test_every_results_stack_mount_is_made_by_stack_sh():
    stack = [m for m in MOUNTS if m[0].startswith("../results/stack/")]
    assert stack
    for src, _dst, *_ in stack:
        m = re.fullmatch(r"\.\./results/stack/(\w+)", src)
        assert m and f'"$OUT/{m[1]}"' in STACK_SH, f"stack.sh never creates {src}"


def test_every_bind_mount_is_read_only_and_only_the_spend_volume_is_writable():
    binds = [m for m in MOUNTS if m[0].startswith((".", "$"))]
    assert all(m[2] == "ro" for m in binds)
    assert ["../results/stack/staff_token", "/run/observer/staff", "ro"] in MOUNTS and LOGIN in MOUNTS
    assert [m for m in MOUNTS if not m[0].startswith((".", "$"))] == [["observer-state", "/var/lib/observer"]]
    assert OBSERVER["environment"]["OBSERVER_SPEND_FILE"].startswith("/var/lib/observer/")


def test_the_local_profile_replaces_the_login_with_an_empty_folder():
    # a named, read-only volume: a source-less entry (tmpfs) would get the old container's login bind on a recreate
    assert f"no-ant-login:{LOGIN[1]}:ro" in LOCAL["volumes"] and LOCAL["networks"] == ["offline"]


def test_no_control_token_is_required():
    assert "CONTROL_TOKEN_FILE" not in OBSERVER["environment"]
    assert "CONTROL_TOKEN_FILE" not in (ROOT / "synapse/control/__main__.py").read_text()
