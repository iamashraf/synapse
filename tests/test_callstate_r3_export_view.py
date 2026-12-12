"""callstate-1:M4: one export_view() per request, and one staleness rule for every reader of the tools export."""
import json
import os
import time

from synapse.callstate import app as appmod
from test_callstate_breaker import GRANT, h  # noqa: F401
from test_callstate_connector_gate import gate
from test_callstate_breaker import post_result


def test_a_gate_and_a_result_each_read_the_export_once(h, monkeypatch):
    real, reads = appmod.export_view, []
    monkeypatch.setattr(appmod, "export_view", lambda: reads.append(1) or real())
    assert gate(h) == GRANT
    assert len(reads) == 1
    assert post_result(h, "ok").status_code == 200
    assert len(reads) == 2


def test_a_stale_export_hides_every_tool_for_every_reader(h, tmp_path, monkeypatch):
    f = os.environ["TOOLS_EXPORT"]
    d = json.loads(open(f).read())
    for age, registered in ((0, True), (121, False), (-60, False)):
        open(f, "w").write(json.dumps({**d, "exported_at": time.time() - age}))
        assert (appmod.tool_ref("lookup_crm") != "tool:*") is registered
        assert (appmod.tool_connector("lookup_crm") is not None) is registered
