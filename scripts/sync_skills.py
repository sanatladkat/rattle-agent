#!/usr/bin/env python3
"""Fetch the upstream Rattle/AnTT skills at a pinned commit and make them usable by any model.

Outputs (under --out, default ./skills-cache):
  skills/antt/SKILL.md, skills/rattle/SKILL.md, skills/rattle/references/*.md   (verbatim upstream)
  prompt/antt.md, prompt/rattle.md   (same text, YAML frontmatter removed: paste into any system prompt)
  prompt/all.md                      (AGENTS.md + both prompts, ~11k tokens: needs a context of 16k or more)
  prompt/antt-only.md                (AGENTS.md + the AnTT guide, ~5k tokens: for proof tasks on small contexts)
"""
import argparse, hashlib, json, pathlib, re, sys, urllib.request

REPO = "anthropics/rattle"
PINNED_REF = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
SKILLS = ("antt", "rattle")
ROOT = pathlib.Path(__file__).resolve().parent.parent
MAX_RESPONSE = 2 * 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.md$")
REF_RE = re.compile(r"^[0-9a-f]{40}$")

# sha256 of the raw bytes of every upstream file at the pinned ref (computed from the downloads).
PINNED_HASHES = {
    "skills/antt/SKILL.md": "3cad4a4e3028c15c968f03001f8e7f56872567e6e8745e8a8f4b1080ffe021ee",
    "skills/rattle/SKILL.md": "fefc5a2eba82af943478d87fe37ad150f712209693ad46fdc0aff5a1f1d74332",
    "skills/rattle/references/errors.md": "b462ffd517693afb4ec3a819f95bb048961773bc5dbe5beca147cd88057a8a62",
    "skills/rattle/references/large.md": "601d3364261c6b4433c0880702a52632aeb485d5d03052c2782c48943948751d",
    "skills/rattle/references/lemmas.md": "5612c368022c039215e4acd06ec081b06b3497bf28533fb85f31e985884266cc",
}


class SyncError(Exception):
    pass


def valid_name(name) -> bool:
    return isinstance(name, str) and NAME_RE.fullmatch(name) is not None


def valid_ref(ref) -> bool:
    return isinstance(ref, str) and REF_RE.fullmatch(ref) is not None


def ref_arg(ref: str) -> str:
    if not valid_ref(ref):
        raise argparse.ArgumentTypeError("--ref must be a full 40-character lowercase hex commit id")
    return ref


def read_capped(resp, limit: int = MAX_RESPONSE) -> bytes:
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise SyncError(f"response larger than {limit} bytes")
    return data


def fetch(path: str, ref: str) -> bytes:
    url = f"https://raw.githubusercontent.com/{REPO}/{ref}/{path}"
    with urllib.request.urlopen(url, timeout=30) as r:
        return read_capped(r)


def list_dir(path: str, ref: str) -> list[dict]:
    """Entries ({name, type}) of a repo directory. Raises SyncError on any failure."""
    url = f"https://api.github.com/repos/{REPO}/contents/{path}?ref={ref}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            entries = json.loads(read_capped(r))
    except SyncError:
        raise
    except Exception as e:
        raise SyncError(f"directory listing failed for {path}: {e}") from e
    if not isinstance(entries, list):
        raise SyncError(f"unexpected directory listing for {path}")
    out = []
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or e.get("type") not in ("file", "dir"):
            raise SyncError(f"unexpected directory entry in {path}")
        out.append({"name": e["name"], "type": e["type"]})
    return out


def listed_files(path: str, ref: str) -> list[str]:
    names = [e["name"] for e in list_dir(path, ref) if e["type"] == "file"]
    for n in names:
        if not valid_name(n):
            raise SyncError(f"refusing unexpected file name in listing of {path}: {n!r}")
    return names


