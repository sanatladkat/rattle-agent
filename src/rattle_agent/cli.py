import argparse, json, os, pathlib, sys
from .agent import run_agent, Status
from .tools import Workspace

# Resolved against the repo root (the parent of src/), never the current directory: a workspace must not
# be able to supply the system prompt by happening to contain skills-cache/prompt/all.md.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_PROMPT = REPO_ROOT / "skills-cache" / "prompt" / "all.md"


def session_note(check_cmd: str, protect: list[str], no_run: bool = False) -> str:
    """Runtime facts the model cannot guess: what `check` runs, and what is off limits."""
    lines = ["", "---", "## This session",
             f"- The `check` tool runs this command in the workspace: `{check_cmd}`.",
             "- Use `check` to run the checker and read its output. "
             + ("There is no `run` tool in this session." if no_run else
                "`run` is only for grep, ls, cat and similar; the checker may not be installed where `run` executes."),
             "- Call `finish` only after `check` exits 0."]
    if protect:
        lines.append("- Files you must not edit (they hold the specification): " + ", ".join(f"`{p}`" for p in protect))
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="rattle-agent", description="Checker-gated agent loop for Rattle/AnTT.")
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--check", required=True, help="checker command, run in workdir; exit 0 = accepted")
    ap.add_argument("--protect", action="append", default=[], help="spec file the model may not change (repeatable)")
    t = ap.add_mutually_exclusive_group(required=True)
    t.add_argument("--task")
    t.add_argument("--task-file")
    ap.add_argument("--model", default=os.environ.get("RATTLE_AGENT_MODEL", "qwen2.5-coder:32b"))
    ap.add_argument("--base-url", default=os.environ.get("RATTLE_AGENT_BASE_URL", "http://localhost:11434/v1"))
    ap.add_argument("--api-key-env", default="RATTLE_AGENT_API_KEY", help="env var holding the key (local servers: unset is fine)")
    ap.add_argument("--prompt", default=str(DEFAULT_PROMPT), help="system prompt file (run scripts/sync_skills.py first)")
    ap.add_argument("--no-run", action="store_true", help="remove the `run` tool (recommended for benchmarks)")
    ap.add_argument("--max-turns", type=int, default=40)
    ap.add_argument("--ctx", type=int, help="the server's context window in tokens; the attempt is marked invalid "
                    "when a prompt reaches 90%% of it")
    ap.add_argument("--transcript", help="write every message and each turn's usage here as JSON lines")
    ap.add_argument("--step-timeout", type=float, default=600)
    a = ap.parse_args(argv)
    workdir = pathlib.Path(a.workdir).resolve()
    prompt_path = pathlib.Path(a.prompt).resolve()
    if prompt_path == workdir or workdir in prompt_path.parents:
        ap.error(f"--prompt {a.prompt} is inside --workdir; the model could edit its own instructions")
    task = a.task or pathlib.Path(a.task_file).read_text(encoding="utf-8")
    try:
        prompt = prompt_path.read_text(encoding="utf-8") + session_note(a.check, a.protect, a.no_run)
    except OSError as e:
        ap.error(f"cannot read --prompt: {e}")
    try:
        ws = Workspace(workdir, a.check, a.protect, a.step_timeout, allow_run=not a.no_run,
                       env_drop=(a.api_key_env, "RATTLE_AGENT_API_KEY"))
    except ValueError as e:
        ap.error(str(e))
    tf = open(a.transcript, "w", encoding="utf-8") if a.transcript else None

    def emit(rec):
        if tf:
            tf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            tf.flush()
    seen_retries = [0]

    def on_retry(turn, retry, error):
        seen_retries[0] = retry
        emit({"type": "retry", "turn": turn, "retry": retry, "error": error[:500]})
    try:
        res = run_agent(ws, prompt, task, base_url=a.base_url, api_key=os.environ.get(a.api_key_env, "none"),
                        model=a.model, max_turns=a.max_turns, log=lambda s: print(s, file=sys.stderr), ctx=a.ctx,
                        on_message=lambda m: emit({"type": "message", "message": m}),
                        on_usage=lambda turn, u: emit({"type": "usage", "turn": turn, "usage": u,
                                                       "prompt_tokens": u.get("prompt_tokens"),
                                                       "retries": seen_retries[0]}),
                        on_retry=on_retry)
        emit({"type": "result", "status": res.status.value, "turns": res.turns, "last_check_rc": res.last_check_rc,
              "detail": res.detail, "prompt_tokens": res.prompt_tokens, "retries": res.retries})
    finally:
        if tf:
            tf.close()
    print(f"{res.status.value} after {res.turns} turns; last checker exit: {res.last_check_rc}. {res.detail}"
          + (f" ({res.retries} request retries)" if res.retries else ""))
    return 0 if res.status is Status.DONE else 1


if __name__ == "__main__":
    sys.exit(main())
