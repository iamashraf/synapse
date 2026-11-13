from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "synapse" / "web" / "index.html").read_text()


def test_test_mic_keeps_sending_silence_between_lines():
    # A MediaStreamDestination with nothing connected delivers no audio frames, so the test caller sent no RTP between
    # lines; the server then scored it LOST and the SDK's full reconnect ended the agent session mid-call. A real mic
    # always delivers frames, so the test track keeps a silent source connected.
    assert "const hum = ac.createConstantSource();" in PAGE
    assert "hum.offset.value = 0;" in PAGE
    assert "hum.connect(dest);" in PAGE and "hum.start();" in PAGE
