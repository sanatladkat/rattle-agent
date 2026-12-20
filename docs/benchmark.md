# Benchmark

`benchmark/tasks/` holds 18 held-out AnTT proof tasks: 3 controls (`c1`-`c3`, solvable in a line) and 15 theorems
(`t01`-`t15`, tiers easy, medium and hard in each `meta.json`). Each task has `project/` (the checker project, the
protected statement files `src/Defs.antt` and `src/Spec.antt`, and a `src/Proofs.antt` skeleton with a `?todo` hole),
`task.txt` (the instruction given to the model) and `reference/Proofs.antt` (a human proof that the scorer accepts).
The definitions are written for this benchmark, so the statements are not in the upstream guides or library.

**Scorer.** `scripts/score.py` is the only authority on whether an attempt passed:

```sh
python scripts/score.py --task benchmark/tasks/t05 --workspace DIR [--antt PATH] [--antt-lib DIR] \
                        [--sandbox docker|none] [--json verdict.json]
```

It copies the task's pristine project to a fresh directory and overlays only `src/Proofs.antt` and `src/Proofs/**/*.antt`
from the workspace (helper modules go under `src/Proofs/` and are declared with `pub mod` in `Proofs.antt`). It rejects symlinks, special files and oversize files. The protected files (`antt-project.json`,
`src/Lib.antt`, `src/Defs.antt`, `src/Spec.antt`) always come from the pristine copy, never from the workspace; a
workspace copy that differs from the pristine one fails the attempt ("protected file ... was modified"), except that
the order of the `mounts` entries and the library path inside them are ignored for `antt-project.json` (the runner
writes the real library path there). It scans the model's files for holes, `?` placeholders, `{! !}`, `Prim.Axiom`,
`sorry`, and the declaration keywords `axiom`, `postulate` and `unsafe` at the start of a declaration (a proof that
only uses a name such as `Axiom` or `admit` is not rejected; the checker itself refuses real axioms), then runs `antt check --no-cache src` (never `--allow-holes`). The
pristine `Spec.antt` imports the model's `thm` and restates the theorem, so a weakened or renamed statement does not
type-check. The verdict is JSON: `task`, `passed`, `reasons`, `sandbox`, `checker_exit`. Exit status: 0 passed,
1 failed, 2 the scorer could not run. The checker location comes from `--antt` or `ANTT_BIN` (its library from
`--antt-lib`, `ANTT_LIB`, or the checkout it sits in).

`--sandbox none` runs the checker as a plain child process with a scrubbed environment and a timeout; the verdict
records `"sandbox": "none"`. Use it only on a machine you can afford to lose. `--sandbox docker` runs it in a container
with no network and a read-only filesystem, and fails with exit 2 if Docker is not usable (the image needs a glibc
that can run your `antt` binary; set it with `--docker-image`).

**Runner.** `scripts/run_bench.py` runs `python -m rattle_agent --no-run` on fresh copies of the tasks and scores each
final workspace with `score.py`:

```sh
python scripts/run_bench.py --model qwen2.5-coder:32b --base-url http://localhost:11434/v1 --ctx 32768 \
    --tasks all --attempts 3 --max-turns 30 --attempt-timeout 900 --total-budget-seconds 14400
```

Results go to `benchmark/results/<run-id>/` (git-ignored): one JSONL transcript per attempt (model, settings, prompt
hashes, every message, each turn's `usage.prompt_tokens`, the final diff, the verdict) and `summary.json`. Attempts
run round-robin over the tasks, so a budget stop leaves an even sample; the run ends cleanly when
`--total-budget-seconds` is used up.

**INVALID.** If any turn's prompt reaches 90% of `--ctx`, the server may have cut the prompt, so the attempt tells you
nothing about the model. It is stopped, marked INVALID, and counted neither as a pass nor as a fail. Without `--ctx`
no attempt can be marked INVALID, so pass the real context size of your server. With `--ctx` set, an attempt in which
the server returned no `usage.prompt_tokens` for a turn is INVALID too (the 90% check could not run), and so is an HTTP
400 answer that mentions context, length or "too long". Every attempt record carries `no_usage` (true when usage was
missing) and the summary counts them.

**Server errors.** A malformed generation can make the server answer HTTP 500 (for example Ollama's `XML syntax error`
on a broken tool call). On 500, 502, 503 or 504 the loop repeats the same turn (nothing is appended), at most twice per
turn and six times per attempt, with a 1 s then 2 s pause; retries do not count as turns. Other errors (4xx, refused
connection, timeout) end the attempt as `llm_failed`. The number of retries is in the transcript (`retry` records, the
`retries` field of `usage` and `result` records) and in each attempt record and the summary.

Transcripts keep every extra field the server returns on an assistant message (`reasoning_content`, `reasoning`, ...);
only `role`, `content` and `tool_calls` are sent back to the server. The attempt also stores `final_files` (the
model-writable files verbatim, size-capped) so it can be re-scored exactly.

**Summaries and re-scoring.** `python scripts/summarize.py DIR...` prints a markdown table per results directory and
overall (pass rate with a Wilson 95% interval, by task and tier). `python scripts/rescore.py DIR --antt A --antt-lib L
--sandbox docker` rebuilds each finished attempt's workspace (from `final_files`, else from the recorded diff), runs
the authoritative scorer on it and writes `rescore.json` with any disagreement against the recorded verdict.

**Reading results.** A run where nothing passed is inconclusive on its own: look at the invalid, timeout and scorer
error counts and read a few transcripts first (a prompt that does not fit, a server that stalls, or a wrong checker path
all look like zero). A pass means the checker accepted the proof of the stated theorem; it does not say how the
model got there.

**Sandboxed scoring (Docker).** `--sandbox docker` runs every checker call in a container with no network, a read-only
root, all capabilities dropped, and only the project, the `antt` binary and the library mounted read-only. The
library must be a dereferenced copy (`cp -rL`, symlinks would dangle in the container) and the image only needs a
recent glibc (`python:3.12-slim` works). Example: `python scripts/score.py --task benchmark/tasks/t01 --workspace DIR
--antt /path/antt --antt-lib /path/lib-copy --sandbox docker`. Set `RATTLE_REASONING_EFFORT=none` to switch thinking
off on servers that support it (the value is recorded in the transcript header as `settings.reasoning_effort`, null when unset).
