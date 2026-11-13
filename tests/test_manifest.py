import subprocess
import sys
from pathlib import Path

from scripts.verify_manifest import check, sha256_of

SCRIPT = Path(__file__).parent.parent / "scripts" / "verify_manifest.py"


def run(manifest, *args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], env={"MANIFEST": str(manifest)}, capture_output=True, text=True)


def test_check_passes_on_matching_file(tmp_path):
    f = tmp_path / "m.onnx"; f.write_bytes(b"abc")
    assert check({"name": "m", "path": str(f), "sha256": sha256_of(f)}) is None


def test_check_reports_mismatch_and_missing(tmp_path):
    f = tmp_path / "m.onnx"; f.write_bytes(b"abc")
    assert "sha256" in check({"name": "m", "path": str(f), "sha256": "0" * 64})
    assert "missing" in check({"name": "m", "path": str(tmp_path / "gone.onnx"), "sha256": "0" * 64})


def test_check_refuses_pickle_formats(tmp_path):
    for ext in (".pt", ".pth", ".pkl", ".bin", ".npy"):
        f = tmp_path / f"m{ext}"; f.write_bytes(b"abc")
        assert "format" in check({"name": "m", "path": str(f), "sha256": sha256_of(f)})


def test_format_override_needs_a_reason(tmp_path):
    f = tmp_path / "v.bin"; f.write_bytes(b"abc")
    e = {"name": "v", "path": str(f), "sha256": sha256_of(f)}
    assert check({**e, "format_checked": "npz of float arrays, loaded with allow_pickle=False"}) is None
    assert "format" in check({**e, "format_checked": ""})


def test_check_expands_tilde(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "m.onnx").write_bytes(b"abc")
    assert check({"name": "m", "path": "~/m.onnx", "sha256": sha256_of(tmp_path / "m.onnx")}) is None


def test_unfetched_file_with_url_is_skipped_unless_strict(tmp_path):
    m = tmp_path / "m.toml"
    m.write_text(f'[[file]]\nname="k"\npath="{tmp_path}/k.onnx"\nsha256="{"0" * 64}"\nurl="https://x/k.onnx"\napproved=true\n')
    ok = run(m, "files")
    assert ok.returncode == 0 and "not fetched: k" in ok.stdout
    strict = run(m, "files", "--strict")
    assert strict.returncode == 1 and "not fetched: k" in strict.stdout


def test_files_prints_one_line_per_failure(tmp_path):
    f = tmp_path / "m.onnx"; f.write_bytes(b"abc")
    m = tmp_path / "m.toml"
    m.write_text(f'[[file]]\nname="m"\npath="{f}"\nsha256="{"0" * 64}"\napproved=true\n')
    r = run(m, "files")
    assert r.returncode == 1 and r.stdout.count("\n") == 1 and "sha256" in r.stdout


def test_approved_fails_on_any_unapproved_entry(tmp_path):
    m = tmp_path / "m.toml"
    m.write_text('[[image]]\nname="a"\nref="x@sha256:1"\napproved=true\n[[build]]\nname="b"\napproved=false\n')
    r = run(m, "approved")
    assert r.returncode == 1 and "b" in r.stdout
    m.write_text('[[image]]\nname="a"\nref="x@sha256:1"\napproved=true\n')
    assert run(m, "approved").returncode == 0


def test_blank_format_checked_is_no_override(tmp_path):
    f = tmp_path / "v.pkl"; f.write_bytes(b"abc")
    assert "format" in check({"name": "v", "path": str(f), "sha256": sha256_of(f), "format_checked": " "})


def test_unknown_top_level_key_fails(tmp_path):
    m = tmp_path / "m.toml"
    m.write_text('[[images]]\nname="a"\napproved=false\n')
    for cmd in ("files", "approved"):
        r = run(m, cmd)
        assert r.returncode == 1 and "images" in r.stdout and r.stdout.count("\n") == 1


