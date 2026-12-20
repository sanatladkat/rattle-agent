# Working on Rattle and AnTT code

You are writing programs in Rattle (`.rt`, Rust-like) and proofs in AnTT (`.antt`). Both are new
languages that are not in your training data. Your habits from Rust, Lean and Agda produce wrong text
often. Follow the two guides below this section (they are the upstream authors' own instructions).

## Rules that hold for any model

1. **The checker decides, not you.** A task is done only when the build or check command exits 0 for the
   whole target. Never say a proof works because it looks right. Quote the command and its exit status.
2. **Run the checker after every edit.** Small crates check in seconds. Do not write a large file blind.
3. **Copy names from the checker's output.** Never invent a lemma, constructor or goal name. If the
   output prints text to paste, paste it.
4. **Read the first error first.** A parse or layout error voids the file and hides all others.
5. **Do not weaken the spec to make a proof pass.** Changing a `requires`, `ensures`, theorem statement
   or an axiom needs the user's approval. Never add an axiom, `sorry`-style hole or unproved assumption
   without saying so plainly.
6. **Search long documents by heading** (`grep -n '^#'`) and read only the section you need.
7. Only x86-64 Linux is supported. Run builds in a sandbox or container with only the workspace mounted and no
   network: Rattle is not security audited. The `run` tool (when offered) executes shell commands you choose; use it
   only for reading and searching. If this session has no `run` tool, use `check` for everything else.
8. Never edit the files you were told are protected.

## Tools you need

A shell, file read/write, and `grep`. The upstream guides use Bazel (`bazel run //PKG:NAME.dev`,
`bazel build`) for Rattle and `cargo build --release -p antt` for the AnTT checker.

## Operator notes for the rattle-agent loop

The `run` tool executes model-chosen shell commands with the operator's privileges. Operators: pass `--no-run` for
benchmarks (the tool is removed), and otherwise run the loop in a container that mounts only the workspace and has no
network, never on a main account. Other flags: `--protect FILE` (existing regular file the model may not change;
every file the checker reads must be protected or live outside the workspace), `--api-key-env NAME` (this variable is
removed from the environment of commands the model starts) and `--prompt FILE` (must not be inside `--workdir`).
The checker's first word is resolved outside the workspace at startup. See `docs/security.md` for the full list.
