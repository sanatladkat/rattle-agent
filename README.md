# rattle-agent

Use [Rattle](https://github.com/anthropics/rattle) and AnTT with any model: local (Ollama, llama.cpp, vLLM)
or hosted. Rattle's compiler and proof checker never call a model, so only the instructions that teach a model
the two languages needed porting. This repo packages them.

## Slice 1: portable instruction pack (this repo today)

```sh
python scripts/sync_skills.py --out skills-cache     # needs network, Python 3.10+
```

This fetches the upstream skills at a pinned commit (see `PINNED_REF` in the script) and writes:

| File | Use |
|---|---|
| `skills-cache/prompt/all.md` | one file: `AGENTS.md` rules + both guides. Paste into a system prompt, or point a harness at it |
| `skills-cache/prompt/{antt,rattle}.md` | each guide alone, front matter removed |
| `skills-cache/skills/*` | verbatim upstream layout, including `references/`; copy into a harness that supports skills |

Give the agent the Rattle repo checked out next to your project; the guides refer to paths inside it
(`rattle/docs/GUIDE.md`, `antt/docs/primer.md`). The guides plus references are about 8k tokens, so use a model
context of 16k or more.

Most coding harnesses read an `AGENTS.md` in the project root: copy `skills-cache/prompt/all.md` there.

## Requirements to actually build and prove

x86-64 Linux, Bash 4.4+, Rust (musl target), Bazel. Bootstrapping the compiler takes 4-6 hours on 12 cores with
32 GiB RAM. Run model-written code in a sandbox: Rattle is not security audited.

## Next (not built yet)

Slice 2: a small model-agnostic CLI loop (any OpenAI-compatible endpoint) that runs the checker and feeds errors back.

## Tests

```sh
python -I -m unittest discover -s tests
```
