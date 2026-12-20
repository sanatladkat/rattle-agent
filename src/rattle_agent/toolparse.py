"""Fallback for models that print a tool call as JSON text instead of using `tool_calls`."""
import json, re

TOOL_NAMES = {"read_file", "write_file", "run", "check", "finish"}


def extract_calls(content: str) -> list[tuple[str, dict]]:
    """Find JSON objects like {"name": "check", "arguments": {...}} in free text (also inside
    ```json fences or <tool_call> tags). Only known tool names count."""
    out, dec, i = [], json.JSONDecoder(), 0
    text = re.sub(r"</?tool_call>|```(?:json)?", " ", content or "")
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        i = end
        if isinstance(obj, dict) and obj.get("name") in TOOL_NAMES:
            args = obj.get("arguments", obj.get("parameters", {}))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            out.append((obj["name"], args if isinstance(args, dict) else {}))
    return out
