"""Retry on server errors, transcript fields, scan narrowing, summarize.py and rescore.py."""
import contextlib, http.server, io, json, os, pathlib, sys, tempfile, threading, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from rattle_agent import llm, agent
from rattle_agent.agent import run_agent, Status
from rattle_agent.tools import Workspace
import run_bench, score, summarize, rescore

TASKS = ROOT / "benchmark" / "tasks"
ANTT = score.find_antt(None)
CHECK = f'"{sys.executable}" -c "import sys;sys.exit(0 if \'ok\' in open(\'proof.txt\').read() else 1)"'
E500 = llm.LLMError('HTTP 500: {"error":{"message":"XML syntax error on line 3"}}', 500)


def call(name, **args):
    return {"content": "", "tool_calls": [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]}


def sequence(items):
    """chat stub: each item is a message to return or an exception to raise; records what it was sent."""
    it = iter(items)
    sent = []

    def chat(base, key, model, messages, tools):
        sent.append(json.dumps(messages))
        x = next(it)
        if isinstance(x, Exception):
            raise x
        return x
    chat.sent = sent
    return chat


class Retry(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.root = pathlib.Path(self.d.name)
        (self.root / "proof.txt").write_text("bad")
        self.ws = Workspace(self.root, CHECK, protect=[], timeout=30)
        self.sleeps = []

    def run_it(self, items, **kw):
        chat = sequence(items)
        r = run_agent(self.ws, "sys", "task", base_url="x", api_key="k", model="m", chat=chat,
                      sleep=self.sleeps.append, **kw)
        return r, chat

    def test_500_is_retried_on_the_same_turn_without_adding_messages(self):
        msgs, seen = [], []
        r, chat = self.run_it([E500, call("write_file", path="proof.txt", content="ok"), call("finish")],
                              on_message=msgs.append, on_retry=lambda t, n, e: seen.append((t, n)))
        self.assertEqual((r.status, r.turns, r.retries), (Status.DONE, 2, 1))
        self.assertEqual(seen, [(1, 1)])
        self.assertEqual(chat.sent[0], chat.sent[1])                     # the retry sent the identical conversation
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "tool", "assistant"])
        self.assertEqual(self.sleeps, [agent.RETRY_BACKOFF_SECONDS])

    def test_backoff_grows_and_two_retries_per_turn_then_failure(self):
        r, _ = self.run_it([E500, E500, E500, call("finish")])
        self.assertEqual((r.status, r.retries, r.turns), (Status.LLM_FAILED, 2, 1))
        self.assertEqual(self.sleeps, [1.0, 2.0])
        self.assertIn("HTTP 500", r.detail)

    def test_two_retries_then_success_is_fine(self):
        r, _ = self.run_it([E500, E500, call("write_file", path="proof.txt", content="ok"), call("finish")])
        self.assertEqual((r.status, r.retries), (Status.DONE, 2))

    def test_other_5xx_codes_are_retried(self):
        for code in (502, 503, 504):
            r, _ = self.run_it([llm.LLMError("x", code), call("write_file", path="proof.txt", content="ok"),
                                call("finish")])
            self.assertEqual((r.status, r.retries), (Status.DONE, 1), code)

    def test_not_retried(self):
        for e in (llm.LLMError("HTTP 401: no", 401), llm.LLMError("HTTP 404: no", 404),
                  llm.LLMError("HTTP 400: bad json", 400), llm.LLMError("HTTP 501: no", 501),
                  llm.LLMError("[Errno 111] Connection refused"), llm.LLMError("timed out")):
            r, chat = self.run_it([e, call("finish")])
            self.assertEqual((r.status, r.retries), (Status.LLM_FAILED, 0), str(e))
            self.assertEqual(len(chat.sent), 1)
        self.assertEqual(self.sleeps, [])

    def test_attempt_total_is_bounded_and_retries_are_not_turns(self):
        items = []
        for _ in range(agent.MAX_RETRIES_PER_ATTEMPT + 1):
            items += [E500, call("check")]
        r, _ = self.run_it(items, max_turns=50)
        self.assertEqual((r.status, r.retries), (Status.LLM_FAILED, agent.MAX_RETRIES_PER_ATTEMPT))
        self.assertEqual(r.turns, agent.MAX_RETRIES_PER_ATTEMPT + 1)       # the failing turn, not turns + retries

    def test_retries_do_not_use_up_max_turns(self):
        r, _ = self.run_it([E500, call("check"), E500, call("check")], max_turns=2)
        self.assertEqual((r.status, r.turns, r.retries), (Status.MAX_TURNS, 2, 2))

    def test_http_400_context_error_is_invalid(self):
        for text in ("HTTP 400: context length exceeded", "HTTP 400: prompt is too long", "HTTP 400: maximum Context"):
            r, _ = self.run_it([llm.LLMError(text, 400)])
            self.assertEqual(r.status, Status.INVALID, text)

    def test_extra_assistant_fields_reach_the_transcript_but_not_the_server(self):
        msgs = []
        first = {**call("check"), "reasoning_content": "thinking hard", "reasoning": "r2", "usage": {"prompt_tokens": 3}}
        r, chat = self.run_it([first, call("finish")], on_message=msgs.append, max_turns=2)
        asst = [m for m in msgs if m["role"] == "assistant"][0]
        self.assertEqual((asst["reasoning_content"], asst["reasoning"]), ("thinking hard", "r2"))
        self.assertNotIn("usage", asst)
        self.assertNotIn("thinking hard", chat.sent[1])

    def test_http_500_from_a_real_server_carries_its_status(self):
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(500); self.send_header("Content-Length", "2"); self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(llm.LLMError) as cm:
                llm.chat(f"http://127.0.0.1:{srv.server_port}/v1", "k", "m", [], [])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(cm.exception.status, 500)


