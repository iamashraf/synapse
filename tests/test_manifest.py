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


def _optional_manifest(tmp_path, path, sha="0" * 64, optional="optional=true\n"):
    m = tmp_path / "m.toml"
    m.write_text(f'[[file]]\nname="o"\npath="{path}"\nsha256="{sha}"\nurl="https://x/o.onnx"\n{optional}approved=true\n')
    return m


def test_optional_missing_file_is_no_failure_even_strict(tmp_path):
    m = _optional_manifest(tmp_path, tmp_path / "o.onnx")
    for args in (("files",), ("files", "--strict")):
        assert run(m, *args).returncode == 0
    assert run(_optional_manifest(tmp_path, tmp_path / "o.onnx", optional=""), "files", "--strict").returncode == 1


def test_optional_present_file_gets_the_full_check(tmp_path):
    f = tmp_path / "o.onnx"; f.write_bytes(b"abc")
    r = run(_optional_manifest(tmp_path, f), "files", "--strict")
    assert r.returncode == 1 and "sha256 mismatch: o" in r.stdout
    assert run(_optional_manifest(tmp_path, f, sha=sha256_of(f)), "files", "--strict").returncode == 0
    g = tmp_path / "o.pkl"; g.write_bytes(b"abc")
    assert "format" in run(_optional_manifest(tmp_path, g, sha=sha256_of(g)), "files", "--strict").stdout


def _fetch_main(tmp_path, monkeypatch, argv, entries):
    from scripts import fetch_models
    calls = []
    monkeypatch.setattr(fetch_models, "load", lambda: {"file": entries})
    monkeypatch.setattr(fetch_models, "fetch", lambda e, **kw: calls.append((e["name"], kw)) or True)
    monkeypatch.setattr(sys, "argv", ["fetch_models.py", *argv])
    return fetch_models.main(), calls


def test_fetch_main_skips_optional_unless_asked(tmp_path, monkeypatch):
    entries = [{"name": "a", "url": "https://x/a"}, {"name": "b", "url": "https://x/b", "optional": True}]
    assert _fetch_main(tmp_path, monkeypatch, [], entries) == (0, [("a", {})])
    assert _fetch_main(tmp_path, monkeypatch, ["--with-optional"], entries)[1] == [("a", {}), ("b", {})]


def test_fetch_main_passes_the_entrys_max_bytes_and_rejects_bad_ones(tmp_path, monkeypatch, capsys):
    ok = {"name": "a", "url": "https://x/a", "max_bytes": 5}
    assert _fetch_main(tmp_path, monkeypatch, [], [ok])[1] == [("a", {"max_bytes": 5})]
    for bad in (0, -1, "9", True, 1.5):
        assert _fetch_main(tmp_path, monkeypatch, [], [{**ok, "max_bytes": bad}])[0] == 1
        assert "max_bytes" in capsys.readouterr().out


def test_fetch_honours_a_per_entry_limit_end_to_end(tmp_path, monkeypatch):
    import pytest
    from scripts import fetch_models
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "m.onnx").write_bytes(b"abcdef")
    srv = _serve(tmp_path / "src")
    try:
        e = {"name": "m", "path": "out/m.onnx", "sha256": sha256_of(tmp_path / "src" / "m.onnx"),
             "url": f"http://127.0.0.1:{srv.server_port}/m.onnx"}
        real = fetch_models.fetch
        monkeypatch.setattr(fetch_models, "load", lambda: {"file": [{**e, "max_bytes": 3}]})
        monkeypatch.setattr(fetch_models, "fetch", lambda e, **kw: real(e, allow_loopback=True, root=tmp_path, **kw))
        monkeypatch.setattr(sys, "argv", ["fetch_models.py"])
        assert fetch_models.main() == 1 and not (tmp_path / "out" / "m.onnx").exists()
        monkeypatch.setattr(fetch_models, "load", lambda: {"file": [{**e, "max_bytes": 6}]})
        assert fetch_models.main() == 0 and (tmp_path / "out" / "m.onnx").read_bytes() == b"abcdef"
    finally:
        srv.shutdown()
        srv.server_close()



