from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "synapse" / "web" / "index.html").read_text()


def test_test_mic_keeps_sending_silence_between_lines():
    # A MediaStreamDestination with nothing connected delivers no audio frames, so the test caller sent no RTP between
    # lines; the server then scored it LOST and the SDK's full reconnect ended the agent session mid-call. A real mic
    # always delivers frames, so the test track keeps a silent source connected.
    assert "const hum = ac.createConstantSource();" in PAGE
    assert "hum.offset.value = 0;" in PAGE
    assert "hum.connect(dest);" in PAGE and "hum.start();" in PAGE


def test_real_and_test_calls_publish_the_same_graph():
    # one publish of the destination's track for both paths; the real mic is a source into the same destination
    assert PAGE.count("publishTrack(dest.stream.getAudioTracks()[0]") == 1
    assert "createMediaStreamSource(mic).connect(dest)" in PAGE
    assert "getUserMedia(" in PAGE
    assert "setMicrophoneEnabled" not in PAGE
    assert "mic?.getTracks().forEach((t) => t.stop())" in PAGE  # the real microphone is released at hang-up


def test_chat_hook_only_in_test_mode():
    test_branch = PAGE.split("if (TEST) {", 1)[1]
    assert "window.__chat = " in test_branch
    assert PAGE.count("__chat") == 1
