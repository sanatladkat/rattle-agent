#!/usr/bin/env python3
"""Run the checker-gated agent over benchmark tasks and score every attempt with scripts/score.py.

    run_bench.py --model M --base-url URL --ctx 32768 [--tasks c1,t01,...|all] [--attempts N]
                 [--max-turns N] [--attempt-timeout S] [--total-budget-seconds S] [--sandbox docker|none]

Each attempt copies the task's project to a fresh work directory and runs `python -m rattle_agent ... --no-run`
there. The result is written to benchmark/results/<run-id>/ as one JSONL transcript per attempt (header with
model, settings and prompt hashes; every message; each turn's usage.prompt_tokens; the final diff; the scorer's
verdict) and a summary.json. The agent's own `finish` gate is only a convenience: the pass/fail of an attempt is
the verdict of score.py on the final work directory.

An attempt is INVALID when any turn's prompt reached 90% of --ctx: the server may have truncated the prompt, so
the attempt says nothing about the model. INVALID attempts are reported apart and never counted as passes or fails.
A run in which nothing passed is inconclusive on its own: check the INVALID, timeout and error counts first.
"""
import argparse, datetime, difflib, hashlib, json, os, pathlib, re, shlex, shutil, signal, subprocess, sys, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import score  # noqa: E402

TASKS_DIR = ROOT / "benchmark" / "tasks"
RESULTS_DIR = ROOT / "benchmark" / "results"
DEFAULT_PROMPT = ROOT / "skills-cache" / "prompt" / "all.md"
MAX_DIFF_BYTES = 200_000
MAX_FINAL_FILES_BYTES = 256_000       # verbatim copy of the model-writable files kept in the attempt record


def sha256_text(path) -> str:
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def list_tasks(spec: str) -> list[str]:
    avail = sorted(p.name for p in TASKS_DIR.iterdir() if (p / "meta.json").is_file())
    if spec == "all":
        return avail
    ids = [x.strip() for x in spec.split(",") if x.strip()]
    bad = [i for i in ids if i not in avail]
    if bad:
        raise SystemExit(f"unknown task id(s): {', '.join(bad)} (available: {', '.join(avail)})")
    return ids


def prepare_workdir(task_dir: pathlib.Path, dest: pathlib.Path, antt_lib: str):
    """Fresh copy of the task's project with the checker library path filled in."""
    src = task_dir / "project"
    for p in src.rglob("*"):
        if p.is_file():
            d = dest / p.relative_to(src)
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, d)
    pj = dest / "antt-project.json"
    pj.write_text(score.render_project_json(pj.read_text(encoding="utf-8"), antt_lib), encoding="utf-8", newline="\n")


def final_diff(task_dir: pathlib.Path, work: pathlib.Path, antt_lib: str) -> str:
    """Unified diff of every text file the attempt added or changed relative to the pristine project."""
    src = task_dir / "project"
    out = []
    names = set()
    for base in (src, work):
        for p in base.rglob("*"):
            if p.is_file() and not p.is_symlink():
                names.add(p.relative_to(base).as_posix())
    for rel in sorted(names):
        a, b = src / rel, work / rel
        try:
            ta = a.read_text(encoding="utf-8") if a.is_file() else ""
            tb = b.read_text(encoding="utf-8") if b.is_file() and not b.is_symlink() else ""
        except UnicodeDecodeError:
            continue
        if rel == "antt-project.json":
            ta = score.render_project_json(ta, antt_lib)
        if ta != tb:
            out += difflib.unified_diff(ta.splitlines(True), tb.splitlines(True), f"a/{rel}", f"b/{rel}")
    text = "".join(out)
    return text if len(text) <= MAX_DIFF_BYTES else text[:MAX_DIFF_BYTES] + "\n[diff truncated]\n"


