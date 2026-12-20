import json, os, urllib.request, urllib.error


class LLMError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status        # HTTP status code when the server answered with one, else None


def chat(base_url: str, api_key: str, model: str, messages: list, tools: list, timeout: float = 600) -> dict:
    """One chat-completions call. Returns the assistant message dict, plus a `usage` key (the server's token counts)."""
    payload = {"model": model, "messages": messages, "tools": tools, "temperature": 0.2}
    effort = os.environ.get("RATTLE_REASONING_EFFORT")      # optional: "none"/"low"/"medium"/"high" for servers that support it
    if effort:
        payload["reasoning_effort"] = effort
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise LLMError(f"HTTP {e.code}: {e.read()[:500].decode(errors='replace')}", e.code) from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise LLMError(str(e)) from e
    try:
        msg = dict(data["choices"][0]["message"])
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise LLMError(f"unexpected response shape: {str(data)[:300]}") from e
    usage = data.get("usage") if isinstance(data, dict) else None
    msg["usage"] = usage if isinstance(usage, dict) else {}     # the server's own count, never the model's text
    return msg
