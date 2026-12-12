"""The web console words "who can do this" from a JSON copy of the server's role table. It must match."""
import json
from pathlib import Path

from synapse.console.routes_table import ROLE_PERMISSIONS


def test_web_role_table_matches_server():
    path = Path(__file__).resolve().parent.parent / "synapse/console/web/src/auth/serverRoles.json"
    web = json.loads(path.read_text())
    assert web == {role: sorted(perms) for role, perms in ROLE_PERMISSIONS.items()}
