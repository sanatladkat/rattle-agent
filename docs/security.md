# Security model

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
