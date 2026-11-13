import re
from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "synapse" / "web" / "index.html").read_text()


def test_caller_mic_is_published_without_dtx():
    # With DTX a silent caller sends no RTP; the server then skips Chrome's sender reports as out of order, scores the
    # caller LOST, and the SDK's full reconnect ends the agent session. Both mic paths must publish with dtx off.
    assert re.search(r"const MIC = \{ dtx: false \};", PAGE)
    assert re.search(r"publishTrack\([^;]*\.\.\.MIC \}\)", PAGE)
    assert "setMicrophoneEnabled(true, undefined, MIC)" in PAGE
