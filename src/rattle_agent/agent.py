import json, enum, dataclasses, re, time
from . import llm
from .tools import Workspace
from .toolparse import extract_calls


MAX_CALLS_PER_TURN = 8
INVALID_CTX_FRACTION = 0.9
RETRYABLE_HTTP = (500, 502, 503, 504)     # the server broke on this generation (e.g. a malformed tool call); asking again may work
MAX_RETRIES_PER_TURN = 2
MAX_RETRIES_PER_ATTEMPT = 6
RETRY_BACKOFF_SECONDS = 1.0               # doubled on each consecutive retry of the same turn
_CTX_ERROR = re.compile(r"context|length|too long", re.I)

# States of run_agent (one request is outstanding at most, and an answer is applied exactly once):
#   RUNNING    -- start of a turn: send the conversation, nothing is appended before an answer is accepted.
#   RETRYING   -- the request failed with a retryable HTTP error and a retry is left (per turn and per attempt):
#                 back off, go back to RUNNING for the SAME turn (the turn counter does not move, no message is added).
#   DONE       -- finish accepted by the checker.
#   MAX_TURNS  -- turn budget spent (retries do not count as turns).
#   LLM_FAILED -- a non-retryable error (4xx, refused connection, timeout, bad body) or the retries ran out.
#   INVALID    -- the prompt reached INVALID_CTX_FRACTION of ctx, or the server rejected it as too long (HTTP 400).
# Transitions: RUNNING -ok-> next turn | RUNNING -retryable error-> RETRYING -> RUNNING | RUNNING -other error-> LLM_FAILED.


class Status(enum.Enum):
    DONE = "done"              # checker exited 0 and protected files untouched
    MAX_TURNS = "max_turns"
    LLM_FAILED = "llm_failed"
    INVALID = "invalid"        # prompt reached INVALID_CTX_FRACTION of --ctx: the server may have truncated it


@dataclasses.dataclass
class Result:
    status: Status
    turns: int
    last_check_rc: int | None
    detail: str = ""
    prompt_tokens: list = dataclasses.field(default_factory=list)   # usage.prompt_tokens per turn (None if not reported)
    retries: int = 0                                                 # requests repeated after a retryable server error


def run_agent(ws: Workspace, system_prompt: str, task: str, *, base_url, api_key, model,
              max_turns=40, chat=llm.chat, log=lambda s: None, ctx=None,
              on_message=lambda m: None, on_usage=lambda turn, usage: None,
              on_retry=lambda turn, retry, error: None, sleep=time.sleep) -> Result:
    messages = []
    retries = 0

    def add(m, extra=None):
        messages.append(m)
        on_message({**extra, **m} if extra else m)      # extras (e.g. reasoning_content) go to the transcript only

    add({"role": "system", "content": system_prompt})
    add({"role": "user", "content": task})
    last_rc = None
    prompt_tokens = []
    for turn in range(1, max_turns + 1):
        msg, turn_retries = None, 0
        while msg is None:                                   # RUNNING <-> RETRYING for this turn
            try:
                msg = chat(base_url, api_key, model, messages, ws.tool_schemas)
            except llm.LLMError as e:
                status = getattr(e, "status", None)
                if status == 400 and _CTX_ERROR.search(str(e)):
                    return Result(Status.INVALID, turn, last_rc, f"server rejected the prompt as too long: {e}",
                                  prompt_tokens, retries)
                if (status in RETRYABLE_HTTP and turn_retries < MAX_RETRIES_PER_TURN
                        and retries < MAX_RETRIES_PER_ATTEMPT):
                    turn_retries += 1
                    retries += 1
                    log(f"[{turn}] server error, retry {turn_retries}/{MAX_RETRIES_PER_TURN}: {str(e)[:120]}")
                    on_retry(turn, retries, str(e))
                    sleep(RETRY_BACKOFF_SECONDS * 2 ** (turn_retries - 1))
                    continue
                return Result(Status.LLM_FAILED, turn, last_rc, str(e), prompt_tokens, retries)
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        pt = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else None
        prompt_tokens.append(pt)
        on_usage(turn, usage)
        native = msg.get("tool_calls") or []
        extra = {k: v for k, v in msg.items() if k not in ("role", "content", "tool_calls", "usage")}
        add({"role": "assistant", "content": msg.get("content") or "",
             **({"tool_calls": native} if native else {})}, extra)
        if ctx and pt is not None and pt >= INVALID_CTX_FRACTION * ctx:
            return Result(Status.INVALID, turn, last_rc,
                          f"prompt_tokens {pt} >= {int(INVALID_CTX_FRACTION * 100)}% of ctx {ctx}", prompt_tokens, retries)
        if native:
            calls = []
            for c in native:
                try:
                    a = json.loads(c["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    a = {}
                if not isinstance(a, dict):
                    a = {}
                calls.append((c["function"]["name"], a, c.get("id", c["function"]["name"])))
        else:  # model printed the call as text: results go back as plain user messages
            calls = [(n, a, None) for n, a in extract_calls(msg.get("content"))]
        if not calls:
            add({"role": "user", "content": "Use a tool. Call `finish` when the task is complete."})
            continue
        for n, (name, args, call_id) in enumerate(calls):
            log(f"[{turn}] {name} {str(args)[:120]}")
            if n >= MAX_CALLS_PER_TURN:
                reply = f"error: too many tool calls in one turn (max {MAX_CALLS_PER_TURN}); this call was not executed"
            elif name == "finish":
                reply = None
                bad = ws.tampered()                     # before the checker: it must start from the pristine specs
                if bad:
                    reply = f"Not accepted: protected files changed: {bad}. Restore them. The checker was not run."
                else:
                    rc, out = ws.check()
                    last_rc = rc
                    bad = ws.tampered()                 # and after: the checker (or something it left) may not touch them
                    if rc == 0 and not bad:
                        return Result(Status.DONE, turn, rc, args.get("summary", ""), prompt_tokens, retries)
                    reply = (f"Not accepted: protected files changed: {bad}. Restore them." if bad
                             else f"Not accepted: checker exited {rc}.\n{out}")
            elif name == "check":
                last_rc, out = ws.check()
                reply = f"checker exit {last_rc}\n{out}"
            else:
                try:
                    allowed = {t["function"]["name"] for t in ws.tool_schemas}
                    if name == "run" and name not in allowed:
                        raise ValueError("the run tool is disabled in this session")
                    fn = getattr(ws, name) if name in ("read_file", "write_file", "run") else None
                    reply = fn(**args) if fn else f"unknown tool {name}"
                except (ValueError, OSError, TypeError) as e:
                    reply = f"error: {e}"
            if call_id is not None:
                add({"role": "tool", "tool_call_id": call_id, "content": reply})
            else:
                add({"role": "user", "content": f"[tool result: {name}]\n{reply}"})
    return Result(Status.MAX_TURNS, max_turns, last_rc, "turn limit reached", prompt_tokens, retries)
