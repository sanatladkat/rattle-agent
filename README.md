# rattle-agent

[![tests](https://github.com/sanatladkat/rattle-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/sanatladkat/rattle-agent/actions/workflows/tests.yml)

**Let any model write proofs for [Rattle and AnTT](https://github.com/anthropics/rattle), with the checker as the judge.**

Rattle is a Rust-like language for verified compilation, and AnTT is its proof assistant. Both are new, so no model
has seen much of either. The upstream project ships its AI guidance as plain markdown. This repo turns that
guidance into a small agent loop that works with **any model that speaks the OpenAI-style chat API**: Ollama,
llama.cpp, vLLM, LM Studio, or a hosted endpoint. It also includes a benchmark that measures how well a given model
does.

```
                 ┌──────────────────────────────────────────────┐
  your model ──▶ │  read_file · write_file · check · finish     │
 (any endpoint)  └───────────────┬──────────────────────────────┘
                                 │ finish?
                                 ▼
                 run the real checker ── exit 0 and spec files unchanged? ──▶ accepted
                                 │
                                 └── otherwise ──▶ the model keeps working
```

The model proposes edits. **The checker decides.** A model cannot declare itself done: when it calls `finish`, the
loop runs the real checker and accepts only if it exits 0 and the protected spec files are byte-identical to the
originals.

## Why use it

- **Not tied to one vendor.** One loop, any chat endpoint. It also understands models that print tool calls as text
  instead of using the tool API. Standard library only, no dependencies.
- **Honest completion.** "Done" means the checker said so, not that the model sounded confident. Weakening a theorem
  to make a proof pass is caught.
- **A benchmark you can trust.** 18 proof tasks, with human reference proofs. A separate scorer re-checks every
  attempt from a pristine copy of the task, with no cache, optionally in a no-network Docker container. It rejects
  weakened statements, extra axioms, leftover holes and edited specs.
- **Small enough to read.** The whole package is about 700 lines. The security model is written down in
  [docs/security.md](docs/security.md), including the risks we accept.

## Quick start

You need Python 3.10+ and the AnTT checker (`antt`), built from the upstream repository.

```sh
git clone https://github.com/sanatladkat/rattle-agent && cd rattle-agent
pip install .
python scripts/sync_skills.py --out skills-cache        # fetch and verify the upstream guides

rattle-agent --workdir ~/proofs/demo --check "antt check src" \
  --protect src/Spec.antt --task "Prove every theorem in src/Proofs.antt" \
  --base-url http://localhost:11434/v1 --model qwen3.5:9b \
  --prompt skills-cache/prompt/antt-only.md
```

Settings can also come from `RATTLE_AGENT_BASE_URL`, `RATTLE_AGENT_MODEL` and `RATTLE_AGENT_API_KEY`. Local servers
need no key. Ollama's default context is 4096 tokens and it silently truncates longer prompts, so start it with
`OLLAMA_CONTEXT_LENGTH=16384` or more.

Most coding agents read an `AGENTS.md` from the project root. The one in this repo holds eight rules that apply to
any model: the checker decides, copy names from its output, never weaken a spec, and so on.

## See it work

[docs/example-run.md](docs/example-run.md) walks through a real, unedited attempt: a 9B model on an 8 GB consumer GPU
writes a wrong proof, reads the checker's complaint twice, fixes it, and is accepted on turn 10.

## What we measured

Free local models on one consumer GPU (RTX 3050, 8 GB) through Ollama, thinking switched off, 15 turns per attempt,
3 attempts per task, all 18 tasks. "Pack" is the upstream AnTT guide (about 5k tokens). Every verdict below was
re-scored in the Docker sandbox and matched.

| Model | Prompt | Passed / valid attempts |
|---|---|---|
| qwen3.5:9b | one-line prompt, no pack | 0 / 54 |
| qwen3.5:9b | with pack | 6 / 53 (11%, 95% interval 5-23%) |
| qwen3.5:9b | pack + mistakes sheet | 11 / 52 (all on tasks the sheet was built from; 0 on unseen ones) |
| qwen3.5:4b | one-line prompt, no pack | 0 / 52 |
| qwen3.5:4b | with pack | 1 / 46 |

Plainly:

- **The guide matters.** The same 9B model solved nothing without it and something with it.
- **Small local models handle easy theorems, not hard ones.** Every pass was on a control or an easy theorem. No
  model solved a medium or hard one.
- **The samples are small.** Treat this as a first look, not a ranking of models.

Method, per-run numbers and caveats: [docs/results.md](docs/results.md).

## What is in the box

| Part | What it does |
|---|---|
| `src/rattle_agent/` | The agent loop. Tools: `read_file`, `write_file`, `check`, `finish`, and an optional `run`. |
| `scripts/sync_skills.py` | Downloads the upstream guides at a pinned commit, verifies their hashes, and writes plain-markdown prompts. |
| `benchmark/` | 18 AnTT proof tasks (3 controls, 15 theorems) with reference proofs and two prompt supplements. The statements are written for this benchmark, not copied from the upstream guides. |
| `scripts/score.py` | The authoritative scorer. |
| `scripts/run_bench.py`, `summarize.py`, `rescore.py` | Run a model over the tasks under a time budget, keep full transcripts, print pass rates with confidence intervals, and re-score finished runs in the sandbox. |
| `rust/` | A port of the loop in Rust. Experimental and not hardened. |

Docs: [benchmark and scorer](docs/benchmark.md) · [security model](docs/security.md) · [results](docs/results.md) ·
[example run](docs/example-run.md)

## Safety

The `run` tool executes shell commands the model chooses, so use `--no-run` for benchmarks and run anything else in
a container with only the workspace mounted and no network. Rattle itself is not security audited. Details and the
risks we knowingly accept are in [docs/security.md](docs/security.md).

## Status and limits

A working prototype with a reviewed scorer, not a finished product.

- Only AnTT proofs have been tested. The Rattle compiler has not been built here and no `.rt` program has been checked.
- Only Ollama has been exercised, although the loop is written for any OpenAI-compatible server.
- The Python version is the supported one. The Rust port is experimental.
- This is an independent project, not affiliated with the Rattle authors.

## Tests

```sh
python -I -m unittest discover -s tests
```

Tests that need the AnTT checker skip themselves when it is absent. Set `ANTT_BIN` to run them.
