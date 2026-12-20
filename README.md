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

## Slice 2: checker-gated agent loop (Python and Rust)

Two implementations with the same tools, the same `finish` gate and the same flags: Python in `src/` (standard library only) and Rust in `rust/` (`ureq`, `serde_json`, `sha2`). Pick whichever fits your setup.

A small loop, standard library only, for any OpenAI-compatible endpoint with tool calling
(Ollama `http://localhost:11434/v1`, llama.cpp server, vLLM, LM Studio, or a hosted API).
The model gets `read_file`, `write_file`, `run`, `check` and `finish`. It cannot declare itself done:
on `finish` the loop runs your checker itself and accepts only if it exits 0 and no `--protect`ed
spec file changed. Otherwise the checker output goes back to the model.

```sh
python scripts/sync_skills.py --out skills-cache
export PYTHONPATH=src
python -m rattle_agent --workdir ~/proofs/demo --check "antt check src" \
  --protect src/Spec.antt --task "Prove every theorem in src/Proofs.antt" \
  --base-url http://localhost:11434/v1 --model qwen2.5-coder:32b
```

Rust: `cd rust && cargo build --release`, then run `target/release/rattle-agent` with the same flags.

Settings can also come from `RATTLE_AGENT_BASE_URL`, `RATTLE_AGENT_MODEL` and `RATTLE_AGENT_API_KEY`.
For Rattle crates use `--check "bazel build //PKG:NAME"`. The `run` tool executes model-chosen shell
commands, so use a container or WSL, never your main account.

## Tests

```sh
python -I -m unittest discover -s tests   # Python
(cd rust && cargo test)                    # Rust (Unix: the tests use sh)
```