class ScanNarrowing(unittest.TestCase):
    def test_identifiers_named_like_keywords_are_not_rejected(self):
        ok = ("from std.Bool use Bool\nlemma-using = Axiom\nf = admit x\ng = h unsafe\nAxiom : Bool\n"
              "pub thm : Bool\nthm = trustme-not\n")
        self.assertEqual(score.scan_source("x", ok), [])
        self.assertEqual(score.scan_source("x", "foo = Axiom\nbar = admit\nbaz = unsafe\n"), [])

    def test_declaration_forms_are_still_rejected(self):
        for bad in ("axiom a : Unit\n", "  axiom a : Unit\n", "pub axiom a : Unit\n", "axiom pub thm : Bool\n",
                    "postulate p : Unit\n", "unsafe f : Unit\n", "pub unsafe f : Unit\n", "f = sorry\n",
                    "from Prim.Axiom use lem\n", "f = {! x !}\n", "f = ?h\n"):
            self.assertTrue(score.scan_source("x", bad), bad)


class BenchDriver(unittest.TestCase):
    """run_bench with a server that answers 500 once and then returns a reply without usage."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        (self.tmp / "prompt.md").write_text("x\n", encoding="utf-8")
        (self.tmp / "lib").mkdir()

    def serve(self, handler):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return f"http://127.0.0.1:{srv.server_port}/v1"

    def bench(self, url, run_id, *extra):
        env = {"RATTLE_REASONING_EFFORT": "low"}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                run_bench.main(["--prompt", str(self.tmp / "prompt.md"), "--results-dir", str(self.tmp / "res"),
                                "--model", "m", "--api-key-env", "NO_SUCH_VAR", "--antt", sys.executable,
                                "--antt-lib", str(self.tmp / "lib"), "--tasks", "c1", "--max-turns", "2",
                                "--run-id", run_id, "--base-url", url, *extra])
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        recs = [json.loads(x) for x in (self.tmp / "res" / run_id / "c1.1.jsonl").read_text(encoding="utf-8").splitlines()]
        return recs, json.loads((self.tmp / "res" / run_id / "summary.json").read_text(encoding="utf-8"))

    def handler(self, with_usage):
        class H(http.server.BaseHTTPRequestHandler):
            n = 0

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                H.n += 1
                if H.n == 1:
                    out, code = b'{"error":{"message":"XML syntax error on line 3"}}', 500
                else:
                    body = {"choices": [{"message": {"role": "assistant", "content": "ok", "reasoning_content": "why"}}]}
                    if with_usage:
                        body["usage"] = {"prompt_tokens": 50}
                    out, code = json.dumps(body).encode(), 200
                self.send_response(code); self.send_header("Content-Length", str(len(out))); self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass
        return H

    def test_retry_reasoning_effort_and_no_usage_are_recorded(self):
        recs, s = self.bench(self.serve(self.handler(False)), "nu", "--ctx", "4096")
        types = [r["type"] for r in recs]
        self.assertIn("retry", types)
        self.assertEqual(recs[0]["settings"]["reasoning_effort"], "low")
        asst = [r["message"] for r in recs if r["type"] == "message" and r["message"]["role"] == "assistant"]
        self.assertEqual(asst[0]["reasoning_content"], "why")
        res = next(r for r in recs if r["type"] == "result")
        self.assertEqual(res["retries"], 1)
        att = next(r for r in recs if r["type"] == "attempt")
        self.assertTrue(att["no_usage"])
        self.assertTrue(att["invalid"])                       # --ctx set and no usage: cannot be called valid
        self.assertFalse(att["passed"])
        self.assertEqual((s["invalid"], s["no_usage"], s["retries"], s["valid"]), (1, 1, 1, 0))
        self.assertEqual(att["retries"], 1)

    def test_with_usage_the_attempt_is_valid_and_header_has_null_effort_when_unset(self):
        os.environ.pop("RATTLE_REASONING_EFFORT", None)
        recs, s = self.bench(self.serve(self.handler(True)), "wu", "--ctx", "4096")
        att = next(r for r in recs if r["type"] == "attempt")
        self.assertFalse(att["no_usage"])
        self.assertFalse(att["invalid"])
        self.assertEqual(s["no_usage"], 0)

    def test_final_files_record_is_written_verbatim(self):
        recs, _ = self.bench(self.serve(self.handler(True)), "ff")
        ff = next(r for r in recs if r["type"] == "final_files")
        skeleton = (TASKS / "c1/project/src/Proofs.antt").read_text(encoding="utf-8")
        self.assertEqual(ff, {"type": "final_files", "files": {"src/Proofs.antt": skeleton}, "truncated": False})


def fake_attempt(results: pathlib.Path, task: str, n: int, files: dict, passed: bool, *, diff=True, verbatim=True,
                 lib="/x/lib"):
    """Write an attempt JSONL the way run_bench does, for a workspace holding `files` over the pristine project."""
    task_dir = TASKS / task
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp, "w")
        work.mkdir()
        run_bench.prepare_workdir(task_dir, work, lib)
        for rel, text in files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text, encoding="utf-8", newline="\n")
        d, ff = run_bench.final_diff(task_dir, work, lib), run_bench.final_files(work)
    recs = [{"type": "header", "task": task, "attempt": n, "model": "m"}]
    if diff:
        recs.append({"type": "diff", "diff": d})
    if verbatim:
        recs.append({"type": "final_files", **ff})
    recs += [{"type": "attempt", "task": task, "attempt": n, "tier": json.loads((task_dir / "meta.json").read_text())["tier"],
              "status": "done", "invalid": False, "passed": passed, "turns": 3, "seconds": 5.0, "scorer_error": False},
             {"type": "verdict", "verdict": {"passed": passed, "reasons": []}}]
    results.mkdir(parents=True, exist_ok=True)
    (results / f"{task}.{n}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


def ref(task):
    return (TASKS / task / "reference/Proofs.antt").read_text(encoding="utf-8")


class Rebuild(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)

    def files(self, d):
        return {p.relative_to(d).as_posix(): p.read_text(encoding="utf-8") for p in sorted(d.rglob("*.antt"))}

    def test_diff_rebuild_matches_the_original_workspace(self):
        helper = "-- helper\npub lemma-x : Bool\nlemma-x = true\n"
        want = {"src/Proofs.antt": ref("c2") + "\n-- more\n", "src/Proofs/Helper.antt": helper}
        fake_attempt(self.tmp / "r", "c2", 1, want, True, verbatim=False)
        rec = rescore.read_attempt(self.tmp / "r" / "c2.1.jsonl")
        out = self.tmp / "out"
        out.mkdir()
        self.assertEqual(rescore.rebuild(TASKS / "c2", rec, "/x/lib", out), "diff")
        got = self.files(out)
        self.assertEqual(got["src/Proofs.antt"], want["src/Proofs.antt"])
        self.assertEqual(got["src/Proofs/Helper.antt"], helper)

    def test_every_task_reference_round_trips_through_the_diff(self):
        for t in sorted(p.name for p in TASKS.iterdir() if p.is_dir()):
            fake_attempt(self.tmp / "r", t, 1, {"src/Proofs.antt": ref(t)}, True, verbatim=False)
            rec = rescore.read_attempt(self.tmp / "r" / f"{t}.1.jsonl")
            out = self.tmp / ("o" + t)
            out.mkdir()
            rescore.rebuild(TASKS / t, rec, "/x/lib", out)
            self.assertEqual((out / "src/Proofs.antt").read_text(encoding="utf-8"), ref(t), t)

    def test_verbatim_files_are_preferred_and_diff_is_the_fallback(self):
        fake_attempt(self.tmp / "r", "c2", 1, {"src/Proofs.antt": ref("c2")}, True, diff=False)
        rec = rescore.read_attempt(self.tmp / "r" / "c2.1.jsonl")
        out = self.tmp / "o"
        out.mkdir()
        self.assertEqual(rescore.rebuild(TASKS / "c2", rec, "/x/lib", out), "final_files")
        self.assertEqual((out / "src/Proofs.antt").read_text(encoding="utf-8"), ref("c2"))
        rec["final_files"]["truncated"] = True
        with self.assertRaises(rescore.RebuildError):             # truncated record and no diff: cannot rebuild
            rescore.rebuild(TASKS / "c2", {**rec, "diff": None}, "/x/lib", self.tmp / "o2")

    def test_truncated_diff_cannot_rebuild(self):
        rec = {"final_files": None, "diff": {"diff": "--- a/x\n+++ b/x\n[diff truncated]\n"}}
        with self.assertRaises(rescore.RebuildError):
            rescore.rebuild(TASKS / "c2", rec, "/x/lib", self.tmp)

    def test_diff_that_does_not_fit_the_skeleton_is_refused(self):
        bad = "--- a/src/Proofs.antt\n+++ b/src/Proofs.antt\n@@ -1,1 +1,1 @@\n-not the first line\n+x\n"
        with self.assertRaises(rescore.RebuildError):
            rescore.rebuild(TASKS / "c2", {"final_files": None, "diff": {"diff": bad}}, "/x/lib", self.tmp / "q")

    def test_final_files_size_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = pathlib.Path(tmp)
            (w / "src").mkdir()
            (w / "src/Proofs.antt").write_text("a" * (run_bench.MAX_FINAL_FILES_BYTES + 1), encoding="utf-8")
            (w / "src/Other.antt").write_text("b", encoding="utf-8")
            r = run_bench.final_files(w)
        self.assertEqual(r, {"files": {}, "truncated": True})

    @unittest.skipUnless(ANTT, "antt checker binary not found")
    def test_rescore_main_flags_a_disagreement(self):
        res = self.tmp / "run"
        fake_attempt(res, "c2", 1, {"src/Proofs.antt": ref("c2")}, True)                 # agrees
        fake_attempt(res, "c2", 2, {"src/Proofs.antt": ref("c2")}, False)                # recorded fail, really passes
        fake_attempt(res, "c3", 1, {}, False)                                              # skeleton fails
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = rescore.main([str(res), "--antt", ANTT])
        self.assertEqual(rc, 1, out.getvalue())
        doc = json.loads((res / "rescore.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["disagreements"], ["c2.2.jsonl"])
        self.assertEqual((doc["attempts"], doc["rescored_passed"], doc["original_passed"]), (3, 2, 1))
        self.assertEqual(doc["results"][0]["rebuilt_from"], "final_files")


class Summarize(unittest.TestCase):
    def test_wilson_interval(self):
        lo, hi = summarize.wilson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 0.2775, places=3)
        lo, hi = summarize.wilson(5, 10)
        self.assertAlmostEqual(lo, 0.2366, places=3)
        self.assertAlmostEqual(hi, 0.7634, places=3)
        self.assertIsNone(summarize.wilson(0, 0))

    def test_tables_counts_and_inconclusive_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            for run, rows in {"a": [("c1", "control", "done", True, 3, 10.0), ("c1", "control", "max_turns", False, 5, 20.0),
                                    ("t01", "easy", "llm_failed", False, 2, 6.0), ("t01", "easy", "timeout", False, None, 30.0)],
                              "b": [("c1", "control", "max_turns", False, 4, 8.0)]}.items():
                d = tmp / run
                d.mkdir()
                for i, (t, tier, st, ok, turns, sec) in enumerate(rows, 1):
                    rec = {"type": "attempt", "task": t, "attempt": i, "tier": tier, "status": st, "invalid": False,
                           "passed": ok, "turns": turns, "seconds": sec, "scorer_error": False}
                    (d / f"{t}.{i}.jsonl").write_text(json.dumps(rec) + "\n{torn", encoding="utf-8")
                (d / "summary.json").write_text(json.dumps({"model": "mm", "ctx": 8}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(summarize.main([str(tmp / "a"), str(tmp / "b")]), 0)
            text = out.getvalue()
        self.assertIn("## Run a (mm, ctx 8)", text)
        self.assertIn("| 4 | 4 | 1 | 0 | 1 | 1 | 1 | 0 | 0 | 0 | 3.3 | 16.5 | 25% [", text)
        self.assertIn("| c1 | 1 / 2 | 2 |", text)
        self.assertIn("| t01 | 0 / 2 | 2 | 0 | 2.0 | 18.0 | 0% [0%, 66%] (inconclusive) |", text)
        self.assertIn("| control | 1 / 2 |", text)
        self.assertIn("## Run b", text)
        self.assertEqual(text.count("**Inconclusive:**"), 1)          # only run b (no passes); a and overall passed once
        self.assertIn("## Overall (a, b)", text)

    def test_real_results_dir_if_present(self):
        d = ROOT / "benchmark" / "results"
        runs = [p for p in sorted(d.glob("*")) if (p / "summary.json").is_file() and list(p.glob("*.jsonl"))] if d.is_dir() else []
        if not runs:
            self.skipTest("no recorded results")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(summarize.main([str(p) for p in runs]), 0)

    def test_missing_directory_is_an_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(summarize.main(["/no/such/dir"]), 2)


if __name__ == "__main__":
    unittest.main()
