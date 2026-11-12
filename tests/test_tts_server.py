import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("tts_server", Path(__file__).parent.parent / "deploy" / "tts" / "server.py")
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)
parse_request = server.parse_request

VOICES = {"af_heart"}


def test_valid_request():
    assert parse_request(b'{"input":"hi","voice":"af_heart","response_format":"wav"}', VOICES) == ("hi", "af_heart", "wav", 1.0)


def test_defaults():
    assert parse_request(b'{"input":"hi"}', VOICES) == ("hi", "af_heart", "wav", 1.0)


@pytest.mark.parametrize("body", [b"", b"[]", b'{"input":""}', b'{"input":"x","voice":"nope"}',
    b'{"input":"x","speed":3}', b'{"input":"x","response_format":"mp3"}', b'{"input":"' + b"x" * 4097 + b'"}',
    b'{"input":"x","speed":true}', b'{"input":"' + b"x" * 65536 + b'"}'])
def test_bad_requests_rejected(body):
    with pytest.raises(ValueError):
        parse_request(body, VOICES)


@pytest.mark.parametrize("body", [b'{"input":"x","voice":["a"]}', b'{"input":"x","voice":{"a":1}}', b'{"input":["x"]}', b'{"input":5}'])
def test_non_string_fields_raise_value_error(body):
    with pytest.raises(ValueError):
        parse_request(body, VOICES)
