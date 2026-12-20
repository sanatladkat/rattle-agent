use serde_json::{json, Value};
use std::time::Duration;

#[derive(Debug)]
pub struct LlmError(pub String);

/// One chat-completions call. Returns the assistant message object.
pub fn chat(base_url: &str, api_key: &str, model: &str, messages: &[Value], tools: &Value) -> Result<Value, LlmError> {
    let url = format!("{}/chat/completions", base_url.trim_end_matches('/'));
    let body = json!({"model": model, "messages": messages, "tools": tools, "temperature": 0.2});
    let resp = ureq::post(&url)
        .set("Authorization", &format!("Bearer {api_key}"))
        .timeout(Duration::from_secs(600))
        .send_json(body)
        .map_err(|e| match e {
            ureq::Error::Status(code, r) => {
                let t = r.into_string().unwrap_or_default();
                LlmError(format!("HTTP {code}: {}", t.chars().take(500).collect::<String>()))
            }
            other => LlmError(other.to_string()),
        })?;
    let data: Value = resp.into_json().map_err(|e| LlmError(e.to_string()))?;
    data.pointer("/choices/0/message")
        .cloned()
        .ok_or_else(|| LlmError(format!("unexpected response shape: {}", data.to_string().chars().take(300).collect::<String>())))
}
