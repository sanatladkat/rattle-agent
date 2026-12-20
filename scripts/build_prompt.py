#!/usr/bin/env python3
"""Append the common-mistakes supplement to the AnTT prompt and write the result.

    build_prompt.py [OUT]     default OUT: benchmark/prompts/pack-plus-mistakes.generated.md

Reads skills-cache/prompt/antt-only.md and benchmark/prompts/mistakes.md, writes them joined by a blank line,
and prints the estimated token count (characters / 4).
"""
import argparse, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = ROOT / "skills-cache" / "prompt" / "antt-only.md"
EXTRA = ROOT / "benchmark" / "prompts" / "mistakes.md"
DEFAULT_OUT = ROOT / "benchmark" / "prompts" / "pack-plus-mistakes.generated.md"


def build(base: str, extra: str) -> str:
    return base.rstrip("\n") + "\n\n" + extra.strip("\n") + "\n"


def estimate_tokens(text: str) -> int:
    return len(text) // 4


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", nargs="?", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)
    for p in (BASE, EXTRA):
        if not p.is_file():
            print(f"build_prompt.py: missing {p}", file=sys.stderr)
            return 2
    text = build(BASE.read_text(encoding="utf-8"), EXTRA.read_text(encoding="utf-8"))
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"wrote {out}: {len(text)} chars, about {estimate_tokens(text)} tokens "
          f"(supplement alone: about {estimate_tokens(EXTRA.read_text(encoding='utf-8'))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
