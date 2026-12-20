"""Usage logging and INVALID marking in the agent loop, and the run_bench driver (with a scripted local server)."""
import contextlib, http.server, io, json, os, pathlib, sys, tempfile, threading, time, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from rattle_agent import llm
from rattle_agent.agent import run_agent, Status
from rattle_agent.tools import Workspace
import run_bench, score

CHECK = f'"{sys.executable}" -c "import sys;sys.exit(0 if \'ok\' in open(\'proof.txt\').read() else 1)"'
ANTT = score.find_antt(None)


def call(name, usage=None, **args):
    m = {"content": "", "tool_calls": [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]}
    if usage is not None:
        m["usage"] = {"prompt_tokens": usage}
    return m


def scripted(msgs):
    it = iter(msgs)
    return lambda *a, **k: next(it)


class Usage(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.d.name)
        (self.root / "proof.txt").write_text("bad")
        self.ws = Workspace(self.root, CHECK, protect=[], timeout=30)

    def tearDown(self):
        self.d.cleanup()

    def run_it(self, msgs, **kw):
        return run_agent(self.ws, "sys", "task", base_url="x", api_key="k", model="m", chat=scripted(msgs), **kw)

    def test_prompt_tokens_are_logged_every_turn(self):
        seen = []
        r = self.run_it([call("check", usage=100), call("write_file", usage=150, path="proof.txt", content="ok"),
                         call("finish", usage=200)], on_usage=lambda t, u: seen.append((t, u["prompt_tokens"])))
        self.assertEqual(r.status, Status.DONE)
        self.assertEqual(r.prompt_tokens, [100, 150, 200])
        self.assertEqual(seen, [(1, 100), (2, 150), (3, 200)])

    def test_missing_usage_is_none_not_an_error(self):
        r = self.run_it([call("write_file", path="proof.txt", content="ok"), call("finish")])
        self.assertEqual(r.status, Status.DONE)
        self.assertEqual(r.prompt_tokens, [None, None])

    def test_invalid_at_ninety_percent_of_ctx(self):
        r = self.run_it([call("check", usage=899), call("check", usage=900), call("finish", usage=1)], ctx=1000)
        self.assertEqual(r.status, Status.INVALID)
        self.assertEqual(r.turns, 2)
        self.assertEqual(r.prompt_tokens, [899, 900])

    def test_below_ninety_percent_is_valid_and_no_ctx_never_invalid(self):
        r = self.run_it([call("write_file", usage=899, path="proof.txt", content="ok"), call("finish", usage=899)], ctx=1000)
        self.assertEqual(r.status, Status.DONE)
        r = self.run_it([call("write_file", usage=10 ** 9, path="proof.txt", content="ok"), call("finish")])
        self.assertEqual(r.status, Status.DONE)

    def test_usage_is_not_sent_back_to_the_model(self):
        sent = []

        def chat(base, key, model, messages, tools):
            sent.append(json.dumps(messages))
            return call("check", usage=5) if len(sent) == 1 else call("finish", usage=6)

        run_agent(self.ws, "sys", "task", base_url="x", api_key="k", model="m", chat=chat, max_turns=2)
        self.assertNotIn("prompt_tokens", sent[1])

    def test_message_callback_sees_everything(self):
        msgs = []
        self.run_it([call("write_file", path="proof.txt", content="ok"), call("finish")], on_message=msgs.append)
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "tool", "assistant"])


class Scripted(http.server.BaseHTTPRequestHandler):
    script = []          # list of (message dict, prompt_tokens); the last one repeats
    delay = 0.0
    count = 0

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(Scripted.delay)
        i = min(Scripted.count, len(Scripted.script) - 1)
        Scripted.count += 1
        msg, pt = Scripted.script[i]
        out = json.dumps({"choices": [{"message": {"role": "assistant", **msg}}],
                          "usage": {"prompt_tokens": pt, "completion_tokens": 1}}).encode()
        try:
            self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
            self.wfile.write(out)
        except OSError:
            pass

    def log_message(self, *a):
        pass


class Server:
    def __init__(self, script, delay=0.0):
        Scripted.script, Scripted.delay, Scripted.count = script, delay, 0
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/v1"

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


def tool(name, **args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args)}}]}


