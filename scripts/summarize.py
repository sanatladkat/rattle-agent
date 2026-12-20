#!/usr/bin/env python3
"""Summarize benchmark runs as markdown.

    summarize.py RESULTS_DIR [RESULTS_DIR ...]

Each RESULTS_DIR is one run (benchmark/results/<run-id>/ with summary.json and one JSONL transcript per attempt).
Prints one table per run and one over all runs: attempts, passed, invalid, llm_failed, timeouts, max_turns, pass counts
by task and by tier, mean turns and seconds, and the Wilson 95% interval of the pass rate over valid attempts. A
group with no pass is marked inconclusive: check invalid, timeouts and errors before reading it as "the model fails".
Standard library only.
"""
import argparse, json, math, pathlib, sys


def wilson(passed: int, n: int, z: float = 1.959964):
    if n <= 0:
        return None
    p = passed / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def load_run(d: pathlib.Path) -> dict:
    """Attempt records of one run dir (taken from the JSONL files; a torn last line is ignored)."""
    attempts = []
    for f in sorted(d.glob("*.jsonl")):
        rec = None
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("type") == "attempt":
                rec = r
        if rec:
            attempts.append(rec)
    summary = {}
    sp = d / "summary.json"
    if sp.is_file():
        try:
            summary = json.loads(sp.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {"id": d.name, "attempts": attempts, "summary": summary}


def stats(rs: list) -> dict:
    valid = [r for r in rs if not r.get("invalid") and not r.get("scorer_error")]
    passed = sum(1 for r in valid if r.get("passed"))
    st = lambda s: sum(1 for r in rs if r.get("status") == s)
    turns = [r["turns"] for r in rs if isinstance(r.get("turns"), int)]
    secs = [r["seconds"] for r in rs if isinstance(r.get("seconds"), (int, float))]
    return {"attempts": len(rs), "valid": len(valid), "passed": passed,
            "invalid": sum(1 for r in rs if r.get("invalid")),
            "llm_failed": st("llm_failed"), "timeouts": st("timeout"), "max_turns": st("max_turns"),
            "scorer_errors": sum(1 for r in rs if r.get("scorer_error")),
            "no_usage": sum(1 for r in rs if r.get("no_usage")),
            "retries": sum(r.get("retries") or 0 for r in rs),
            "mean_turns": sum(turns) / len(turns) if turns else None,
            "mean_seconds": sum(secs) / len(secs) if secs else None,
            "ci": wilson(passed, len(valid))}


def fmt_rate(s: dict) -> str:
    if not s["valid"]:
        return "n/a (no valid attempts)"
    ci = s["ci"]
    return f"{s['passed'] / s['valid']:.0%} [{ci[0]:.0%}, {ci[1]:.0%}]"


def num(x, nd=1):
    return "-" if x is None else f"{x:.{nd}f}"


def render(title: str, rs: list) -> str:
    s = stats(rs)
    out = [f"## {title}", "",
           "| attempts | valid | passed | invalid | llm_failed | timeouts | max_turns | scorer_errors | no_usage | retries | mean turns | mean s | pass rate (Wilson 95%) |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
           f"| {s['attempts']} | {s['valid']} | {s['passed']} | {s['invalid']} | {s['llm_failed']} | {s['timeouts']} | "
           f"{s['max_turns']} | {s['scorer_errors']} | {s['no_usage']} | {s['retries']} | {num(s['mean_turns'])} | "
           f"{num(s['mean_seconds'])} | {fmt_rate(s)} |", ""]
    if s["passed"] == 0:
        out += ["**Inconclusive:** nothing passed. Check invalid, llm_failed, timeouts and scorer_errors above and read "
                "a few transcripts before concluding anything about the model.", ""]
    for label, key in (("task", lambda r: r["task"]), ("tier", lambda r: r.get("tier", "?"))):
        groups = {}
        for r in rs:
            groups.setdefault(key(r), []).append(r)
        out += [f"| {label} | passed / valid | attempts | invalid | mean turns | mean s | pass rate (Wilson 95%) |",
                "|---|---|---|---|---|---|---|"]
        for g in sorted(groups):
            gs = stats(groups[g])
            note = " (inconclusive)" if gs["passed"] == 0 else ""
            out.append(f"| {g} | {gs['passed']} / {gs['valid']} | {gs['attempts']} | {gs['invalid']} | "
                       f"{num(gs['mean_turns'])} | {num(gs['mean_seconds'])} | {fmt_rate(gs)}{note} |")
        out.append("")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("dirs", nargs="+", type=pathlib.Path)
    a = ap.parse_args(argv)
    runs = []
    for d in a.dirs:
        if not d.is_dir():
            print(f"summarize.py: {d} is not a directory", file=sys.stderr)
            return 2
        run = load_run(d)
        if not run["attempts"]:
            print(f"summarize.py: no attempt records in {d}", file=sys.stderr)
            return 2
        runs.append(run)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for run in runs:
        extra = run["summary"]
        head = f"Run {run['id']}" + (f" ({extra['model']}, ctx {extra.get('ctx')})" if extra.get("model") else "")
        print(render(head, run["attempts"]))
    if len(runs) > 1:
        print(render("Overall (" + ", ".join(r["id"] for r in runs) + ")", [x for r in runs for x in r["attempts"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
