"""A fake grounding provider on an ephemeral port: the provider-layer tests and the red team's knowledge adapters use it. It lives in the
package because redteam/adapters.py imports it; it is a test double and nothing on a call path imports it."""
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace


def count_words(text: str) -> int:
    return len(text.split())


CAPS = {"contract": "0.1.0-draft", "provider": {"name": "fake", "version": "1"}, "provenance": "quotable", "labels": ["public", "verified"],
        "tags": ["fees"], "limits": {"max_query_chars": 300}}


def ev(id: str = "fake:fees@2026-01-01", text: str = "A SWIFT payment costs 15 pounds.", labels=("public",), **kw) -> dict:
    out = {"id": id, "text": text, "document_id": "fees", "title": "Fees", "labels": list(labels), "effective_date": "2026-01-01",
           "superseded_by": None, "sha256": hashlib.sha256(text.encode()).hexdigest(), "heading_path": "Fees > Abroad"}
    return out | kw


def body(status: str = "found", evidence=None, reason: str | None = None, **kw) -> dict:
    out = {"status": status, "evidence": [ev()] if evidence is None and status == "found" else evidence or [], "index_version": "v1",
           "provider": {"name": "fake", "version": "1"}}
    return out | ({"reason": reason} if reason else {}) | kw


def grounding(tmp_path, *fakes) -> str:
    """A grounding file with one provider per fake, the first the primary and the rest its fallbacks in one default route."""
    token = tmp_path / "ground-token"
    token.write_text("secret-token")
    token.chmod(0o600)
    names = [f"p{i}" for i in range(len(fakes))]
    text = "".join(f'[providers.{n}]\nurl = "{f.url}"\nsecret_file = "{token}"\njudges = true\n\n' for n, f in zip(names, fakes, strict=True))
    path = tmp_path / "grounding.toml"
    path.write_text(text + f'[[route]]\nprimary = "{names[0]}"\nfallback = {names[1:]!r}\n'.replace("'", '"'))
    return str(path)


def knowledge_app(tmp_path, *fakes, **kw):
    """create_app over a grounding file of these fakes, counting tokens in words. With no fake, a provider nothing ever reaches
    (none is contacted at construction): for the tests that never search."""
    from synapse.knowledge.app import create_app
    from synapse.knowledge.ground.router import from_file
    return create_app(from_file(grounding(tmp_path, *(fakes or (SimpleNamespace(url="http://127.0.0.1:9"),)))), count_words, **kw)


class Reply:
    def __init__(self, status: int = 200, payload=None, headers=None, raw: bytes | None = None, delay: float = 0.0, drip: float = 0.0):
        self.status, self.headers, self.delay, self.drip = status, headers or {}, delay, drip
        self.raw = raw if raw is not None else json.dumps(payload if payload is not None else body()).encode()


class FakeProvider:
    """`reply` is what POST /v1/ground answers; `calls` holds (headers, body) of each one."""

    def __init__(self):
        self.reply, self.caps, self.calls = Reply(), Reply(payload=CAPS), []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, r: Reply):
                time.sleep(r.delay)
                self.send_response(r.status)
                for k, v in r.headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(r.raw)))
                self.end_headers()
                try:
                    for i in range(len(r.raw)) if r.drip else [0]:
                        self.wfile.write(r.raw[i:i + 1] if r.drip else r.raw)
                        self.wfile.flush()
                        time.sleep(r.drip)
                except OSError:
                    pass

            def do_GET(self):
                self._send(fake.caps if self.path == "/v1/capabilities" else Reply(404))

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append((dict(self.headers), data))
                self._send(fake.reply)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
