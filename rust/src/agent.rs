use crate::llm::LlmError;
use crate::tools::{tool_schemas, Workspace};
use serde_json::{json, Value};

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
        let calls = msg.get("tool_calls").and_then(|c| c.as_array()).cloned().unwrap_or_default();
        let mut assistant = json!({"role": "assistant", "content": msg.get("content").and_then(|c| c.as_str()).unwrap_or("")});
        if !calls.is_empty() {
            assistant["tool_calls"] = Value::Array(calls.clone());
        }
        messages.push(assistant);
        if calls.is_empty() {
            messages.push(json!({"role": "user", "content": "Use a tool. Call `finish` when the task is complete."}));
            continue;
        }
        for c in &calls {
            let name = c.pointer("/function/name").and_then(|n| n.as_str()).unwrap_or("");
            let args: Value = c.pointer("/function/arguments").and_then(|a| a.as_str())
                .and_then(|s| serde_json::from_str(s).ok()).unwrap_or_else(|| json!({}));
            let arg = |k: &str| args.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
            log(&format!("[{turn}] {name} {}", args.to_string().chars().take(120).collect::<String>()));
            let reply = match name {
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
            messages.push(json!({"role": "tool", "tool_call_id": c.get("id").and_then(|i| i.as_str()).unwrap_or(name), "content": reply}));
        }
    }
    AgentResult { status: Status::MaxTurns, turns: max_turns, last_check_rc: last_rc, detail: "turn limit reached".into() }
}
