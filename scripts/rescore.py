#!/usr/bin/env python3
"""Re-score finished benchmark attempts with the authoritative scorer.

    rescore.py RESULTS_DIR --antt PATH --antt-lib DIR [--sandbox docker|none] [--docker-image IMG]
               [--tasks-dir DIR] [--out FILE] [--timeout S]

For every attempt transcript (<task>.<n>.jsonl) the final workspace is rebuilt: the task's project with the real
library path filled in, plus the model's files, taken from the attempt's `final_files` record when it has one,
otherwise by applying the recorded final diff to the pristine files. Then score.score() runs on it (in docker when
asked) and the verdict is compared with the recorded one. Writes rescore.json (default: inside RESULTS_DIR) with a
verdict per attempt and the list of disagreements. Exit status: 0 no disagreement, 1 at least one disagreement or an
attempt that could not be rebuilt, 2 bad arguments or scorer unusable. Standard library only.
"""
import argparse, json, pathlib, re, sys, tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import score  # noqa: E402
import run_bench  # noqa: E402

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class RebuildError(Exception):
    pass


def split_diff(diff: str) -> dict:
    """{relative path: list of hunk line lists} from a multi-file unified diff written by run_bench.final_diff."""
    files, cur, hunk = {}, None, None
    for line in diff.splitlines(True):
        if line.startswith("--- a/"):
            cur, hunk = None, None
            name = line[6:].rstrip("\n")
            files[name] = []
            cur = files[name]
        elif line.startswith("+++ b/") and cur is not None and hunk is None:
            continue
        elif cur is not None and _HUNK.match(line):
            hunk = [line]
            cur.append(hunk)
        elif hunk is not None and line[:1] in (" ", "+", "-"):
            hunk.append(line)
        elif hunk is not None and line.startswith("\\"):
            continue
        # anything else (the truncation marker) is ignored
    return files


def apply_hunks(original: str, hunks: list) -> str:
    src = original.splitlines(True)
    out, pos = [], 0
    for h in hunks:
        m = _HUNK.match(h[0])
        start = int(m.group(1))
        start = start if m.group(2) == "0" else start - 1        # "-0,0" means insert at the top
        if start < pos:
            raise RebuildError("overlapping hunks")
        out += src[pos:start]
        pos = start
        for line in h[1:]:
            tag, body = line[0], line[1:]
            if tag in (" ", "-"):
                if pos >= len(src) or src[pos] != body:
                    raise RebuildError("diff does not match the pristine file")
                if tag == " ":
                    out.append(src[pos])
                pos += 1
            else:
                out.append(body)
    out += src[pos:]
    return "".join(out)


def read_attempt(path: pathlib.Path) -> dict:
    rec = {"header": None, "attempt": None, "verdict": None, "diff": None, "final_files": None}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t = r.get("type")
        if t == "header":
            rec["header"] = r
        elif t in ("attempt", "diff", "final_files"):
            rec["attempt" if t == "attempt" else t] = r
        elif t == "verdict":
            rec["verdict"] = r.get("verdict")
    return rec


def rebuild(task_dir: pathlib.Path, rec: dict, antt_lib: str, dest: pathlib.Path) -> str:
    """Write the final workspace into dest; returns how it was rebuilt ('final_files' or 'diff')."""
    antt_lib = pathlib.PurePath(antt_lib).as_posix()           # the path goes into JSON: no backslashes
    run_bench.prepare_workdir(task_dir, dest, antt_lib)
    ff = rec["final_files"]
    if ff and not ff.get("truncated"):
        for p in list(dest.rglob("*.antt")):                       # the model's files replace the skeleton's
            rel = p.relative_to(dest).as_posix()
            if rel == "src/Proofs.antt" or rel.startswith("src/Proofs/"):
                p.unlink()
        for rel, text in ff["files"].items():
            q = (dest / rel).resolve()
            if dest.resolve() not in q.parents:
                raise RebuildError(f"final_files path escapes the workspace: {rel}")
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text(text, encoding="utf-8", newline="")
        return "final_files"
    if rec["diff"] is None:
        raise RebuildError("attempt has neither final_files nor a diff record")
    diff = rec["diff"]["diff"]
    if diff.endswith("[diff truncated]\n"):
        raise RebuildError("recorded diff was truncated")
    pristine = task_dir / "project"
    for rel, hunks in split_diff(diff).items():
        if not re.fullmatch(r"[\w./-]+", rel) or ".." in rel.split("/"):
            raise RebuildError(f"unsafe path in diff: {rel}")
        base = pristine / rel
        text = base.read_text(encoding="utf-8") if base.is_file() else ""
        if rel == "antt-project.json":
            text = score.render_project_json(text, antt_lib)
        new = apply_hunks(text, hunks)
        q = dest / rel
        q.parent.mkdir(parents=True, exist_ok=True)
        if new == "" and base.is_file():
            q.unlink(missing_ok=True)
        else:
            q.write_text(new, encoding="utf-8", newline="")
    return "diff"