def bench(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        rc = run_bench.main(list(argv))
    return rc, out.getvalue()


class Driver(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        (self.tmp / "prompt.md").write_text("You prove things.\n", encoding="utf-8")
        self.lib = self.tmp / "lib"
        self.lib.mkdir()
        self.base = ["--prompt", str(self.tmp / "prompt.md"), "--results-dir", str(self.tmp / "results"),
                     "--model", "m", "--api-key-env", "NO_SUCH_KEY_VAR"]

    def lines(self, run_id, name):
        p = self.tmp / "results" / run_id / name
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]

    def test_total_budget_zero_stops_cleanly_without_running_anything(self):
        rc, out = bench(*self.base, "--antt", sys.executable, "--antt-lib", str(self.lib), "--tasks", "c1,c2",
                        "--attempts", "3", "--total-budget-seconds", "0", "--run-id", "b0", "--base-url", "http://127.0.0.1:1/v1")
        self.assertEqual(rc, 0, out)
        s = json.loads((self.tmp / "results/b0/summary.json").read_text(encoding="utf-8"))
        self.assertEqual((s["attempts_run"], s["attempts_skipped_for_budget"], s["stopped"]),
                         (0, 6, "total budget exhausted"))
        self.assertIn("inconclusive", s["note"])

    def test_attempt_timeout_is_enforced_and_recorded(self):
        srv = Server([(tool("check"), 10)], delay=30)
        try:
            t0 = time.monotonic()
            rc, out = bench(*self.base, "--antt", sys.executable, "--antt-lib", str(self.lib), "--tasks", "c1",
                            "--attempt-timeout", "3", "--run-id", "to", "--base-url", srv.url)
            took = time.monotonic() - t0
        finally:
            srv.close()
        self.assertLess(took, 25)
        s = json.loads((self.tmp / "results/to/summary.json").read_text(encoding="utf-8"))
        self.assertEqual((s["timeouts"], s["passed"], s["attempts_run"]), (1, 0, 1))
        recs = self.lines("to", "c1.1.jsonl")
        self.assertEqual(recs[0]["type"], "header")
        self.assertEqual(recs[-1]["type"], "verdict")
        self.assertFalse(recs[-1]["verdict"]["passed"])

    @unittest.skipUnless(ANTT, "antt checker binary not found: set ANTT_BIN to run these tests")
    def test_end_to_end_pass_and_transcript(self):
        ref = (ROOT / "benchmark/tasks/c2/reference/Proofs.antt").read_text(encoding="utf-8")
        srv = Server([(tool("write_file", path="src/Proofs.antt", content=ref), 120), (tool("finish"), 180)])
        try:
            rc, out = bench(*self.base, "--antt", ANTT, "--tasks", "c2", "--ctx", "4096", "--run-id", "e2e",
                            "--base-url", srv.url)
        finally:
            srv.close()
        self.assertEqual(rc, 0, out)
        s = json.loads((self.tmp / "results/e2e/summary.json").read_text(encoding="utf-8"))
        self.assertEqual((s["passed"], s["valid"], s["invalid"]), (1, 1, 0), s)
        recs = self.lines("e2e", "c2.1.jsonl")
        types = [r["type"] for r in recs]
        self.assertEqual(types[0], "header")
        self.assertEqual(types[-1], "verdict")
        self.assertIn("diff", types)
        self.assertEqual([r["prompt_tokens"] for r in recs if r["type"] == "usage"], [120, 180])
        h = recs[0]
        for k in ("model", "settings", "prompt_sha256", "task_sha256", "ctx"):
            self.assertIn(k, h)
        self.assertEqual(h["prompt_sha256"], run_bench.sha256_text(self.tmp / "prompt.md"))
        self.assertTrue(any(r["type"] == "message" and r["message"]["role"] == "system" for r in recs))
        diff = next(r for r in recs if r["type"] == "diff")["diff"]
        self.assertIn("+++ b/src/Proofs.antt", diff)
        self.assertTrue(recs[-1]["verdict"]["passed"])

    @unittest.skipUnless(ANTT, "antt checker binary not found: set ANTT_BIN to run these tests")
    def test_end_to_end_invalid_attempt_is_not_a_pass(self):
        ref = (ROOT / "benchmark/tasks/c2/reference/Proofs.antt").read_text(encoding="utf-8")
        srv = Server([(tool("write_file", path="src/Proofs.antt", content=ref), 3900), (tool("finish"), 3950)])
        try:
            rc, out = bench(*self.base, "--antt", ANTT, "--tasks", "c2", "--ctx", "4096", "--run-id", "inv",
                            "--base-url", srv.url)
        finally:
            srv.close()
        s = json.loads((self.tmp / "results/inv/summary.json").read_text(encoding="utf-8"))
        self.assertEqual((s["passed"], s["valid"], s["invalid"]), (0, 0, 1), s)
        self.assertIn("inconclusive", s["note"])
        att = next(r for r in self.lines("inv", "c2.1.jsonl") if r["type"] == "attempt")
        self.assertTrue(att["invalid"])
        self.assertFalse(att["passed"])

    def test_unknown_task_is_refused(self):
        with self.assertRaises(SystemExit):
            bench(*self.base, "--antt", sys.executable, "--antt-lib", str(self.lib), "--tasks", "nope")


if __name__ == "__main__":
    unittest.main()