def verified(path: str, data: bytes, ref: str) -> bytes:
    if ref == PINNED_REF:
        want = PINNED_HASHES.get(path)
        if want is None:
            raise SyncError(f"{path} is not in the pinned hash table")
        if hashlib.sha256(data).hexdigest() != want:
            raise SyncError(f"sha256 mismatch for {path}")
    return data


def strip_frontmatter(text: str) -> str:
    return re.sub(r"\A---\n.*?\n---\n+", "", text, count=1, flags=re.S)


def build_all(agents_md: str, prompts: dict[str, str], names=SKILLS) -> str:
    parts = [agents_md.strip()]
    for name in names:
        parts.append(f"<!-- upstream skill: {name} -->\n" + prompts[name].strip())
    return "\n\n---\n\n".join(parts) + "\n"


def download(ref: str) -> tuple[dict[str, bytes], dict[str, list[str]]]:
    """All upstream files as {repo path: bytes}, plus {skill: reference file names}. Verifies hashes at the pinned ref."""
    files, refs = {}, {}
    for name in SKILLS:
        base = f"skills/{name}"
        top = list_dir(base, ref)
        if not any(e["name"] == "SKILL.md" and e["type"] == "file" for e in top):
            raise SyncError(f"{base}/SKILL.md not found in listing")
        files[f"{base}/SKILL.md"] = verified(f"{base}/SKILL.md", fetch(f"{base}/SKILL.md", ref), ref)
        refs[name] = []
        if any(e["name"] == "references" and e["type"] == "dir" for e in top):
            for f in listed_files(f"{base}/references", ref):
                refs[name].append(f)
                files[f"{base}/references/{f}"] = verified(f"{base}/references/{f}",
                                                           fetch(f"{base}/references/{f}", ref), ref)
    if ref == PINNED_REF and set(files) != set(PINNED_HASHES):
        raise SyncError("upstream file set differs from the pinned hash table")
    return files, refs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--out", default="skills-cache")
    ap.add_argument("--ref", type=ref_arg, default=PINNED_REF, help="upstream commit, 40 hex chars (default: pinned)")
    ap.add_argument("--trust-ref", action="store_true",
                    help="required for any --ref other than the pinned one: its files are NOT hash-checked")
    a = ap.parse_args(argv)
    if a.ref != PINNED_REF:
        print(f"note: {a.ref} is not the pinned ref; downloaded files are NOT checked against any hash.", file=sys.stderr)
        if not a.trust_ref:
            print("refusing to continue without --trust-ref", file=sys.stderr)
            return 2
    out = pathlib.Path(a.out)
    try:
        files, refs = download(a.ref)
    except (SyncError, OSError) as e:
        print(f"sync failed: {e}", file=sys.stderr)
        return 1
    try:  # decode every file first: a bad file must leave nothing half written
        decoded = {n: files[f"skills/{n}/SKILL.md"].decode("utf-8").replace("\r\n", "\n") for n in SKILLS}
    except UnicodeDecodeError as e:
        print(f"sync failed: a skill file is not valid UTF-8 ({e})", file=sys.stderr)
        return 1
    prompts = {}
    for name in SKILLS:
        raw = decoded[name]
        d = out / "skills" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(raw, encoding="utf-8", newline="\n")
        prompts[name] = strip_frontmatter(raw)
        for f in refs[name]:
            (d / "references").mkdir(exist_ok=True)
            (d / "references" / f).write_bytes(files[f"skills/{name}/references/{f}"])
    (out / "prompt").mkdir(parents=True, exist_ok=True)
    for name, text in prompts.items():
        (out / "prompt" / f"{name}.md").write_text(text, encoding="utf-8", newline="\n")
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    (out / "prompt" / "all.md").write_text(build_all(agents, prompts), encoding="utf-8", newline="\n")
    (out / "prompt" / "antt-only.md").write_text(build_all(agents, {"antt": prompts["antt"]}, ("antt",)), encoding="utf-8", newline="\n")
    print(f"synced {REPO}@{a.ref[:10]} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
