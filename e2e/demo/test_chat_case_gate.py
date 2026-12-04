"""Offline tests for chat_case spend gating: HTTP stubbed, temp ledger, no network, no LLM. Run: python3 -m unittest e2e/demo/test_chat_case_gate.py"""
import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import chat_case as c
import spend_gate as sg
import wav_caller as w

OK = {"DEMO_LLM_OK": "1"}
HEAD = "Total after x: 1 harness calls, ~$5.20 est. of $20.\n"


class Chat:
    id, h = "cid", {}


class ChatGate(unittest.TestCase):
    def setUp(self):
        sg.CALLS_MADE = 0
        self.p = Path(tempfile.mkdtemp()) / "l.md"
        self.posts, self.seen = [], []
        c.G.update(live=True, max_calls=3, init=False, ledger=self.p)
        c.os.environ["DEMO_LLM_OK"] = "1"
        c.os.environ.pop("DEMO_CALL_EST_USD", None); c.os.environ["DEMO_SPEND_CAP_USD"] = "20"  # fixtures start above the $2 default
        self._req = c.req
        def fake(base, method, path, body=None, hdr=None, timeout=30):
            self.posts.append(path); self.seen.append(self.p.read_text()); return 200, "{}", {}
        c.req = fake

    def tearDown(self):
        c.req = self._req

    def refused(self):
        n = len(self.posts)
        with self.assertRaises(SystemExit): c.post_llm("T", Chat, "hi")
        self.assertEqual(len(self.posts), n)  # nothing new was posted

    def test_reserved_before_post_and_counted(self):
        self.p.write_text(HEAD)
        self.assertEqual(c.post_llm("T", Chat, "hi")[0], 200)
        self.assertIn("chat_case[gate] T cid | reserved", self.seen[0])  # booked before the POST
        self.assertIn("posted 200", self.p.read_text())
        self.assertAlmostEqual(sg.ledger_total(self.p.read_text()), 5.21)

    def test_total_counts_wav_chat_and_legacy_lines(self):
        t = HEAD + "| d | wav_caller[gate] a | call 1 | ~$0.01 est. |\n| d | chat_case[D5] chat message | LLM call 1 this run | ~$0.01 est. |\n| d | chat_case[D5] correction | x | ~$-0.02 |\n"
        self.assertAlmostEqual(sg.ledger_total(t), 5.22)

    def test_bad_cap_est_refuse(self):
        self.p.write_text(HEAD)
        for k in ("DEMO_CALL_EST_USD", "DEMO_SPEND_CAP_USD"):
            for v in ("nan", "inf", "-1", "0", "abc"):
                c.os.environ[k] = v; self.refused()
            c.os.environ.pop(k)
        c.os.environ["DEMO_SPEND_CAP_USD"] = "21"; self.refused(); c.os.environ.pop("DEMO_SPEND_CAP_USD")

    def test_missing_or_corrupt_ledger_refuses_unless_init(self):
        self.refused()
        for bad in ("", "junk\n", "Total x ~$nan est. of $20.\n"):
            self.p.write_text(bad); self.refused()
        self.p.unlink(); c.G["init"] = True
        c.post_llm("T", Chat, "hi"); self.assertEqual(len(self.posts), 1)

    def test_cap_and_max_calls(self):
        self.p.write_text(HEAD)
        c.os.environ["DEMO_CALL_EST_USD"] = "15"; self.refused()  # 5.20 + 15 > 20
        c.os.environ.pop("DEMO_CALL_EST_USD")
        c.G["max_calls"] = 2
        c.post_llm("T", Chat, "a"); c.post_llm("T", Chat, "b"); self.refused()

    def test_live_and_env_required(self):
        self.p.write_text(HEAD)
        c.G["live"] = False; self.refused(); c.G["live"] = True
        c.os.environ.pop("DEMO_LLM_OK"); self.refused()

    def test_wav_call_class_needs_reservation(self):
        with self.assertRaisesRegex(RuntimeError, "needs a spend_gate reservation"): w.Call("main", {})
        with self.assertRaises(TypeError): sg.Reserved(settle="x")  # cannot be hand-built

    def test_per_call_amounts_parsed_or_refused(self):
        row = "| d | wav_caller[gate] a | reserved x | ~$%s est. |\n"
        for amt, want in (("1e-5", 5.20001), ("1E-05", 5.20001), (".5", 5.7), ("0.010000", 5.21)):
            self.assertAlmostEqual(sg.ledger_total(HEAD + row % amt), want, places=6)
        for amt in ("abc", "nan", "inf", "-1", "1e999"):
            with self.assertRaises(SystemExit): sg.ledger_total(HEAD + row % amt)

    def test_malformed_per_call_line_refuses(self):
        for bad in ("| d | chat_case[gate] a | reserved x | ~$0.01 |\n", "| d | d9[gate] a | reserved x | 0.01 est. |\n", "| d | wav_caller[gate] a | reserved x | ~$ est. |\n"):
            with self.assertRaises(SystemExit): sg.ledger_total(HEAD + bad)

    def test_tiny_est_booked_fixed_point(self):
        self.p.write_text(HEAD); c.os.environ["DEMO_CALL_EST_USD"] = "1e-5"
        c.post_llm("T", Chat, "hi")
        self.assertIn("~$0.000010 est.", self.p.read_text()); self.assertNotIn("e-05", self.p.read_text())
        self.assertAlmostEqual(sg.ledger_total(self.p.read_text()), 5.20001, places=6)
        c.os.environ["DEMO_CALL_EST_USD"] = "1e-9"; self.refused()

    def test_d9_cli(self):
        import subprocess
        g = str(Path(__file__).parent / "spend_gate.py"); self.p.write_text(HEAD)
        run = lambda *a, ok="1": subprocess.run([sys.executable, g, "reserve", "--label", "d9", "--ledger", str(self.p), *a], env={"PATH": "/usr/bin", "DEMO_SPEND_CAP_USD": "20", **({"DEMO_LLM_OK": "1"} if ok else {})}, capture_output=True, text=True)
        self.assertNotEqual(run("--est", "0.01").returncode, 0)  # no --live
        self.assertNotEqual(run("--live", ok="").returncode, 0)  # no DEMO_LLM_OK
        self.assertNotEqual(run("--live", "--est", "abc").returncode, 0)
        self.assertNotEqual(run("--live", "--est", "21").returncode, 0)  # past cap
        self.assertEqual(self.p.read_text(), HEAD)  # refusals book nothing
        r = run("--live", "--est", "1e-5"); self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("d9[gate] d9 | booked by CLI", self.p.read_text()); self.assertIn("~$0.000010 est.", self.p.read_text())


if __name__ == "__main__":
    unittest.main()