def test_only_the_three_held_images_may_stay_unapproved_and_only_without_all(tmp_path):
    """otel-collector, prometheus and grafana may wait for the owner without blocking `stack.sh up`; `--all` (stack.sh otel)
    refuses them. Nothing else has a bypass: not a profile key, not another name, not a [[file]] with a held name."""
    m = tmp_path / "m.toml"
    held = '[[image]]\nname="otel-collector"\nref="x@sha256:1"\napproved=false\n[[image]]\nname="prometheus"\nref="y@sha256:2"\napproved=false\n[[image]]\nname="grafana"\nref="g@sha256:3"\napproved=false\n'
    m.write_text(held)
    assert run(m, "approved").returncode == 0
    r = run(m, "approved", "--all")
    assert r.returncode == 1 and "otel-collector" in r.stdout and "prometheus" in r.stdout and "grafana" in r.stdout
    for extra in ('[[image]]\nname="vllm"\nref="z@sha256:3"\nprofile="otel"\napproved=false\n',
                  '[[file]]\nname="grafana"\npath="f"\nsha256="0"\napproved=false\n',
                  '[[image]]\nname="vllm"\nref="z@sha256:3"\napproved="yes"\n'):
        m.write_text(held + extra)
        assert run(m, "approved").returncode == 1, extra
    m.write_text(held)
    assert run(m, "approved", "--profile").returncode == 0 and run(m, "approved", "--profile", "otel").returncode == 0  # no flag opens more


def test_refs_lists_compose_digest_pins_but_not_an_unapproved_held_image(tmp_path):
    """setup.sh pulls and stack.sh up requires `refs`: a held image that waits for the owner is neither pulled nor needed."""
    compose = tmp_path / "compose.yaml"
    compose.write_text("services:\n  a:\n    image: r/a@sha256:aa\n  otel-collector:\n    image: r/c@sha256:cc\n"
                       "  prometheus:\n    image: r/j@sha256:jj0\n  b:\n    image: localhost/b:latest\n")
    m = tmp_path / "m.toml"
    held = '[[image]]\nname="otel-collector"\nref="r/c@sha256:cc"\napproved={a}\n[[image]]\nname="prometheus"\nref="r/j@sha256:jj0"\napproved=false\n'
    m.write_text(held.format(a="false"))
    r = subprocess.run([sys.executable, str(SCRIPT), "refs", str(compose)], env={"MANIFEST": str(m)}, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.split() == ["r/a@sha256:aa"]
    m.write_text(held.format(a="true"))  # approved: pulled and required like any other
    r = subprocess.run([sys.executable, str(SCRIPT), "refs", str(compose)], env={"MANIFEST": str(m)}, capture_output=True, text=True)
    assert r.stdout.split() == ["r/a@sha256:aa", "r/c@sha256:cc"]


def test_placeholders_flags_zero_hashes_and_unknown_revisions_even_when_optional(tmp_path):
    """`files --strict` skips an optional entry that is not on disk, so it passes on an unfilled MLX entry; `placeholders` does not."""
    m = tmp_path / "m.toml"
    good = '[[file]]\nname="ok"\npath="f"\nsha256="%s"\noptional=true\napproved=true\n' % ("ab" * 32)
    m.write_text(good)
    assert run(m, "placeholders").returncode == 0 and run(m, "placeholders").stdout == ""
    for bad in ('[[file]]\nname="zero"\npath="f"\nsha256="%s"\noptional=true\napproved=true\n' % ("0" * 64),
                '[[file]]\nname="rev"\npath="snapshots/REVISION_PLACEHOLDER/w.safetensors"\nsha256="%s"\noptional=true\napproved=true\n' % ("ab" * 32),
                '[[file]]\nname="empty"\npath="f"\nsha256=""\noptional=true\napproved=true\n'):
        m.write_text(good + bad)
        assert run(m, "files", "--strict").returncode == 0  # the gap this closes
        r = run(m, "placeholders")
        assert r.returncode == 1 and r.stdout.split() == ["placeholder:", bad.split('name="')[1].split('"')[0]], bad


def test_the_repo_manifest_names_the_mlx_entries_that_are_still_placeholders():
    r = subprocess.run([sys.executable, str(SCRIPT), "placeholders"], capture_output=True, text=True)
    names = {line.split(": ", 1)[1] for line in r.stdout.splitlines()}
    if r.returncode == 0:  # filled in by the owner (docs: mlx-tts-runbook step 0)
        return
    assert names <= {"kokoro-82m-bf16-weights", "kokoro-82m-bf16-config", "kokoro-82m-bf16-voice-af_heart",
                     "kokoro-82m-bf16-voice-am_liam", "en_core_web_sm-3.8.0-wheel"}, names
