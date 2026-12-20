import json, enum, dataclasses
from . import llm
from .tools import TOOLS, Workspace
from .toolparse import extract_calls


class Status(enum.Enum):
    DONE = "done"              # checker exited 0 and protected files untouched
    MAX_TURNS = "max_turns"
    LLM_FAILED = "llm_failed"


@dataclasses.dataclass
class Result:
    status: Status
    turns: int
    last_check_rc: int | None
    detail: str = ""


def run_agent(ws: Workspace, system_prompt: str, task: str, *, base_url, api_key, model,
              max_turns=40, chat=llm.chat, log=lambda s: None) -> Result:
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": task}]
    last_rc = None
    for turn in range(1, max_turns + 1):
        try:
            msg = chat(base_url, api_key, model, messages, TOOLS)
        except llm.LLMError as e:
            return Result(Status.LLM_FAILED, turn, last_rc, str(e))
        native = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         **({"tool_calls": native} if native else {})})
        if native:
            calls = []
            for c in native:
                try:
                    a = json.loads(c["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    a = {}
                calls.append((c["function"]["name"], a, c.get("id", c["function"]["name"])))
        else:  # model printed the call as text: results go back as plain user messages
            calls = [(n, a, None) for n, a in extract_calls(msg.get("content"))]
        if not calls:
            messages.append({"role": "user", "content": "Use a tool. Call `finish` when the task is complete."})
            continue
        for name, args, call_id in calls:
            log(f"[{turn}] {name} {str(args)[:120]}")
            if name == "finish":
                rc, out = ws.check()
                last_rc = rc
                bad = ws.tampered()
                if rc == 0 and not bad:
                    return Result(Status.DONE, turn, rc, args.get("summary", ""))
                reply = (f"Not accepted: protected files changed: {bad}. Restore them." if bad
                         else f"Not accepted: checker exited {rc}.\n{out}")
            elif name == "check":
                last_rc, out = ws.check()
                reply = f"checker exit {last_rc}\n{out}"
            else:
                try:
                    fn = getattr(ws, name) if name in ("read_file", "write_file", "run") else None
                    reply = fn(**args) if fn else f"unknown tool {name}"
                except (ValueError, OSError, TypeError) as e:
                    reply = f"error: {e}"
            if call_id is not None:
                messages.append({"role": "tool", "tool_call_id": call_id, "content": reply})
            else:
                messages.append({"role": "user", "content": f"[tool result: {name}]\n{reply}"})
    return Result(Status.MAX_TURNS, max_turns, last_rc, "turn limit reached")
