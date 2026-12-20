# rattle-agent

A small, model-agnostic agent loop and benchmark for writing and proving code in
[Rattle and AnTT](https://github.com/anthropics/rattle), a Rust-like verified-compilation language and its proof
assistant. Any model that speaks the OpenAI-style chat API with tool calling can drive it: Ollama, llama.cpp,
vLLM, LM Studio, or a hosted endpoint.

The model proposes edits. **The checker decides.** A model cannot declare itself done: when it calls `finish`, the
loop runs the real checker and accepts only if it exits 0 and the protected spec files are byte-identical.

## What is in the box

| Part | What it does |
|---|---|
| `src/rattle_agent/` | The agent loop (Python, standard library only). Tools: `read_file`, `write_file`, `check`, `finish`, and an optional `run`. Understands models that print tool calls as text instead of using the tool API. |
| `scripts/sync_skills.py` | Downloads the upstream Rattle/AnTT guides at a pinned commit, verifies their hashes and writes plain-markdown prompts you can give to any model. |
| `benchmark/` | 18 held-out AnTT proof tasks (3 controls, 15 theorems) with human reference proofs. The statements are written for this benchmark, not taken from the upstream guides. |
| `scripts/score.py` | The scorer. Re-checks a finished attempt from a pristine copy of the task, with no cache, optionally inside a no-network Docker container. Weakened statements, extra axioms, leftover holes, edited specs, symlinks and a stale cache all score as failures. |
| `scripts/run_bench.py`, `summarize.py`, `rescore.py` | Run a model over the tasks with a time budget, keep full transcripts, print pass rates with confidence intervals, and re-score finished runs in the sandbox. |
| `rust/` | A port of the loop in Rust. Experimental, not hardened, not for benchmarking. |

## Quick start

You need the AnTT checker (`antt`) built from the upstream repository and Python 3.10+.

```sh
python scripts/sync_skills.py --out skills-cache          # fetch and verify the upstream guides
export PYTHONPATH=src
python -m rattle_agent --workdir ~/proofs/demo --check "antt check src" \
  --protect src/Spec.antt --task "Prove every theorem in src/Proofs.antt" \
  --base-url http://localhost:11434/v1 --model qwen3.5:9b
```

Settings can also come from `RATTLE_AGENT_BASE_URL`, `RATTLE_AGENT_MODEL` and `RATTLE_AGENT_API_KEY`. Local servers
need no key. The Ollama default context is 4096 tokens and silently truncates longer prompts: start it with
`OLLAMA_CONTEXT_LENGTH=16384` or more, and pass `--ctx` to the benchmark runner so a truncated attempt is marked
INVALID instead of counted as a failure.

Most coding agents read an `AGENTS.md` from the project root. The one in this repo holds eight rules that apply to
any model (the checker decides, copy names from its output, never weaken a spec, and so on).

## What we measured

Free, local models on one consumer GPU (RTX 3050, 8 GB) through Ollama, thinking switched off, 15 turns per attempt,
3 attempts per task, all 18 tasks. "Pack" is the upstream AnTT guide fetched by `sync_skills.py` (about 5k tokens).
Attempts where the prompt came close to the context limit are excluded as INVALID.

| Model | Prompt | Passed / valid attempts |
|---|---|---|
| qwen3.5:9b | with pack | 6 / 53 (11%, 95% interval 5-23%) |
| qwen3.5:9b | pack + mistakes sheet | 11 / 52 (all on tasks the sheet was built from; 0 on unseen ones) |
| qwen3.5:9b | one-line prompt, no pack | 0 / 54 |
| qwen3.5:4b | with pack | 1 / 46 |
| qwen3.5:4b | one-line prompt, no pack | 0 / 52 |

What this does and does not show:

- The guide matters: the same 9B model solved nothing without it. Small models are weak at a language that is new to them.
- Every pass was on a control or an easy theorem. No local model solved a medium or hard one.
- The intervals are wide and the runs are small. Treat the numbers as a first look, not a ranking of the models.
- Only AnTT proofs were tested. We have not built the Rattle compiler or checked any `.rt` program.
- We only ran models through Ollama. The loop is written for any OpenAI-compatible server but has not been
  exercised against others.

Method, per-run numbers and the caveats are in [docs/results.md](docs/results.md).

## Safety

The loop executes model output, so treat everything the model returns as untrusted. In short: use `--no-run`
for benchmarks, run anything else in a container with only the workspace mounted and no network, and score results with
`score.py --sandbox docker`, not with the loop's own `finish` gate (which is a convenience, not a security boundary).
Details and known limits are in [docs/security.md](docs/security.md).

## More

- [docs/benchmark.md](docs/benchmark.md): tasks, scorer rules, runner flags, INVALID attempts, re-scoring.
- [docs/security.md](docs/security.md): threat model and what is and is not protected.
- Tests: `python -I -m unittest discover -s tests` (the tests that need the checker are skipped when it is absent).

## Status

A working prototype with a reviewed scorer, not a finished product. Rattle itself is a research preview upstream;
this repo is independent of it and of any particular model provider.
