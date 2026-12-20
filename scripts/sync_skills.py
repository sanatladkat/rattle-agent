#!/usr/bin/env python3
"""Fetch the upstream Rattle/AnTT skills at a pinned commit and make them usable by any model.

Outputs (under --out, default ./skills-cache):
  skills/antt/SKILL.md, skills/rattle/SKILL.md, skills/rattle/references/*.md   (verbatim upstream)
  prompt/antt.md, prompt/rattle.md   (same text, YAML frontmatter removed: paste into any system prompt)
  prompt/all.md                      (AGENTS.md + both prompts, one file for harnesses that take a single file)
"""
import argparse, json, pathlib, re, sys, urllib.request

REPO = "anthropics/rattle"
PINNED_REF = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
SKILLS = ("antt", "rattle")
ROOT = pathlib.Path(__file__).resolve().parent.parent


def fetch(path: str, ref: str) -> bytes:
    url = f"https://raw.githubusercontent.com/{REPO}/{ref}/{path}"
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


def list_dir(path: str, ref: str) -> list[str]:
    url = f"https://api.github.com/repos/{REPO}/contents/{path}?ref={ref}"
    with urllib.request.urlopen(url, timeout=30) as r:
        return [e["name"] for e in json.load(r) if e["type"] == "file"]


def strip_frontmatter(text: str) -> str:
    return re.sub(r"\A---\n.*?\n---\n+", "", text, count=1, flags=re.S)


def build_all(agents_md: str, prompts: dict[str, str]) -> str:
    parts = [agents_md.strip()]
    for name in SKILLS:
        parts.append(f"<!-- upstream skill: {name} -->\n" + prompts[name].strip())
    return "\n\n---\n\n".join(parts) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--out", default="skills-cache")
    ap.add_argument("--ref", default=PINNED_REF, help="upstream commit (default: pinned)")
    a = ap.parse_args(argv)
    out = pathlib.Path(a.out)
    prompts = {}
    for name in SKILLS:
        raw = fetch(f"skills/{name}/SKILL.md", a.ref).decode("utf-8").replace("\r\n", "\n")
        d = out / "skills" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(raw, encoding="utf-8", newline="\n")
        prompts[name] = strip_frontmatter(raw)
        try:
            refs = list_dir(f"skills/{name}/references", a.ref)
        except Exception:
            refs = []
        for f in refs:
            (d / "references").mkdir(exist_ok=True)
            (d / "references" / f).write_bytes(fetch(f"skills/{name}/references/{f}", a.ref))
    (out / "prompt").mkdir(parents=True, exist_ok=True)
    for name, text in prompts.items():
        (out / "prompt" / f"{name}.md").write_text(text, encoding="utf-8", newline="\n")
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    (out / "prompt" / "all.md").write_text(build_all(agents, prompts), encoding="utf-8", newline="\n")
    print(f"synced {REPO}@{a.ref[:10]} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
