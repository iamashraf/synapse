"""The caller page's download copy and the gateway agree (card caller-download-r, acc 7)."""
import re
from pathlib import Path

from synapse.callstate.app import CALLER_ENDED_TOKEN_SECONDS_DEFAULT
from tests.test_customer_gateway import H, Env

SRC = Path(__file__).resolve().parent.parent / "synapse/console/web/customer/src"


def test_gateway_serves_after_end_and_the_ended_page_offers_the_button(tmp_path):
    """M1, M8: the gateway answers 200 after End, and the ended branch of ChatPanel renders the download button."""
    env = Env(tmp_path)
    env.start()
    env.c.post("/customer/end", json={}, headers=H)
    assert env.c.get("/customer/transcript").status_code == 200
    panel = (SRC / "features/chat/ChatPanel.tsx").read_text()
    ended = panel[panel.index("else if (ended)"):panel.index("else if (onCall)")]
    assert "t('menu_dl')" in ended and "download()" in ended


def test_page_copy_never_says_the_transcript_is_gone_after_the_end():
    msgs = (SRC / "messages.ts").read_text()
    assert "not available after" not in msgs and "no longer available" not in msgs


def test_page_window_equals_the_call_state_default():
    """M9: the minutes in the copy are the call-state window (CALLER_ENDED_TOKEN_SECONDS default)."""
    minutes = int(re.search(r"export const DL_WINDOW_MIN = (\d+);", (SRC / "messages.ts").read_text()).group(1))
    assert minutes * 60 == int(CALLER_ENDED_TOKEN_SECONDS_DEFAULT)


def test_every_gateway_error_code_is_a_page_code():
    """C3: a code the gateway sends that the page does not know shows as a generic error (or worse, expired)."""
    from synapse.customer.app import KEYPAD, MAPPED, START
    page = re.search(r"const CODES[^=]*= new Set<ErrorCode>\(\[(.*?)\]\)", (SRC / "transport/realTransport.ts").read_text()).group(1)
    page_codes = set(re.findall(r"'(\w+)'", page))
    assert {c for _, c in [*MAPPED.values(), *KEYPAD.values(), *START.values()]} <= page_codes and "wrong_pin" in page_codes


def test_every_literal_gateway_code_is_a_page_code_or_allowed():
    """Every code in a Fail(...) or err(...) call. not_found is allowed: the page has no code for it and falls back to
    `unavailable` through its status table (404 is not in BY_STATUS)."""
    src = (SRC.parent.parent.parent.parent / "customer/app.py").read_text()
    literals = set(re.findall(r"\b(?:Fail|err)\(\s*\d+,\s*\"(\w+)\"", src))
    page = re.search(r"const CODES[^=]*= new Set<ErrorCode>\(\[(.*?)\]\)", (SRC / "transport/realTransport.ts").read_text()).group(1)
    allowed = set(re.findall(r"'(\w+)'", page)) | {"not_found"}
    assert literals and literals <= allowed, literals - allowed
    assert "404" not in (SRC / "transport/realTransport.ts").read_text().split("BY_STATUS")[1].split("\n")[0]
