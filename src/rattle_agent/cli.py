import argparse, os, pathlib, sys
from .agent import run_agent, Status
from .tools import Workspace

DEFAULT_PROMPT = pathlib.Path("skills-cache/prompt/all.md")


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
    ap.add_argument("--max-turns", type=int, default=40)
    ap.add_argument("--step-timeout", type=float, default=600)
    a = ap.parse_args(argv)
    task = a.task or pathlib.Path(a.task_file).read_text(encoding="utf-8")
    prompt = pathlib.Path(a.prompt).read_text(encoding="utf-8")
    ws = Workspace(a.workdir, a.check, a.protect, a.step_timeout)
    res = run_agent(ws, prompt, task, base_url=a.base_url, api_key=os.environ.get(a.api_key_env, "none"),
                    model=a.model, max_turns=a.max_turns, log=lambda s: print(s, file=sys.stderr))
    print(f"{res.status.value} after {res.turns} turns; last checker exit: {res.last_check_rc}. {res.detail}")
    return 0 if res.status is Status.DONE else 1


if __name__ == "__main__":
    sys.exit(main())