def final_files(work: pathlib.Path) -> dict:
    """The files a model may write (src/Proofs.antt, src/Proofs/**) verbatim, so an attempt can be re-scored exactly.

    {"files": {rel: text}, "truncated": bool}; truncated when the size cap was hit or a file was not valid UTF-8.
    """
    out, total, truncated = {}, 0, False
    for p in sorted(work.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(work).as_posix()
        if rel != "src/Proofs.antt" and not (rel.startswith("src/Proofs/") and rel.endswith(".antt")):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            truncated = True
            continue
        if total + len(text) > MAX_FINAL_FILES_BYTES:
            truncated = True
            continue
        total += len(text)
        out[rel] = text
    return {"files": out, "truncated": truncated}


def kill_tree(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def clean_url(u: str) -> str:
    return re.sub(r"//[^/@]*@", "//", u)


def run_agent_process(a, task_dir, meta, work, transcript_path, timeout, antt):
    cmd = [sys.executable, "-m", "rattle_agent", "--workdir", str(work),
           "--check", f'"{antt}" check src',
           "--task-file", str(task_dir / "task.txt"), "--model", a.model, "--base-url", a.base_url,
           "--prompt", str(a.prompt), "--no-run", "--max-turns", str(a.max_turns),
           "--step-timeout", str(a.step_timeout), "--transcript", str(transcript_path),
           "--api-key-env", a.api_key_env]
    if a.ctx:
        cmd += ["--ctx", str(a.ctx)]
    for p in meta["protect"]:
        cmd += ["--protect", p]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    kw = {"start_new_session": True} if os.name == "posix" else {}
    with tempfile.TemporaryDirectory(prefix="bench-cwd-") as cwd:       # neutral cwd, never the workspace
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, **kw)
        timed_out = False
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            out, _ = proc.communicate()
        finally:
            kill_tree(proc)
    return timed_out, proc.returncode, out.decode("utf-8", "replace")[-4000:]


def read_transcript(path):
    recs = []
    if os.path.isfile(path):
        for line in pathlib.Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                recs.append(json.loads(line))
            except ValueError:
                pass            # a line cut off by a kill
    return recs


def run_attempt(a, task_id, n, run_dir, antt, antt_lib, prompt_sha, deadline):
    task_dir = TASKS_DIR / task_id
    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    remaining = None if deadline is None else deadline - time.monotonic()
    timeout = a.attempt_timeout if remaining is None else max(1.0, min(a.attempt_timeout, remaining))
    t0 = time.monotonic()
    rec = {"task": task_id, "attempt": n, "tier": meta["tier"]}
    with tempfile.TemporaryDirectory(prefix=f"bench-{task_id}-") as tmp:
        work = pathlib.Path(tmp, "work")
        work.mkdir()
        prepare_workdir(task_dir, work, antt_lib)
        agent_tr = pathlib.Path(tmp, "agent.jsonl")
        timed_out, rc, tail = run_agent_process(a, task_dir, meta, work, agent_tr, timeout, antt)
        recs = read_transcript(agent_tr)
        result = next((r for r in recs if r.get("type") == "result"), None)
        usage = [r.get("prompt_tokens") for r in recs if r.get("type") == "usage"]
        diff = final_diff(task_dir, work, antt_lib)
        finals = final_files(work)
        try:
            verdict = score.score(task_dir, work, antt, antt_lib, a.sandbox, a.score_timeout, a.docker_image,
                                  max([u for u in usage if isinstance(u, int)], default=None))
        except score.ScoreError as e:
            verdict = {"task": task_id, "passed": False, "reasons": [f"scorer error: {e}"], "sandbox": a.sandbox,
                       "checker_exit": None, "scorer_error": True}
    status = "timeout" if timed_out else (result["status"] if result else f"agent_exit_{rc}")
    turns_done = (result or {}).get("turns")
    no_usage = any(not isinstance(u, int) for u in usage) if usage else bool(turns_done)
    # without usage.prompt_tokens the INVALID check cannot run: with --ctx set that is not a valid measurement
    invalid = status == "invalid" or bool(a.ctx and no_usage)
    rec.update(status=status, invalid=invalid, no_usage=no_usage, retries=(result or {}).get("retries", 0), passed=bool(verdict["passed"]) and not invalid,
               turns=turns_done, prompt_tokens=usage, seconds=round(time.monotonic() - t0, 1),
               verdict=verdict, scorer_error=bool(verdict.get("scorer_error")))
    header = {"type": "header", "run_id": run_dir.name, "task": task_id, "attempt": n, "model": a.model,
              "base_url": clean_url(a.base_url), "ctx": a.ctx, "settings": {
                  "max_turns": a.max_turns, "attempt_timeout": a.attempt_timeout, "step_timeout": a.step_timeout,
                  "no_run": True, "temperature": 0.2, "sandbox": a.sandbox,
                  "reasoning_effort": os.environ.get("RATTLE_REASONING_EFFORT") or None},
              "prompt_file": str(a.prompt.name), "prompt_sha256": prompt_sha,
              "task_sha256": sha256_text(task_dir / "task.txt"), "agent_exit": rc, "agent_output_tail": tail}
    with open(run_dir / f"{task_id}.{n}.jsonl", "w", encoding="utf-8") as f:
        for r in [header, *recs, {"type": "diff", "diff": diff}, {"type": "final_files", **finals},
                  {"type": "attempt", **{k: v for k, v in rec.items() if k != "verdict"}},
                  {"type": "verdict", "verdict": verdict}]:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return rec


def summarize(attempts, skipped, args, run_id, stopped):
    by = {}
    for r in attempts:
        by.setdefault(r["task"], []).append(r)
    tasks = {}
    for t, rs in by.items():
        valid = [r for r in rs if not r["invalid"] and not r["scorer_error"]]
        tasks[t] = {"tier": rs[0]["tier"], "attempts": len(rs), "invalid": sum(r["invalid"] for r in rs),
                    "timeouts": sum(r["status"] == "timeout" for r in rs),
                    "no_usage": sum(r.get("no_usage", False) for r in rs),
                    "retries": sum(r.get("retries", 0) for r in rs),
                    "scorer_errors": sum(r["scorer_error"] for r in rs),
                    "valid": len(valid), "passed": sum(r["passed"] for r in valid)}
    valid_total = sum(v["valid"] for v in tasks.values())
    passed_total = sum(v["passed"] for v in tasks.values())
    s = {"run_id": run_id, "model": args.model, "ctx": args.ctx, "attempts_run": len(attempts),
         "attempts_skipped_for_budget": skipped, "stopped": stopped, "valid": valid_total, "passed": passed_total,
         "invalid": sum(v["invalid"] for v in tasks.values()),
         "timeouts": sum(v["timeouts"] for v in tasks.values()),
         "no_usage": sum(v["no_usage"] for v in tasks.values()),
         "retries": sum(v["retries"] for v in tasks.values()),
         "scorer_errors": sum(v["scorer_errors"] for v in tasks.values()), "tasks": tasks}
    if passed_total == 0:
        s["note"] = ("nothing passed: this is inconclusive on its own; check invalid, timeouts, scorer_errors and the "
                     "transcripts before concluding anything about the model")
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the agent loop over benchmark tasks; score.py is the authority.")
    ap.add_argument("--model", default=os.environ.get("RATTLE_AGENT_MODEL", "qwen2.5-coder:32b"))
    ap.add_argument("--base-url", default=os.environ.get("RATTLE_AGENT_BASE_URL", "http://localhost:11434/v1"))
    ap.add_argument("--api-key-env", default="RATTLE_AGENT_API_KEY")
    ap.add_argument("--ctx", type=int, help="server context window in tokens (needed to detect INVALID attempts)")
    ap.add_argument("--tasks", default="all", help="comma-separated task ids, or all")
    ap.add_argument("--attempts", type=int, default=1)
    ap.add_argument("--max-turns", type=int, default=30)
    ap.add_argument("--attempt-timeout", type=float, default=900.0, help="seconds per attempt (agent process)")
    ap.add_argument("--total-budget-seconds", type=float, help="stop cleanly after this many seconds in total")
    ap.add_argument("--step-timeout", type=float, default=300.0, help="seconds per checker call inside the agent")
    ap.add_argument("--score-timeout", type=float, default=600.0)
    ap.add_argument("--antt")
    ap.add_argument("--antt-lib")
    ap.add_argument("--sandbox", choices=("docker", "none"), default="none")
    ap.add_argument("--docker-image", default="python:3.12-slim")
    ap.add_argument("--prompt", type=pathlib.Path, default=DEFAULT_PROMPT)
    ap.add_argument("--run-id")
    ap.add_argument("--results-dir", type=pathlib.Path, default=RESULTS_DIR)
    a = ap.parse_args(argv)

    tasks = list_tasks(a.tasks)
    if a.attempts < 1:
        ap.error("--attempts must be at least 1")
    antt = score.find_antt(a.antt)
    if not antt:
        print("run_bench.py: antt binary not found (use --antt PATH or ANTT_BIN)", file=sys.stderr)
        return 2
    antt = str(pathlib.Path(antt).resolve())
    antt_lib = score.find_antt_lib(antt, a.antt_lib)
    if not antt_lib:
        print("run_bench.py: antt library not found (use --antt-lib DIR or ANTT_LIB)", file=sys.stderr)
        return 2
    antt_lib = str(pathlib.Path(antt_lib).resolve())
    if not a.prompt.is_file():
        print(f"run_bench.py: system prompt {a.prompt} not found (run scripts/sync_skills.py or pass --prompt)",
              file=sys.stderr)
        return 2
    if a.sandbox == "docker":
        try:
            score._docker_check()
        except score.ScoreError as e:
            print(f"run_bench.py: {e}", file=sys.stderr)
            return 2

    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", a.model)
    run_id = a.run_id or (datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + slug)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
        ap.error("--run-id may contain only letters, digits, '.', '_' and '-'")
    run_dir = a.results_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    prompt_sha = sha256_text(a.prompt)
    start = time.monotonic()
    deadline = None if a.total_budget_seconds is None else start + a.total_budget_seconds

    plan = [(t, n) for n in range(1, a.attempts + 1) for t in tasks]
    attempts, stopped = [], "completed"
    try:
        for i, (t, n) in enumerate(plan):
            if deadline is not None and time.monotonic() >= deadline:
                stopped = "total budget exhausted"
                break
            r = run_attempt(a, t, n, run_dir, antt, antt_lib, prompt_sha, deadline)
            attempts.append(r)
            print(f"[{i + 1}/{len(plan)}] {t} #{n}: {r['status']}{' INVALID' if r['invalid'] else ''} "
                  f"-> {'PASS' if r['passed'] else 'fail'} ({r['seconds']}s)", flush=True)
            (run_dir / "summary.json").write_text(
                json.dumps(summarize(attempts, len(plan) - len(attempts), a, run_id, "running"), indent=2) + "\n",
                encoding="utf-8")
    except KeyboardInterrupt:
        stopped = "interrupted"
    summary = summarize(attempts, len(plan) - len(attempts), a, run_id, stopped)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"{stopped}: {summary['passed']}/{summary['valid']} valid attempts passed; {summary['invalid']} invalid, "
          f"{summary['timeouts']} timed out, {summary['scorer_errors']} scorer errors, "
          f"{summary['attempts_skipped_for_budget']} not run. Results: {run_dir}")
    if "note" in summary:
        print("note: " + summary["note"])
    return 0 if stopped in ("completed", "total budget exhausted") else 130


if __name__ == "__main__":
    sys.exit(main())
