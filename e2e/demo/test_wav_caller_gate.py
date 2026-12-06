"""Offline tests for the wav_caller spend gate: no livekit, no network, temp ledger. Run: python3 -m unittest e2e/demo/test_wav_caller_gate.py"""
import fcntl, os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import wav_caller as w
import spend_gate as sg

OK = {"DEMO_LLM_OK": "1", "DEMO_SPEND_CAP_USD": "20"}  # the fixtures start at $5.20, above the $2 default
HEAD = "Total after x: 1 harness calls, ~$5.20 est. of $20.\n"


class Loopback(unittest.TestCase):
    def test_localhost_names_map_to_ipv4(self):
        self.assertEqual(w.loopback("ws://call.localhost:9980"), "ws://127.0.0.1:9980")
        self.assertEqual(w.loopback("wss://call.localhost:9980/x"), "wss://127.0.0.1:9980/x")

    def test_other_hosts_untouched(self):
        for u in ("ws://127.0.0.1:9980", "wss://livekit:9980", "wss://evil.localhost.example.com:9980", "wss://x.livekit.cloud"):
            self.assertEqual(w.loopback(u), u)


class Addressing(unittest.TestCase):
    def test_a_line_key_or_a_dialed_number_picks_the_body_and_the_number_is_not_kept(self):
        self.assertEqual(w.selector("main", None), {"line": "main"})
        self.assertEqual(w.selector("-", "+15550100002"), {"to_number": "+15550100002"})
        self.assertEqual(w.label("-", "+15550100002"), "dialed")
        self.assertEqual(w.label("main", None), "main")
        for bad in ("5550100002", "+1 555", "+0555010000", "x" * 20):
            with self.assertRaises(SystemExit): w.selector("-", bad)


class CreateHeaders(unittest.TestCase):
    def test_gateway_create_sends_the_csrf_header_and_exact_origin(self):
        seen = []
        class R:
            headers = {"Set-Cookie": "c=1; Path=/"}
            def read(self): return b'{"token": "t", "livekit_url": "ws://x"}'
        def fake(self, base, method, path, body, hdr):
            seen.append((path, hdr)); return R()
        orig, w.Call._do = w.Call._do, fake
        try:
            w.Call("main", sg.Reserved(sg._TOKEN))
        finally:
            w.Call._do = orig
        path, hdr = seen[0]
        self.assertEqual(path, "/customer/session")
        self.assertEqual(hdr.get("x-synapse-customer"), "1")
        self.assertEqual(hdr.get("Origin"), w.ORIGIN)


class Gate(unittest.TestCase):
    def setUp(self):
        sg.CALLS_MADE = 0
        self.p = Path(tempfile.mkdtemp()) / "l.md"

    def res(self, env=OK, **kw):
        return w.reservation("x", kw.pop("live", True), env, path=self.p, **kw)

    def refused(self, **kw):
        with self.assertRaises(SystemExit):
            with self.res(**kw): self.fail("call ran")

    def test_default_cap_is_6_under_the_approved_20(self):
        self.assertEqual(sg.APPROVED_CAP_USD, 20); self.assertEqual(sg.cap_usd({}), 6)

    def test_bad_cap_and_est_refuse(self):
        self.p.write_text(HEAD)
        for k in ("DEMO_SPEND_CAP_USD", "DEMO_CALL_EST_USD"):
            for v in ("nan", "inf", "-inf", "-1", "0", "", "abc"):
                self.refused(env={**OK, k: v})
        self.refused(env={**OK, "DEMO_SPEND_CAP_USD": "21"})

    def test_missing_or_corrupt_ledger_refuses_unless_init(self):
        self.refused()
        for bad in ("", "junk\n", "Total x ~$nan est. of $20.\n", "Total x ~$1.2.3 est. of $20.\n"):
            self.p.write_text(bad); self.refused()
        self.p.unlink()
        with self.res(init=True): pass
        self.assertTrue(self.p.exists())

    def test_live_and_env_required(self):
        self.p.write_text(HEAD)
        self.refused(live=False); self.refused(env={})

    def test_reserved_before_call_then_settled_and_cap(self):
        self.p.write_text(HEAD)
        with self.res() as i:
            self.assertIn("reserved", self.p.read_text())  # booked before the call is placed
            i["settle"] = "call abc"
        self.assertIn("call abc", self.p.read_text())
        self.assertAlmostEqual(w.ledger_total(self.p.read_text()), 5.21)
        sg.CALLS_MADE = 0
        self.refused(env={**OK, "DEMO_CALL_EST_USD": "15"})  # 5.21 + 15 > 20

    def test_crash_keeps_estimate_booked(self):
        self.p.write_text(HEAD)
        with self.assertRaises(RuntimeError):
            with self.res(): raise RuntimeError("boom")
        self.assertAlmostEqual(w.ledger_total(self.p.read_text()), 5.21)

    def test_max_calls_counts_in_process(self):
        self.p.write_text(HEAD)
        with self.res(max_calls=2): pass
        with self.res(max_calls=2): pass
        self.refused(max_calls=2)
        sg.CALLS_MADE = 0
        for n in (0, 6, -1): self.refused(max_calls=n)

    def test_lock_held_check_and_reserve_are_serialized(self):
        self.p.write_text(HEAD)
        r, wr = os.pipe()
        if os.fork() == 0:  # child holds the flock; parent's reservation must wait for it
            f = open(self.p, "r+"); fcntl.flock(f, fcntl.LOCK_EX); os.write(wr, b"1")
            import time; time.sleep(1); os._exit(0)
        os.read(r, 1); t = __import__("time").time()
        with self.res(): pass
        self.assertGreater(__import__("time").time() - t, 0.5); os.wait()

    def test_self_check(self):
        w.self_check()


if __name__ == "__main__":
    unittest.main()
