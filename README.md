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

Downloads are verified against a sha256 table for the pinned commit stored in the script; `--ref` accepts only a
full 40-character commit id, and any ref other than the pinned one needs `--trust-ref` because its files cannot be
hash-checked.

Give the agent the Rattle repo checked out next to your project; the guides refer to paths inside it
(`rattle/docs/GUIDE.md`, `antt/docs/primer.md`). The guides plus references are about 8k tokens, so use a model
context of 16k or more.

Most coding harnesses read an `AGENTS.md` in the project root: copy `skills-cache/prompt/all.md` there.

## Requirements to actually build and prove

x86-64 Linux, Bash 4.4+, Rust (musl target), Bazel. Bootstrapping the compiler takes 4-6 hours on 12 cores with
32 GiB RAM. Run model-written code in a sandbox (container, no network): Rattle is not security audited.

## Slice 2: checker-gated agent loop (Python and Rust)

Two implementations with the same tools, the same `finish` gate and the same flags: Python in `src/` (standard library only) and Rust in `rust/` (`ureq`, `serde_json`, `sha2`).

The Python implementation is the supported one and the only one that carries the hardening described below.
**The Rust crate is experimental, not hardened, not for benchmark use.**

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

Rust (experimental, see above): `cd rust && cargo build --release`, then run `target/release/rattle-agent` with the same flags.

Settings can also come from `RATTLE_AGENT_BASE_URL`, `RATTLE_AGENT_MODEL` and `RATTLE_AGENT_API_KEY`.
For Rattle crates use `--check "bazel build //PKG:NAME"`.

### Flags

| Flag | Meaning |
|---|---|
| `--workdir DIR` | the workspace; the model can read and write files only inside it |
| `--check CMD` | checker command, run in the workspace; exit 0 means accepted |
| `--protect FILE` | spec file the model may not change (repeatable). Must be an existing regular file inside the workspace |
| `--no-run` | remove the `run` tool entirely (not offered to the model, calls rejected). Recommended for benchmarks |
| `--api-key-env NAME` | env var holding the API key (default `RATTLE_AGENT_API_KEY`); it is removed from the environment of every command the model can start |
| `--prompt FILE` | system prompt (default: `skills-cache/prompt/all.md` in this repo, found relative to the repo, not the current directory). A file inside `--workdir` is refused |
| `--max-turns N`, `--step-timeout SECONDS` | turn limit; time limit per `run`/`check` command |

### Security model

Everything the model returns, and every file it reads, is untrusted.

* **`run` executes model-chosen shell commands** with your privileges. Use `--no-run` for benchmarks. For anything
  else run the whole agent in a container that has only the workspace mounted and no network. Do not run it on
  a main or daily-use account.
* **Checker trust.** At startup the first word of `--check` is resolved to an absolute path using a search that
  never looks in the workspace (or the current directory; on Windows the child also gets
  `NoDefaultCurrentDirectoryInExePath=1`). If it only exists inside the workspace the agent refuses to start.
  Only the first word is pinned: keep the checker command a single program invocation.
  **Every file the checker reads must be protected with `--protect` or live outside the workspace**, otherwise the
  model can change the checker's behaviour by editing it with `write_file`.
* **Process control.** Each `run`/`check` command gets its own process group (POSIX) or job object (Windows, with
  `taskkill /T` as fallback) and the tree is killed after every command. This is best effort: a process that
  deliberately escapes (`setsid`, a double fork, or on Windows a process created through WMI) survives. Only a
  container or VM boundary contains it. Output is capped at 1 MiB and each command has a deadline.
* **`finish` is a convenience gate, not a security boundary.** It hashes the protected files before and after the
  checker runs and both must equal the start-of-run hashes (symlinks are hashed through the unresolved path).
  It cannot see a process that rewrites a protected file while the checker is running and restores it
  afterwards, whether that is an escaped background process or code the checker itself executes. For results that
  must be trusted, re-check the final workspace outside the loop, from a pristine copy of the spec, in a container
  (the benchmark scorer does this).
* **Secrets.** `--api-key-env` removes the key from the environment of the commands the agent starts, but any
  command running as the same user can still read it from the agent process itself. Never give a sandbox the key:
  run the loop on the host and the checker (and `run`, if enabled) in a container without it. Local servers such as
  Ollama need no key.
* **Planted modules.** Only the first word of `--check` is pinned. Interpreters still load code from the working
  directory (`python -m unittest` imports a `unittest.py` the model wrote there). Use isolated mode (`python -I`) or
  run the checker from a directory outside the workspace.
* **Limits.** `read_file` reads regular files up to 1 MiB only; at most 8 tool calls run per model turn; absolute,
  drive-letter and UNC paths are rejected; a text-form tool call is accepted only when the whole reply is exactly one
  JSON object (or a list of them), optionally in a code fence or `<tool_call>` tags.

## Tests

```sh
python -I -m unittest discover -s tests   # Python
(cd rust && cargo test)                    # Rust (Unix: the tests use sh)
```
