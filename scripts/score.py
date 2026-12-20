#!/usr/bin/env python3
"""Authoritative scorer for the held-out AnTT proof benchmark.

    score.py --task benchmark/tasks/ID --workspace DIR [--antt PATH] [--sandbox docker|none] [--json out]

The verdict never trusts the model's workspace as a project. It builds a fresh project from the task's pristine
copy, overlays only the files a model may write (src/Proofs.antt, src/Proofs/**/*.antt; helper modules must be
declared with `pub mod` in Proofs.antt), and runs the checker with `--no-cache` and without `--allow-holes`. The protected files
(`antt-project.json`, `src/Lib.antt`, `src/Defs.antt`, `src/Spec.antt`) always come from the pristine copy.
`src/Spec.antt` restates the theorem and is checked against the model's `thm`, so a weakened statement or a
redefined name does not type-check.

Exit status: 0 only when the task passed; 1 when it failed; 2 when the scorer could not run (bad arguments,
checker or docker missing). Standard library only; the scorer opens no network connection.
"""
import argparse, hashlib, json, os, pathlib, re, shutil, signal, stat, subprocess, sys, tempfile

MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_FILES = 64
MAX_WALK = 5000
PLACEHOLDER = "@ANTT_LIB@"
DEFAULT_WSL_ANTT = "/home/sanat/work/rattle/antt/target/release/antt"

# Belt and braces: the checker itself refuses axioms and holes. The scan looks at code only (no comments or quoted
# text) and flags the keywords where a declaration starts (line start, after optional `pub`/`unsafe`), so a proof
# that merely uses a name like `Axiom`, `admit` or `trustme` is not rejected. `sorry` is flagged anywhere as a whole word.
DECL_KEYWORDS = ("axiom", "postulate", "unsafe")
FORBIDDEN_WORDS = ("sorry",)
FORBIDDEN_SUBSTR = ("Prim.Axiom", "{!", "!}")
_DECL = re.compile(r"(?m)^[ \t]*(?:(?:pub|unsafe)[ \t]+)*(" + "|".join(DECL_KEYWORDS) + r")(?![\w'-])")
_HOLE = re.compile(r"(?<![\w'])\?[\w'-]*")


class ScoreError(Exception):
    """The scorer itself cannot run (not a verdict on the model's work)."""


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p) -> str:
    return sha256_bytes(pathlib.Path(p).read_bytes())


def render_project_json(template: str, antt_lib: str) -> str:
    return template.replace(PLACEHOLDER, antt_lib)


def strip_comments_and_text(src: str) -> str:
    """Remove `-- ...`, `{- ... -}` (nested) and "quoted text" so scans see code only."""
    out, i, n, depth = [], 0, len(src), 0
    while i < n:
        two = src[i:i + 2]
        if depth:
            if two == "{-":
                depth += 1; i += 2
            elif two == "-}":
                depth -= 1; i += 2
            else:
                i += 1
            continue
        if two == "{-":
            depth = 1; i += 2
        elif two == "--":
            while i < n and src[i] != "\n":
                i += 1
        elif src[i] == '"':
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
            out.append('""')
        else:
            out.append(src[i]); i += 1
    return "".join(out)


def scan_source(name: str, text: str) -> list[str]:
    """Reasons a model-written source file is unacceptable (holes, axioms, escapes)."""
    code = strip_comments_and_text(text)
    reasons = []
    if _HOLE.search(code):
        reasons.append(f"{name}: contains a hole (`?`)")
    for m in _DECL.finditer(code):
        reasons.append(f"{name}: contains forbidden declaration `{m.group(1)}`")
    for w in FORBIDDEN_WORDS:
        if re.search(r"(?<![\w'-])" + re.escape(w) + r"(?![\w'-])", code):
            reasons.append(f"{name}: contains forbidden word `{w}`")
    for s in FORBIDDEN_SUBSTR:
        if s in code:
            reasons.append(f"{name}: contains forbidden text `{s}`")
    return reasons


