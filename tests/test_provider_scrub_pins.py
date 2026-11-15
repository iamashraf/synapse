"""Pins on provider-error scrubbing: `_scrubbed` hands back an error with the chain cut, and `_error_facts` logs a model id only if it has the charset of one."""
import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from synapse.providers.factory import _error_facts, _scrubbed


def test_scrubbed_error_has_no_cause_no_context_and_no_body():
    req = httpx.Request("POST", "http://127.0.0.1/v1/messages")
    resp = httpx.Response(429, request=req, json={"error": {"message": "SENTINEL-BODY"}})
    root = anthropic.RateLimitError("SENTINEL-BODY", response=resp, body={"error": "SENTINEL-BODY"})
    outer = anthropic.APIConnectionError(message="SENTINEL-BODY", request=req)
    outer.__cause__ = root
    clean = _scrubbed(outer)
    assert clean.__cause__ is None and clean.__context__ is None and getattr(clean, "body", None) is None
    assert "SENTINEL" not in str(clean)


@pytest.mark.parametrize("model,kept", [("claude-haiku-5-5", True), ("gpt-4o.mini_v1", True), ("a" * 64, True),
                                        ("a" * 65, False), ("", False), ("m x", False), ("m\nx", False),
                                        ("m;x", False), ("SENTINEL body text", False), ("a/b", False), ("a:b", False)])
def test_model_is_logged_only_with_a_model_id_charset(model, kept):
    resp = SimpleNamespace(content=b"{}", headers={}, request=SimpleNamespace(content=json.dumps({"model": model}).encode()))
    assert (_error_facts(resp).get("model") == model) is kept
