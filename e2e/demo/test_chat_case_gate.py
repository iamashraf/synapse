"""Offline tests for chat_case spend gating: HTTP stubbed, temp ledger, no network, no LLM. Run: python3 -m unittest e2e/demo/test_chat_case_gate.py"""
import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import chat_case as c
import spend_gate as sg
import wav_caller as w

OK = {"DEMO_LLM_OK": "1"}
HEAD = "Total after x: 1 harness calls, ~$5.20 est. of $8.\n"


class Chat:
    id, h = "cid", {}


class ChatGate(unittest.TestCase):
    def setUp(self):
        sg.CALLS_MADE = 0
        self.p = Path(tempfile.mkdtemp()) / "l.md"
        self.posts, self.seen = [], []
        c.G.update(live=True, max_calls=3, init=False, ledger=self.p)
        c.os.environ["DEMO_LLM_OK"] = "1"
        c.os.environ.pop("DEMO_CALL_EST_USD", None); c.os.environ.pop("DEMO_SPEND_CAP_USD", None)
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
        c.os.environ["DEMO_SPEND_CAP_USD"] = "9"; self.refused(); c.os.environ.pop("DEMO_SPEND_CAP_USD")

    def test_missing_or_corrupt_ledger_refuses_unless_init(self):
        self.refused()
        for bad in ("", "junk\n", "Total x ~$nan est. of $8.\n"):
            self.p.write_text(bad); self.refused()
        self.p.unlink(); c.G["init"] = True
        c.post_llm("T", Chat, "hi"); self.assertEqual(len(self.posts), 1)

    def test_cap_and_max_calls(self):
        self.p.write_text(HEAD)
        c.os.environ["DEMO_CALL_EST_USD"] = "2.9"; self.refused()  # 5.20 + 2.9 > 8
        c.os.environ.pop("DEMO_CALL_EST_USD")
        c.G["max_calls"] = 2
        c.post_llm("T", Chat, "a"); c.post_llm("T", Chat, "b"); self.refused()

    def test_live_and_env_required(self):
        self.p.write_text(HEAD)
        c.G["live"] = False; self.refused(); c.G["live"] = True
        c.os.environ.pop("DEMO_LLM_OK"); self.refused()

    def test_wav_call_class_needs_reservation(self):
        with self.assertRaises(RuntimeError): w.Call("main", {})


if __name__ == "__main__":
    unittest.main()
