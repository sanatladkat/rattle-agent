"""Fallback for models that print a tool call as JSON text instead of using `tool_calls`.

Model output is untrusted. A text call executes only when the whole message, once markdown fences,
<tool_call> tags and surrounding whitespace are removed, is exactly one JSON object (or a list of
objects). JSON that merely appears inside prose never executes."""
import json, re

TOOL_NAMES = {"read_file", "write_file", "run", "check", "finish"}

_FENCE = re.compile(r"\A```[A-Za-z]*[ \t]*\n?(.*?)\n?```\Z", re.S)


_OPEN, _CLOSE = "<tool_call>", "</tool_call>"


def _blocks_only(text: str) -> list[str] | None:
    """Bodies of consecutive <tool_call> blocks separated only by whitespace, else None."""
    bodies, pos = [], 0
    while pos < len(text):
        if not text.startswith(_OPEN, pos):
            return None                               # prose before, between or after blocks
        end = text.find(_CLOSE, pos)
        if end == -1:
            return None
        body = text[pos + len(_OPEN):end]
        if _OPEN in body:
            return None                               # a block opened inside another block
        bodies.append(body.strip())
        pos = end + len(_CLOSE)
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return bodies or None


def _bodies(content: str) -> list[str]:
    text = content.strip()
    blocks = _blocks_only(text) if text.startswith(_OPEN) else None
    if blocks is not None:
        return blocks
    if text.startswith("<tool_call>") and text.endswith("</tool_call>") and text.count("<tool_call>") == 1:
        text = text[len("<tool_call>"):-len("</tool_call>")].strip()
    m = _FENCE.match(text)
    if m:
        text = m.group(1).strip()
    return [text]


def _one(obj) -> tuple[str, dict] | None:
    if not isinstance(obj, dict) or obj.get("name") not in TOOL_NAMES:
        return None
    args = obj.get("arguments", obj.get("parameters", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return obj["name"], args if isinstance(args, dict) else {}


def extract_calls(content: str) -> list[tuple[str, dict]]:
    out = []
    for body in _bodies(content or ""):
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return []
        items = data if isinstance(data, list) else [data]
        if not items or not all(isinstance(i, dict) for i in items):
            return []
        for i in items:
            call = _one(i)
            if call:
                out.append(call)
    return out
