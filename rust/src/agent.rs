use crate::llm::LlmError;
use crate::tools::{tool_schemas, Workspace};
use serde_json::{json, Value};

const TOOL_NAMES: [&str; 5] = ["read_file", "write_file", "run", "check", "finish"];

/// Fallback for models that print a tool call as JSON text instead of using `tool_calls`.
/// Finds objects like {"name": "check", "arguments": {...}} in free text (also inside
/// markdown code fences or `<tool_call>` tags). Only known tool names count.
pub fn extract_calls(content: &str) -> Vec<(String, Value)> {
    let text = content.replace("</tool_call>", " ").replace("<tool_call>", " ").replace("```json", " ").replace("```", " ");
    let mut out = vec![];
    let mut i = 0;
    while let Some(off) = text[i..].find('{') {
        i += off;
        let mut stream = serde_json::Deserializer::from_str(&text[i..]).into_iter::<Value>();
        match stream.next() {
            Some(Ok(obj)) => {
                let used = stream.byte_offset();
                if let Some(name) = obj.get("name").and_then(|n| n.as_str()).filter(|n| TOOL_NAMES.contains(n)) {
                    let args = obj.get("arguments").or_else(|| obj.get("parameters")).cloned().unwrap_or_else(|| json!({}));
                    let args = match args {
                        Value::String(s) => serde_json::from_str(&s).unwrap_or_else(|_| json!({})),
                        other => other,
                    };
                    out.push((name.to_string(), if args.is_object() { args } else { json!({}) }));
                }
                i += used.max(1);
            }
            _ => i += 1,
        }
    }
    out
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Status {
    Done,      // checker exited 0 and protected files untouched
    MaxTurns,
    LlmFailed,
}

impl Status {
    pub fn as_str(&self) -> &'static str {
        match self { Status::Done => "done", Status::MaxTurns => "max_turns", Status::LlmFailed => "llm_failed" }
    }
}

#[derive(Debug)]
pub struct AgentResult {
    pub status: Status,
    pub turns: usize,
    pub last_check_rc: Option<i32>,
    pub detail: String,
}

/// `chat` receives the message history and the tool schemas and returns the assistant message.
pub fn run_agent(
    ws: &Workspace,
    system_prompt: &str,
    task: &str,
    max_turns: usize,
    chat: &mut dyn FnMut(&[Value], &Value) -> Result<Value, LlmError>,
    log: &dyn Fn(&str),
) -> AgentResult {
    let tools = tool_schemas();
    let mut messages = vec![json!({"role": "system", "content": system_prompt}), json!({"role": "user", "content": task})];
    let mut last_rc: Option<i32> = None;
    for turn in 1..=max_turns {
        let msg = match chat(&messages, &tools) {
            Ok(m) => m,
            Err(e) => return AgentResult { status: Status::LlmFailed, turns: turn, last_check_rc: last_rc, detail: e.0 },
        };
        let native = msg.get("tool_calls").and_then(|c| c.as_array()).cloned().unwrap_or_default();
        let mut assistant = json!({"role": "assistant", "content": msg.get("content").and_then(|c| c.as_str()).unwrap_or("")});
        if !native.is_empty() {
            assistant["tool_calls"] = Value::Array(native.clone());
        }
        messages.push(assistant);
        // (name, args, Some(call id) for native calls; None for calls printed as text)
        let calls: Vec<(String, Value, Option<String>)> = if !native.is_empty() {
            native.iter().map(|c| {
                let name = c.pointer("/function/name").and_then(|n| n.as_str()).unwrap_or("").to_string();
                let args = c.pointer("/function/arguments").and_then(|a| a.as_str())
                    .and_then(|s| serde_json::from_str(s).ok()).unwrap_or_else(|| json!({}));
                let id = c.get("id").and_then(|i| i.as_str()).unwrap_or(&name).to_string();
                (name, args, Some(id))
            }).collect()
        } else {
            extract_calls(msg.get("content").and_then(|c| c.as_str()).unwrap_or(""))
                .into_iter().map(|(n, a)| (n, a, None)).collect()
        };
        if calls.is_empty() {
            messages.push(json!({"role": "user", "content": "Use a tool. Call `finish` when the task is complete."}));
            continue;
        }
        for (name, args, call_id) in &calls {
            let arg = |k: &str| args.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
            log(&format!("[{turn}] {name} {}", args.to_string().chars().take(120).collect::<String>()));
            let reply = match name.as_str() {
                "finish" => {
                    let (rc, out) = ws.check();
                    last_rc = Some(rc);
                    let bad = ws.tampered();
                    if rc == 0 && bad.is_empty() {
                        return AgentResult { status: Status::Done, turns: turn, last_check_rc: last_rc, detail: arg("summary") };
                    }
                    if !bad.is_empty() { format!("Not accepted: protected files changed: {bad:?}. Restore them.") }
                    else { format!("Not accepted: checker exited {rc}.\n{out}") }
                }
                "check" => { let (rc, out) = ws.check(); last_rc = Some(rc); format!("checker exit {rc}\n{out}") }
                "read_file" => ws.read_file(&arg("path")).unwrap_or_else(|e| format!("error: {e}")),
                "write_file" => ws.write_file(&arg("path"), &arg("content")).unwrap_or_else(|e| format!("error: {e}")),
                "run" => ws.run(&arg("command")),
                other => format!("unknown tool {other}"),
            };
            match call_id {
                Some(id) => messages.push(json!({"role": "tool", "tool_call_id": id, "content": reply})),
                None => messages.push(json!({"role": "user", "content": format!("[tool result: {name}]\n{reply}")})),
            }
        }
    }
    AgentResult { status: Status::MaxTurns, turns: max_turns, last_check_rc: last_rc, detail: "turn limit reached".into() }
}
