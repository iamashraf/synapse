"""console-1 M2: every desk body is masked on its way out, bar the LiveKit token the desk needs to join."""
import httpx

from console_fixtures import CARD
from test_console_agent_desk import ACCEPTED, EID, JWT, desk, send  # noqa: F401  (desk is a fixture)


def test_a_card_number_in_any_desk_field_is_masked_and_the_token_is_not(desk):
    desk.answer = lambda req: httpx.Response(200, json={**ACCEPTED, "aside": {"token": JWT, "ws_url": "wss://lk.test:7880"},
                                                        "history_note": f"caller read {CARD} aloud", "nested": [{"say": f"card {CARD}"}]})
    r = send(desk.env.agent, "POST", f"/api/agent/escalations/{EID}/accept", None)
    assert r.status_code == 200
    body = r.json()
    assert body["token"] == JWT and body["aside"]["token"] == JWT and body["aside"]["ws_url"] == "wss://lk.test:7880"
    assert CARD not in r.text and CARD.replace(" ", "") not in r.text
    assert body["state"] == "connecting" and body["identity"] == "agent-human-ann"
