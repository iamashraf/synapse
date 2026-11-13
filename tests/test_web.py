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


def _block(text: str, start: str) -> str:
    """The text of the braces that open at `start` (a string ending in "{"), found by counting braces."""
    i = text.index(start) + len(start)
    depth, j = 1, i
    while depth:
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        j += 1
    return text[i:j - 1]


def test_chat_hook_only_in_test_mode():
    # the hook is inside the block that runs only when TEST is set, by braces and not by where the text sits in the file
    block = _block(PAGE, "if (TEST) {\n        window.__say")
    assert "window.__chat = " in block
    outside = PAGE.replace(block, "")
    assert "__chat" not in outside and "lk.chat" not in outside
    assert "const TEST = new URLSearchParams(location.search).has('test');" in PAGE


def test_the_microphone_and_the_agent_audio_are_released_when_the_call_ends_or_fails():
    release = _block(PAGE, "const release = () => {")
    assert "mic?.getTracks().forEach((t) => t.stop())" in release and "srcObject = null" in release
    assert _block(PAGE, "$('hangup').onclick = async () => {").count("release();") == 1
    assert "release();" in _block(PAGE, "} catch (e) {\n      // a denied microphone")  # a failed start
    assert "release();" in _block(PAGE, "room.on(RoomEvent.Disconnected, () => {")


def test_a_denied_microphone_shows_a_plain_message():
    assert "e?.name === 'NotAllowedError'" in PAGE and "The microphone is blocked." in PAGE


def test_the_page_records_when_the_server_names_the_caller_an_active_speaker():
    assert "RoomEvent.ActiveSpeakersChanged" in PAGE and "speakers.some((p) => p.isLocal)" in PAGE and "heard: []" in PAGE
