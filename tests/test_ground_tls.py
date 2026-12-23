"""The ground client over real TLS on loopback: the certificate is checked for the server name, and only the ground-provider
identity passes, before any request (and so the bearer) is sent. Model: tests/test_console_transcribe.py."""
import asyncio
import ssl

import pytest
from tlsutil import NOW, _files

from synapse.knowledge.ground.client import DEFAULT_PEER, GroundClient
from synapse.knowledge.ground.mapping import Unavailable
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES
from synapse.pki.store import write_identity

NAME = "host.containers.internal"   # on the provider certificate; the URL host (localhost) is on none


@pytest.fixture
def world(tmp_path, monkeypatch):
    ca = LocalCA.create(tmp_path / "ca", NOW)
    write_identity(tmp_path / "live", "knowledge-client", ca.issue(IDENTITIES["knowledge"], "client", NOW))
    monkeypatch.setenv("TLS_CLIENT_DIR", str(tmp_path / "live" / "knowledge-client"))

    other = LocalCA.create(tmp_path / "other", NOW)

    def serve_ctx(identity: str, client_trusted: bool) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*_files(ca.issue(IDENTITIES[identity], "server", NOW), tmp_path, identity))
        ctx.verify_mode = ssl.CERT_REQUIRED   # the provider demands the client certificate
        ctx.load_verify_locations(cadata=(ca if client_trusted else other).bundle_pem(NOW).decode())
        return ctx

    def call(identity: str, server_name: str | None, body: bytes = b"{}", client_trusted: bool = True, peer: str = DEFAULT_PEER):
        """(result, requests the server read): capabilities() against a server holding `identity`'s certificate."""
        seen = []

        async def answer(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
            except (ssl.SSLError, ConnectionError, asyncio.IncompleteReadError):
                return
            seen.append(1)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            await writer.drain()
            writer.close()

        async def run():
            server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=serve_ctx(identity, client_trusted))
            port = server.sockets[0].getsockname()[1]
            async with server:
                client = GroundClient(f"https://localhost:{port}", "secret-token", server_name=server_name, peer=peer)
                try:
                    return await client.capabilities(5.0)
                except Unavailable as e:
                    return e
                finally:
                    await client.aclose()

        return asyncio.run(run()), seen

    return call


def test_the_provider_identity_passes_under_the_name_on_its_certificate(world):
    assert world("ground-provider", NAME) == ({}, [1])


@pytest.mark.parametrize("name", [None, "wrong"])
def test_a_name_the_certificate_does_not_carry_fails_before_any_request(world, name):
    result, seen = world("ground-provider", name)
    assert isinstance(result, Unavailable) and seen == [] and result.reason == "tls"
    assert result.reason == "tls"


def test_another_stack_identity_with_the_same_name_fails_before_any_request(world):
    """The stt certificate also names host.containers.internal: the name check passes, the identity pin does not, and nothing is sent."""
    result, seen = world("stt", NAME)
    assert isinstance(result, Unavailable) and seen == [] and result.reason == "tls"


def test_the_peer_is_the_entrys_own_not_a_constant(world):
    assert world("stt", NAME, peer="stt") == ({}, [1])
    result, seen = world("ground-provider", NAME, peer="stt")
    assert isinstance(result, Unavailable) and seen == [] and result.reason == "tls"


def test_citesearch_has_its_own_pin_and_neither_certificate_passes_the_others_pin(world):
    own = "ground-provider-citesearch"
    assert world(own, NAME, peer=own) == ({}, [1])
    for held, pin in ((own, DEFAULT_PEER), (DEFAULT_PEER, own)):
        result, seen = world(held, NAME, peer=pin)
        assert isinstance(result, Unavailable) and seen == [] and result.reason == "tls"


def test_the_pinned_identity_is_a_real_stack_identity():
    assert DEFAULT_PEER == "ground-provider" and IDENTITIES[DEFAULT_PEER].server


def test_a_client_certificate_the_provider_refuses_is_closed_not_a_body_problem(world):
    """TLS 1.3 completes the client's handshake first and then resets the connection: no certificate error reaches the client."""
    result, seen = world("ground-provider", NAME, client_trusted=False)
    assert isinstance(result, Unavailable) and result.reason == "closed" and seen == []


def test_a_malformed_body_over_a_good_handshake_keeps_its_own_code(world):
    result, seen = world("ground-provider", NAME, body=b"not json")
    assert isinstance(result, Unavailable) and result.reason == "json" and seen == [1]


def test_the_code_is_all_the_error_says_no_certificate_or_url_text(world):
    result, _ = world("stt", NAME)
    assert str(result) == "tls" and result.__cause__ is None
