import json, pathlib, sys, tempfile, threading, unittest, http.server
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from rattle_agent import llm
from rattle_agent.agent import run_agent, Status
from rattle_agent.tools import Workspace

CHECK = f'"{sys.executable}" -c "import sys;sys.exit(0 if \'ok\' in open(\'proof.txt\').read() else 1)"'


def call(name, **args):
    return {"content": "", "tool_calls": [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]}


def scripted(msgs):
    it = iter(msgs)
    return lambda *a, **k: next(it)


def run(ws, msgs, **kw):
    return run_agent(ws, "sys", "task", base_url="x", api_key="k", model="m", chat=scripted(msgs), **kw)


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.d.name)
        (self.root / "proof.txt").write_text("bad")
        (self.root / "spec.txt").write_text("theorem")
        self.ws = Workspace(self.root, CHECK, protect=["spec.txt"], timeout=30)

    def tearDown(self):
        self.d.cleanup()

    def test_finish_rejected_until_checker_passes(self):
        r = run(self.ws, [call("finish"), call("write_file", path="proof.txt", content="ok"), call("finish")])
        self.assertEqual(r.status, Status.DONE)
        self.assertEqual(r.turns, 3)

    def test_model_cannot_edit_protected_spec(self):
        out = self.ws.write_file("spec.txt", "weaker")
        self.assertIn("refused", out)
        self.assertEqual((self.root / "spec.txt").read_text(), "theorem")

    def test_spec_changed_by_shell_blocks_finish(self):
        (self.root / "proof.txt").write_text("ok")
        (self.root / "spec.txt").write_text("changed outside write_file")
        r = run(self.ws, [call("finish")], max_turns=1)
        self.assertEqual(r.status, Status.MAX_TURNS)

    def test_path_escape_is_an_error_not_a_crash(self):
        r = run(self.ws, [call("read_file", path="../../etc/passwd"), call("finish")], max_turns=2)
        self.assertEqual(r.status, Status.MAX_TURNS)

    def test_max_turns(self):
        r = run(self.ws, [{"content": "thinking"}] * 3, max_turns=3)
        self.assertEqual(r.status, Status.MAX_TURNS)

    def test_llm_failure_is_reported(self):
        def boom(*a, **k):
            raise llm.LLMError("down")
        r = run_agent(self.ws, "s", "t", base_url="x", api_key="k", model="m", chat=boom)
        self.assertEqual(r.status, Status.LLM_FAILED)

    def test_check_timeout_returns_124_quickly(self):
        import time
        ws = Workspace(self.root, f'"{sys.executable}" -c "import time;time.sleep(30)"', timeout=0.5)
        t0 = time.time()
        self.assertEqual(ws.check()[0], 124)
        self.assertLess(time.time() - t0, 5)


class Note(unittest.TestCase):
    def test_session_note_names_command_and_protected_files(self):
        from rattle_agent.cli import session_note
        n = session_note("antt check src", ["src/Spec.antt"])
        self.assertIn("`antt check src`", n)
        self.assertIn("`src/Spec.antt`", n)
        self.assertIn("Use `check`", n)


class TextCalls(unittest.TestCase):
    def test_extract_variants(self):
        from rattle_agent.toolparse import extract_calls
        self.assertEqual(extract_calls('{"name": "check", "arguments": {}}'), [("check", {})])
        # R6: prose around the JSON now disqualifies the message; the fenced call alone is still accepted.
        self.assertEqual(extract_calls('ok\n```json\n{"name":"run","parameters":{"command":"ls"}}\n```'), [])
        self.assertEqual(extract_calls('```json\n{"name":"run","parameters":{"command":"ls"}}\n```'), [("run", {"command": "ls"})])
        self.assertEqual(extract_calls('<tool_call>{"name":"finish","arguments":"{\\"summary\\":\\"x\\"}"}</tool_call>'), [("finish", {"summary": "x"})])
        self.assertEqual(extract_calls('{"name": "rm_rf", "arguments": {}}'), [])
        self.assertEqual(extract_calls("no json { here"), [])

    def test_loop_works_with_text_tool_calls(self):
        d = tempfile.TemporaryDirectory(); root = pathlib.Path(d.name)
        (root / "proof.txt").write_text("bad")
        ws = Workspace(root, CHECK, timeout=30)
        text = lambda n, **a: {"content": json.dumps({"name": n, "arguments": a})}
        seen = []
        msgs = [text("finish"), text("write_file", path="proof.txt", content="ok"), text("finish")]
        it = iter(msgs)
        def chat(b, k, m, messages, tools):
            seen.append(messages[-1]); return next(it)
        r = run_agent(ws, "s", "t", base_url="x", api_key="k", model="m", chat=chat)
        d.cleanup()
        self.assertEqual(r.status, Status.DONE)
        self.assertTrue(all(m["role"] != "tool" for m in seen))   # results returned as user messages
        self.assertIn("[tool result: finish]", seen[1]["content"])


class Handler(http.server.BaseHTTPRequestHandler):
    seen = {}

    def do_POST(self):
        Handler.seen = {"path": self.path, "auth": self.headers["Authorization"],
                        "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))}
        out = json.dumps({"choices": [{"message": {"role": "assistant", "content": "hi"}}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class HTTP(unittest.TestCase):
    def test_openai_compatible_request(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            m = llm.chat(f"http://127.0.0.1:{srv.server_port}/v1", "KEY", "mod", [{"role": "user", "content": "x"}], [])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(m["content"], "hi")
        self.assertEqual(Handler.seen["path"], "/v1/chat/completions")
        self.assertEqual(Handler.seen["auth"], "Bearer KEY")
        self.assertEqual(Handler.seen["body"]["model"], "mod")


if __name__ == "__main__":
    unittest.main()
