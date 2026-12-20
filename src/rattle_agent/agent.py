import json, enum, dataclasses
from . import llm
from .tools import Workspace
from .toolparse import extract_calls


MAX_CALLS_PER_TURN = 8
INVALID_CTX_FRACTION = 0.9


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


def run_agent(ws: Workspace, system_prompt: str, task: str, *, base_url, api_key, model,
              max_turns=40, chat=llm.chat, log=lambda s: None, ctx=None,
              on_message=lambda m: None, on_usage=lambda turn, usage: None) -> Result:
    messages = []

    def add(m):
        messages.append(m)
        on_message(m)

    add({"role": "system", "content": system_prompt})
    add({"role": "user", "content": task})
    last_rc = None
    prompt_tokens = []
    for turn in range(1, max_turns + 1):
        try:
            msg = chat(base_url, api_key, model, messages, ws.tool_schemas)
        except llm.LLMError as e:
            return Result(Status.LLM_FAILED, turn, last_rc, str(e), prompt_tokens)
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        pt = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else None
        prompt_tokens.append(pt)
        on_usage(turn, usage)
        native = msg.get("tool_calls") or []
        add({"role": "assistant", "content": msg.get("content") or "",
             **({"tool_calls": native} if native else {})})
        if ctx and pt is not None and pt >= INVALID_CTX_FRACTION * ctx:
            return Result(Status.INVALID, turn, last_rc,
                          f"prompt_tokens {pt} >= {int(INVALID_CTX_FRACTION * 100)}% of ctx {ctx}", prompt_tokens)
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
                        return Result(Status.DONE, turn, rc, args.get("summary", ""), prompt_tokens)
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
    return Result(Status.MAX_TURNS, max_turns, last_rc, "turn limit reached", prompt_tokens)
