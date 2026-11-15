"""Pins on provider-error scrubbing: `_scrubbed` hands back an error with the chain cut."""
import anthropic
import httpx

from synapse.providers.factory import _scrubbed


def test_scrubbed_error_has_no_cause_no_context_and_no_body():
    req = httpx.Request("POST", "http://127.0.0.1/v1/messages")
    resp = httpx.Response(429, request=req, json={"error": {"message": "SENTINEL-BODY"}})
    root = anthropic.RateLimitError("SENTINEL-BODY", response=resp, body={"error": "SENTINEL-BODY"})
    outer = anthropic.APIConnectionError(message="SENTINEL-BODY", request=req)
    outer.__cause__ = root
    clean = _scrubbed(outer)
    assert clean.__cause__ is None and clean.__context__ is None and getattr(clean, "body", None) is None
    assert "SENTINEL" not in str(clean)