def test_entry_without_sha256_is_a_failure_line(tmp_path):
    f = tmp_path / "m.onnx"; f.write_bytes(b"abc")
    assert "sha256" in check({"name": "m", "path": str(f)})
    m = tmp_path / "m.toml"
    m.write_text(f'[[file]]\nname="m"\npath="{f}"\napproved=true\n')
    r = run(m, "files")
    assert r.returncode == 1 and "Traceback" not in r.stderr and "sha256" in r.stdout


def _serve(directory):
    import functools
    import http.server
    import threading
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_fetch_downloads_and_verifies(tmp_path):
    from scripts.fetch_models import fetch
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "m.onnx").write_bytes(b"abc")
    srv = _serve(tmp_path / "src")
    try:
        e = {"name": "m", "path": str(tmp_path / "out" / "m.onnx"), "sha256": sha256_of(tmp_path / "src" / "m.onnx"),
             "url": f"http://127.0.0.1:{srv.server_port}/m.onnx"}
        assert fetch(e, allow_loopback=True, root=tmp_path) is True
        assert (tmp_path / "out" / "m.onnx").read_bytes() == b"abc"
        assert fetch(e, allow_loopback=True, root=tmp_path) is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_deletes_partial_file_on_mismatch(tmp_path):
    import pytest
    from scripts.fetch_models import fetch
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "m.onnx").write_bytes(b"abc")
    srv = _serve(tmp_path / "src")
    try:
        e = {"name": "m", "path": str(tmp_path / "out" / "m.onnx"), "sha256": "0" * 64, "url": f"http://127.0.0.1:{srv.server_port}/m.onnx"}
        with pytest.raises(ValueError, match="mismatch"):
            fetch(e, allow_loopback=True, root=tmp_path)
        assert list((tmp_path / "out").iterdir()) == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_refuses_plain_http(tmp_path):
    import pytest
    from scripts.fetch_models import fetch
    e = {"name": "m", "path": str(tmp_path / "m.onnx"), "sha256": "0" * 64, "url": "http://127.0.0.1:1/m.onnx"}
    with pytest.raises(ValueError, match="non-https"):
        fetch(e)
    with pytest.raises(ValueError, match="non-https"):
        fetch({**e, "url": "http://example.com/m.onnx"}, allow_loopback=True)


def test_fetch_refuses_redirect_to_non_https(tmp_path):
    import http.server
    import threading

    import pytest
    from scripts.fetch_models import fetch

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://example.com/m.onnx")
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        e = {"name": "m", "path": "out/m.onnx", "sha256": "0" * 64, "url": f"http://127.0.0.1:{srv.server_port}/m.onnx"}
        with pytest.raises(ValueError, match="redirect"):
            fetch(e, allow_loopback=True, root=tmp_path)
        assert not list(tmp_path.rglob("*.part"))
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_refuses_path_outside_root(tmp_path):
    import pytest
    from scripts.fetch_models import fetch
    (tmp_path / "repo").mkdir()
    e = {"name": "m", "path": "../escape.onnx", "sha256": "0" * 64, "url": "https://example.com/m.onnx"}
    with pytest.raises(ValueError, match="outside"):
        fetch(e, root=tmp_path / "repo")


def test_fetch_stops_at_size_cap(tmp_path):
    import pytest
    from scripts.fetch_models import fetch
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "m.onnx").write_bytes(b"a" * 100)
    srv = _serve(tmp_path / "src")
    try:
        e = {"name": "m", "path": "out/m.onnx", "sha256": sha256_of(tmp_path / "src" / "m.onnx"), "url": f"http://127.0.0.1:{srv.server_port}/m.onnx"}
        with pytest.raises(ValueError, match="too large"):
            fetch(e, allow_loopback=True, max_bytes=10, root=tmp_path)
        assert list((tmp_path / "out").iterdir()) == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_tool_entries_are_accepted_and_need_approval(tmp_path):
    m = tmp_path / "m.toml"
    m.write_text('[[tool]]\nname="uv"\nversion="0.13.5"\napproved=true\n')
    assert run(m, "approved").returncode == 0
    m.write_text('[[tool]]\nname="uv"\nversion="0.13.5"\n')
    r = run(m, "approved")
    assert r.returncode == 1 and "not approved: uv" in r.stdout