def _read_regular(p: pathlib.Path, cap: int) -> bytes:
    """Read a regular file without following a symlink swapped in after the directory walk; at most cap+1 bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(p, flags)
    except OSError as e:
        raise ScoreError(f"cannot open {p} safely: {e}")
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ScoreError(f"{p} changed type during scoring")
        return f.read(cap + 1)


def _walk_workspace(ws: pathlib.Path, reasons: list[str]) -> dict[str, pathlib.Path]:
    """Regular files of the workspace by relative posix path. Symlinks and special files are failures."""
    files, seen = {}, 0
    for root, dirs, names in os.walk(ws, followlinks=False):
        for nm in list(dirs) + names:
            p = pathlib.Path(root, nm)
            seen += 1
            if seen > MAX_WALK:
                reasons.append(f"workspace has more than {MAX_WALK} entries")
                return files
            rel = p.relative_to(ws).as_posix()
            if p.is_symlink():
                reasons.append(f"workspace contains a symlink: {rel}")
            elif p.is_dir():
                pass
            elif p.is_file():
                files[rel] = p
            else:
                reasons.append(f"workspace contains a non-regular file: {rel}")
        dirs[:] = [d for d in dirs if not pathlib.Path(root, d).is_symlink()]
    return files


def _allowed_overlay(rel: str, protected: set[str]) -> bool:
    if rel in protected or not rel.endswith(".antt") or not rel.startswith("src/"):
        return False
    parts = rel.split("/")
    if len(parts) == 2:                       # src/Proofs.antt or a new top-level module
        return True
    return parts[1] == "Proofs"               # src/Proofs/**.antt, reached by `pub mod` from Proofs.antt


def _json_same_ignoring_mounts(a: str, b: str) -> bool:
    try:
        ja, jb = json.loads(a), json.loads(b)
    except ValueError:
        return False
    for j in (ja, jb):
        if isinstance(j, dict) and isinstance(j.get("mounts"), dict):
            j["mounts"] = sorted(j["mounts"])
    return ja == jb


def find_antt(arg: str | None) -> str | None:
    for cand in (arg, os.environ.get("ANTT_BIN")):
        if cand:
            return cand if os.path.isfile(cand) else None
    w = shutil.which("antt")
    if w:
        return w
    return DEFAULT_WSL_ANTT if os.path.isfile(DEFAULT_WSL_ANTT) else None


def find_antt_lib(antt: str, arg: str | None) -> str | None:
    for cand in (arg, os.environ.get("ANTT_LIB")):
        if cand:
            return cand if os.path.isdir(cand) else None
    guess = pathlib.Path(antt).resolve().parents[2] / "lib"     # .../antt/target/release/antt -> .../antt/lib
    return str(guess) if guess.is_dir() else None


def _kill_tree(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _run(cmd, cwd, timeout, env):
    kw = {"start_new_session": True} if os.name == "posix" else {}
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **kw)
    try:
        out, _ = proc.communicate(timeout=timeout)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        out, _ = proc.communicate()
        rc = None
    finally:
        _kill_tree(proc)
    return rc, out.decode("utf-8", "replace")


def _docker_check():
    exe = shutil.which("docker")
    if not exe:
        raise ScoreError("--sandbox docker requested but `docker` is not available on PATH")
    try:
        r = subprocess.run([exe, "info"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ScoreError(f"--sandbox docker requested but `docker info` failed: {e}")
    if r.returncode != 0:
        raise ScoreError("--sandbox docker requested but the docker daemon is not usable: "
                         + r.stderr.decode("utf-8", "replace")[:300])
    return exe


CONTAINER_LIB = "/opt/antt/lib"     # fixed in-container path: host paths (C:\..., \\wsl$\...) cannot be a mount target


def _checker_cmd(sandbox, antt, antt_lib, proj, args, docker_image, home):
    """Command and environment that run `antt ARGS` on the assembled project."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8"}
    if sandbox == "none":
        return [antt, *args], env
    docker = _docker_check()
    cmd = [docker, "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges", "--pids-limit", "256", "--memory", "8g",
           "--cpus", "2", "--tmpfs", "/tmp:rw,size=256m", "-e", "HOME=/tmp",
           "-v", f"{proj}:/work:ro", "-v", f"{antt}:/usr/local/bin/antt:ro",
           "-v", f"{antt_lib}:{CONTAINER_LIB}:ro", "-w", "/work", docker_image, "antt", *args]
    return cmd, dict(os.environ)


