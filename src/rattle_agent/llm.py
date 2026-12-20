import json, urllib.request, urllib.error


class LLMError(Exception):
    pass


def chat(base_url: str, api_key: str, model: str, messages: list, tools: list, timeout: float = 600) -> dict:
    """One chat-completions call. Returns the assistant message dict."""
    body = json.dumps({"model": model, "messages": messages, "tools": tools, "temperature": 0.2}).encode()
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise LLMError(f"HTTP {e.code}: {e.read()[:500].decode(errors='replace')}") from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise LLMError(str(e)) from e
    try:
        return data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError(f"unexpected response shape: {str(data)[:300]}") from e