def rescore_attempt(path, tasks_dir, antt, antt_lib, sandbox, image, timeout) -> dict:
    rec = read_attempt(path)
    out = {"file": path.name, "task": (rec["header"] or {}).get("task"), "attempt": (rec["header"] or {}).get("attempt")}
    old = rec["verdict"] or {}
    out["original"] = {"passed": old.get("passed"), "reasons": old.get("reasons"),
                       "invalid": (rec["attempt"] or {}).get("invalid"), "status": (rec["attempt"] or {}).get("status")}
    task_dir = tasks_dir / str(out["task"])
    if not out["task"] or not (task_dir / "meta.json").is_file():
        out.update(error=f"unknown task {out['task']!r}", disagrees=True)
        return out
    with tempfile.TemporaryDirectory(prefix="rescore-") as tmp:
        work = pathlib.Path(tmp, "work")
        work.mkdir()
        try:
            out["rebuilt_from"] = rebuild(task_dir, rec, antt_lib, work)
            v = score.score(task_dir, work, antt, antt_lib, sandbox, timeout, image)
        except (RebuildError, score.ScoreError, OSError, UnicodeError) as e:
            out.update(error=str(e), disagrees=True)
            return out
    out["rescored"] = {"passed": v["passed"], "reasons": v["reasons"], "checker_exit": v.get("checker_exit"),
                       "sandbox": v.get("sandbox")}
    out["disagrees"] = bool(v["passed"]) != bool(old.get("passed"))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("results_dir", type=pathlib.Path)
    ap.add_argument("--antt")
    ap.add_argument("--antt-lib")
    ap.add_argument("--sandbox", choices=("docker", "none"), default="none")
    ap.add_argument("--docker-image", default="python:3.12-slim")
    ap.add_argument("--tasks-dir", type=pathlib.Path, default=run_bench.TASKS_DIR)
    ap.add_argument("--timeout", type=float, default=600.0, help="seconds for each checker run")
    ap.add_argument("--out", type=pathlib.Path, help="default: RESULTS_DIR/rescore.json")
    a = ap.parse_args(argv)
    if not a.results_dir.is_dir():
        print(f"rescore.py: {a.results_dir} is not a directory", file=sys.stderr)
        return 2
    antt = score.find_antt(a.antt)
    if not antt:
        print("rescore.py: antt binary not found (use --antt PATH or ANTT_BIN)", file=sys.stderr)
        return 2
    antt = str(pathlib.Path(antt).resolve())
    antt_lib = score.find_antt_lib(antt, a.antt_lib)
    if not antt_lib:
        print("rescore.py: antt library not found (use --antt-lib DIR or ANTT_LIB)", file=sys.stderr)
        return 2
    antt_lib = str(pathlib.Path(antt_lib).resolve())
    if a.sandbox == "docker":
        try:
            score._docker_check()
        except score.ScoreError as e:
            print(f"rescore.py: {e}", file=sys.stderr)
            return 2
    files = sorted(a.results_dir.glob("*.jsonl"))
    if not files:
        print(f"rescore.py: no attempt transcripts in {a.results_dir}", file=sys.stderr)
        return 2
    results = []
    for f in files:
        r = rescore_attempt(f, a.tasks_dir, antt, antt_lib, a.sandbox, a.docker_image, a.timeout)
        results.append(r)
        now = r.get("rescored", {}).get("passed", r.get("error"))
        print(f"{f.name}: original {r['original']['passed']} -> rescored {now}"
              f"{'  DISAGREES' if r['disagrees'] else ''}", flush=True)
    bad = [r["file"] for r in results if r["disagrees"]]
    doc = {"results_dir": a.results_dir.name, "sandbox": a.sandbox, "attempts": len(results),
           "rescored_passed": sum(1 for r in results if r.get("rescored", {}).get("passed")),
           "original_passed": sum(1 for r in results if r["original"]["passed"]),
           "disagreements": bad, "results": results}
    out = a.out or (a.results_dir / "rescore.json")
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(results)} attempts, {len(bad)} disagreements. Wrote {out}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