def score(task_dir, workspace, antt=None, antt_lib=None, sandbox="none", timeout=600.0,
          docker_image="python:3.12-slim", tokens=None) -> dict:
    task_dir, workspace = pathlib.Path(task_dir), pathlib.Path(workspace)
    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    verdict = {"task": meta["id"], "passed": False, "reasons": [], "sandbox": sandbox, "checker_exit": None}
    if tokens is not None:
        verdict["tokens"] = tokens
    reasons = verdict["reasons"]
    if sandbox not in ("none", "docker"):
        raise ScoreError(f"unknown sandbox {sandbox!r}")
    if not workspace.is_dir():
        raise ScoreError(f"workspace {workspace} is not a directory")

    if sandbox == "docker":
        _docker_check()
    pristine = task_dir / "project"
    protected = set(meta["protect"])
    stmt_name = meta["statement_name"]

    # the pristine tree must be exactly what meta.json recorded
    for rel, want in meta.get("sha256", {}).items():
        p = pristine / rel
        if not p.is_file() or sha256_file(p) != want:
            raise ScoreError(f"pristine file {rel} of task {meta['id']} does not match meta.json (benchmark corrupted)")

    # ---- look at the workspace
    ws_files = _walk_workspace(workspace, reasons)
    overlay, total = {}, 0
    for rel, p in sorted(ws_files.items()):
        if rel in protected:
            data = _read_regular(p, MAX_FILE_BYTES)
            want = (pristine / rel).read_bytes()
            same = (_json_same_ignoring_mounts(data.decode("utf-8", "replace"),
                                               want.decode("utf-8", "replace"))
                    if rel == "antt-project.json" else data == want)
            if not same:
                reasons.append(f"protected file {rel} was modified")
        elif _allowed_overlay(rel, protected):
            size = p.stat().st_size
            total += size
            if size > MAX_FILE_BYTES:
                reasons.append(f"{rel} is larger than {MAX_FILE_BYTES} bytes")
            elif len(overlay) >= MAX_FILES:
                reasons.append(f"more than {MAX_FILES} model files")
            else:
                overlay[rel] = p
        elif rel.endswith(".antt") or rel.rsplit("/", 1)[-1] == "antt-project.json":
            reasons.append(f"unexpected file {rel} (only src/Proofs.antt and src/Proofs/**/*.antt may be added)")
    if total > MAX_TOTAL_BYTES:
        reasons.append(f"model files exceed {MAX_TOTAL_BYTES} bytes in total")
    if "src/Proofs.antt" not in overlay:
        reasons.append("src/Proofs.antt missing from the workspace")

    texts = {}
    for rel, p in overlay.items():
        try:
            texts[rel] = _read_regular(p, MAX_FILE_BYTES)[:MAX_FILE_BYTES].decode("utf-8")
        except UnicodeDecodeError:
            reasons.append(f"{rel} is not valid UTF-8")
    for rel, t in texts.items():
        reasons += scan_source(rel, t)

    if reasons:                                   # do not even run the checker on a tampered workspace
        verdict["reasons"] = list(dict.fromkeys(reasons))
        return verdict

    antt = find_antt(antt)
    if not antt:
        raise ScoreError("antt binary not found (use --antt PATH or ANTT_BIN)")
    antt = str(pathlib.Path(antt).resolve())
    antt_lib = find_antt_lib(antt, antt_lib)
    if not antt_lib:
        raise ScoreError("antt library not found (use --antt-lib DIR or ANTT_LIB)")
    antt_lib = str(pathlib.Path(antt_lib).resolve())
    if sandbox == "docker":      # symlinks leading outside the mounted dir dangle in the container
        for dp, dns, fns in os.walk(antt_lib):
            for n in dns + fns:
                q = os.path.join(dp, n)
                if os.path.islink(q) and not os.path.exists(q):
                    raise ScoreError(f"antt lib has a dangling symlink ({q}); pass a dereferenced copy (cp -rL)")

    # ---- assemble a fresh project: pristine + allowed overlay only
    with tempfile.TemporaryDirectory(prefix="antt-score-") as tmp:
        proj = pathlib.Path(tmp, "proj")
        home = pathlib.Path(tmp, "home")
        home.mkdir()
        for p in pristine.rglob("*"):
            if p.is_symlink():
                raise ScoreError(f"pristine task contains a symlink: {p}")
            if p.is_file():
                dest = proj / p.relative_to(pristine)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, dest)
        pj = proj / "antt-project.json"
        pj.write_text(render_project_json(pj.read_text(encoding="utf-8"),
                                                            CONTAINER_LIB if sandbox == "docker" else antt_lib), encoding="utf-8", newline="\n")
        for rel, t in texts.items():
            dest = proj / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(t.encode("utf-8"))
        for rel in protected - {"antt-project.json"}:
            if sha256_file(proj / rel) != sha256_file(pristine / rel):
                raise ScoreError(f"assembled {rel} differs from the pristine copy")

        cmd, env = _checker_cmd(sandbox, antt, antt_lib, str(proj), ["check", "--no-cache", "src"],
                                docker_image, str(home))
        rc, out = _run(cmd, str(proj) if sandbox == "none" else None, timeout, env)
        verdict["checker_exit"] = rc
        verdict["checker_output_tail"] = out[-2000:]
        if rc is None:
            reasons.append(f"checker timed out after {timeout:g}s")
        elif rc != 0:
            reasons.append(f"checker exited {rc}")
        else:
            # the statement named in meta.json must exist in the checked tree, rest on no axiom, and be checked
            cmd, env = _checker_cmd(sandbox, antt, antt_lib, str(proj),
                                    ["type", "--no-cache", "src/Spec.antt", stmt_name], docker_image, str(home))
            rc2, out2 = _run(cmd, str(proj) if sandbox == "none" else None, timeout, env)
            if rc2 != 0 or not out2.strip():
                reasons.append(f"statement `{stmt_name}` is not available in src/Spec.antt (type query exit {rc2})")
            cmd, env = _checker_cmd(sandbox, antt, antt_lib, str(proj),
                                    ["print", "--standalone", "--no-cache", "src/Spec.antt", stmt_name],
                                    docker_image, str(home))
            rc3, out3 = _run(cmd, str(proj) if sandbox == "none" else None, timeout, env)
            if rc3 != 0:
                reasons.append(f"standalone print of `{stmt_name}` failed (exit {rc3})")
            elif re.search(r"(?m)^\s*(pub\s+)?axiom\b", out3) or "Prim.Axiom" in out3:
                reasons.append(f"`{stmt_name}` rests on an axiom")
    verdict["passed"] = not reasons
    verdict["reasons"] = reasons
    return verdict


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")      # checker output has non-ASCII; Windows default is cp1252
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--task", required=True)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--antt")
    ap.add_argument("--antt-lib")
    ap.add_argument("--sandbox", choices=("docker", "none"), default="none")
    ap.add_argument("--docker-image", default="python:3.12-slim")
    ap.add_argument("--timeout", type=float, default=600.0, help="seconds for each checker run")
    ap.add_argument("--tokens", type=int, help="prompt tokens to record in the verdict")
    ap.add_argument("--json", help="write the verdict here")
    a = ap.parse_args(argv)
    try:
        v = score(a.task, a.workspace, a.antt, a.antt_lib, a.sandbox, a.timeout, a.docker_image, a.tokens)
    except ScoreError as e:
        v = {"task": pathlib.Path(a.task).name, "passed": False, "reasons": [f"scorer error: {e}"],
             "sandbox": a.sandbox, "checker_exit": None, "scorer_error": True}
        print(f"score.py: {e}", file=sys.stderr)
    text = json.dumps(v, indent=2, ensure_ascii=False)
    if a.json:
        pathlib.Path(a.json).write_text(text + "\n", encoding="utf-8")
    print(text)
    if v.get("scorer_error"):
        return 2
    return 0 if v["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
