"""A fake grounding provider with the contract v0.3 write path (I1 to I8), on an ephemeral port. Test-only: nothing in synapse/ imports it.
It holds its own copy of the record hash so a mistake in the host's is not mirrored here."""
import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from synapse.redteam.ground_fakes import body as ground_body

READ, WRITE = "read-token-aaaa", "write-token-bbbb"
ID = r"[a-z0-9][a-z0-9-]{0,99}"
CAPS = {"contract": "0.3", "provider": {"name": "fake", "version": "1"}, "provenance": "quotable", "labels": ["public", "verified"], "tags": ["fees"],
        "limits": {"max_query_chars": 300, "max_document_bytes": 2000, "max_documents": 50, "document_id_pattern": f"^{ID}$", "reserved_ids": ["index", "log"]},
        "supports": {"ingest": True, "ingest_async": False}, "index_version": "v0"}


def record_sha(id, p) -> str:
    rec = {"id": id, "text": p["text"], "labels": sorted(set(p["labels"])), "effective_date": p["effective_date"], "tags": sorted(set(p.get("tags") or [])),
           "approved_by": p.get("approved_by") or "", "source": p.get("source") or "", "supersedes": sorted(set(p.get("supersedes") or []))}
    rec = {k: v for k, v in rec.items() if v not in ("", [], None)} | ({"keep_superseded": True} if p.get("keep_superseded") is True else {})
    return hashlib.sha256(json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


class Reply:
    def __init__(self, status=200, payload=None, headers=None, raw=None, delay=0.0):
        self.status, self.headers, self.delay = status, headers or {}, delay
        self.raw = raw if raw is not None else json.dumps(payload if payload is not None else {}).encode()


def err(status, code, field=None, **headers) -> Reply:
    return Reply(status, {"error": code, **({"field": field} if field else {})}, headers)


class IngestFake:
    """.docs: id -> record; .tombstones: id -> record of the withdrawal; .log: (method, path, headers, body bytes) of every request."""

    def __init__(self, caps=None, page_size=100):
        self.caps = {**CAPS, **(caps or {})}
        self.page_size, self.version, self.docs, self.tombstones, self.log, self.faults = page_size, 0, {}, {}, [], []
        self.lock = threading.Lock()
        self.ground_evidence: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                with fake.lock:
                    fake.log.append((self.command, self.path, dict(self.headers), raw))
                    reply = fake.take_fault(self.command, self.path) or fake.handle(self.command, self.path, self.headers, raw)
                time.sleep(reply.delay)
                self.send_response(reply.status)
                for k, v in reply.headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(reply.raw)))
                self.end_headers()
                try:
                    self.wfile.write(reply.raw)
                except OSError:
                    pass

            do_GET = do_PUT = do_DELETE = do_POST = _go

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def fault(self, method, prefix, reply, times=1):
        self.faults.append([method, prefix, reply, times])

    def take_fault(self, method, path):
        for f in self.faults:
            if f[0] == method and path.startswith(f[1]) and f[3] > 0:
                f[3] -= 1
                return f[2]
        return None

    def calls(self, method=None, prefix="/v1/documents"):
        return [c for c in self.log if (method is None or c[0] == method) and c[1].startswith(prefix)]

    def bump(self) -> str:
        self.version += 1
        return f"v{self.version}"

    def state(self, id, rec, withdrawn=False) -> dict:
        out = {"id": id, "revision": rec["revision"], "state": "withdrawn" if withdrawn else rec.get("state", "indexed"), "content_sha256": rec["content_sha256"],
               "record_sha256": rec["record_sha256"], "labels": sorted(rec["labels"]), "index_version": f"v{self.version}", "updated_at": "2026-12-22T10:00:00Z"}
        if rec.get("tags"):
            out["tags"] = sorted(rec["tags"])
        if rec.get("supersedes"):
            out["supersedes"] = sorted(rec["supersedes"])
        if rec.get("superseded_by"):
            out["superseded_by"], out["valid_until"] = rec["superseded_by"], rec["valid_until"]
        if withdrawn:
            out["withdrawn_index_version"] = rec["withdrawn_index_version"]
        return out

    def handle(self, method, path, headers, raw) -> Reply:
        url = urlparse(path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        auth = headers.get("Authorization", "")
        if url.path in ("/v1/capabilities", "/v1/ground"):
            if auth != f"Bearer {READ}":
                return err(401, "unauthorized")
            if url.path == "/v1/capabilities":
                return Reply(200, {**self.caps, "index_version": f"v{self.version}"})
            return Reply(200, ground_body("found", self.ground_evidence, index_version=f"v{self.version}") if self.ground_evidence else ground_body("none", reason="not_in_corpus", index_version=f"v{self.version}"))
        if not url.path.startswith("/v1/documents"):
            return err(404, "invalid")
        if not self.caps["supports"].get("ingest"):
            return err(404, "invalid")
        if auth != f"Bearer {WRITE}":
            return err(401, "unauthorized")
        if url.path == "/v1/documents":
            return self.list(q)
        id = url.path.rsplit("/", 1)[1]
        if method == "GET":
            if id in self.docs:
                return Reply(200, self.state(id, self.docs[id]))
            return Reply(200, self.state(id, self.tombstones[id], True)) if id in self.tombstones else err(404, "invalid")
        if method == "DELETE":
            return self.delete(id, q.get("reason", "withdrawn"))
        if method == "PUT":
            return self.put(id, raw, q.get("dry_run") == "true")
        return err(405, "invalid")

    def list(self, q) -> Reply:
        rows = sorted([(i, self.state(i, r)) for i, r in self.docs.items()] + [(i, self.state(i, r, True)) for i, r in self.tombstones.items()])
        rows = [s for _, s in rows if not q.get("state") or s["state"] == q["state"]]
        start = int(q.get("cursor") or 0)
        page = rows[start:start + self.page_size]
        return Reply(200, {"documents": page, **({"next": str(start + self.page_size)} if start + self.page_size < len(rows) else {})})

    def delete(self, id, reason) -> Reply:
        if reason not in ("withdrawn", "unrouted"):
            return err(422, "invalid", "reason")
        if reason == "unrouted":
            self.docs.pop(id, None)
            self.bump()
            return Reply(200, {"id": id, "revision": 0, "state": "unrouted", "index_version": f"v{self.version}"})
        if id in self.tombstones:
            return Reply(200, self.state(id, self.tombstones[id], True))
        rec = self.docs.pop(id, None) or {"revision": 0, "content_sha256": "0" * 64, "record_sha256": "0" * 64, "labels": []}
        self.tombstones[id] = rec | {"withdrawn_index_version": self.bump()}
        return Reply(200, self.state(id, self.tombstones[id], True))

    def put(self, id, raw, dry) -> Reply:
        lim = self.caps["limits"]
        if len(raw) > 6 * lim["max_document_bytes"] + 16384:
            return err(413, "too_large")
        try:
            p = json.loads(raw)
        except ValueError:
            return err(422, "invalid")
        if not re.fullmatch(lim["document_id_pattern"], id) or id in lim["reserved_ids"]:
            return err(422, "invalid", "id")
        text = p.get("text")
        if not isinstance(text, str) or not text.startswith("# ") or "\n\n" not in text or text.startswith("---"):
            return err(422, "invalid", "text")
        if hashlib.sha256(text.encode()).hexdigest() != p.get("content_sha256"):
            return err(422, "sha_mismatch")
        if len(text.encode()) > lim["max_document_bytes"]:
            return err(413, "too_large", "text")
        if not p.get("labels"):
            return err(422, "invalid", "labels")
        allow = self.caps.get("ingest_labels")
        if allow is not None and not set(p["labels"]) <= set(allow):
            return err(403, "label_not_allowed")
        if id in p.get("supersedes", []):
            return err(422, "invalid", "supersedes")
        if id in self.tombstones:
            return err(409, "withdrawn")
        if id not in self.docs and len(self.docs) >= lim["max_documents"]:
            return err(413, "too_large", "documents")
        rec_sha, rev = record_sha(id, p), p.get("revision", 1)
        live = self.docs.get(id)
        if live and rev < live["revision"]:
            return err(409, "stale_revision")
        if live and rev == live["revision"] and live["record_sha256"] != rec_sha:
            return err(409, "revision_conflict")
        if dry:
            return Reply(200, {"valid": True, "id": id, "revision": rev, "record_sha256": rec_sha, "content_sha256": p["content_sha256"], "index_version": f"v{self.version}"})
        rec = {"revision": rev, "content_sha256": p["content_sha256"], "record_sha256": rec_sha, "labels": p["labels"], "tags": p.get("tags"), "supersedes": p.get("supersedes"), "keep": bool(p.get("keep_superseded")), "text": text}
        if live and live["revision"] == rev:
            return Reply(200, self.state(id, live))   # an exact repeat: no new index_version
        before = set(live.get("supersedes") or ()) if live and live.get("keep") else set()
        if before and not p.get("keep_superseded"):
            return err(422, "invalid", "keep_superseded")   # E7: a later revision keeps keep_superseded...
        if before and not before <= set(p.get("supersedes") or ()):
            return err(422, "invalid", "supersedes")   # ...and every id it superseded: a shorter list is a supersedes error
        if not p.get("keep_superseded") and any(self.docs.get(t, {}).get("superseded_by") for t in p.get("supersedes", [])):
            return err(409, "superseded")   # E5: a tombstoning PUT never names an edition that is retained
        if p.get("keep_superseded"):   # contract v0.4 retain: a target must be live and indexed (E4), and stays, linked
            if self.caps["supports"].get("supersedes_mode") != "retain" or any(t not in before and (t not in self.docs or self.docs[t].get("state", "indexed") != "indexed") for t in p["supersedes"]):
                return err(422, "invalid", "supersedes")   # E4: a target must be indexed, unless this record already holds it
            for t in p["supersedes"]:
                if t in self.docs:
                    self.docs[t] |= {"superseded_by": id, "valid_until": p["effective_date"]}
            self.docs[id] = rec
            self.bump()
            return Reply(200, self.state(id, rec))
        self.docs[id] = rec
        for old in p.get("supersedes", []):
            self.docs.pop(old, None)
            self.tombstones[old] = {"revision": 0, "content_sha256": "0" * 64, "record_sha256": "0" * 64, "labels": [], "withdrawn_index_version": f"v{self.version + 1}"}
        self.bump()
        return Reply(200, self.state(id, rec))
