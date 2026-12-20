#![cfg(unix)]
use rattle_agent::agent::{run_agent, Status};
use rattle_agent::llm::LlmError;
use rattle_agent::tools::Workspace;
use serde_json::{json, Value};
use std::time::Duration;

fn call(name: &str, args: Value) -> Value {
    json!({"content": "", "tool_calls": [{"id": "c1", "function": {"name": name, "arguments": args.to_string()}}]})
}

fn setup() -> (tempdir::Dir, Workspace) {
    let d = tempdir::Dir::new();
    std::fs::write(d.path().join("proof.txt"), "bad").unwrap();
    std::fs::write(d.path().join("spec.txt"), "theorem").unwrap();
    let ws = Workspace::new(d.path(), "grep -q ok proof.txt", &["spec.txt".to_string()], Duration::from_secs(30)).unwrap();
    (d, ws)
}

fn run(ws: &Workspace, msgs: Vec<Value>, max: usize) -> rattle_agent::agent::AgentResult {
    let mut it = msgs.into_iter();
    let mut chat = |_: &[Value], _: &Value| Ok(it.next().expect("script exhausted"));
    run_agent(ws, "sys", "task", max, &mut chat, &|_| {})
}

mod tempdir {
    pub struct Dir(std::path::PathBuf);
    impl Dir {
        pub fn new() -> Self {
            let p = std::env::temp_dir().join(format!("ra-{}-{:?}", std::process::id(), std::thread::current().id()).replace(['(', ')', ' '], ""));
            let _ = std::fs::remove_dir_all(&p);
            std::fs::create_dir_all(&p).unwrap();
            Dir(p)
        }
        pub fn path(&self) -> &std::path::Path { &self.0 }
    }
    impl Drop for Dir { fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); } }
}

#[test]
fn finish_rejected_until_checker_passes() {
    let (_d, ws) = setup();
    let r = run(&ws, vec![call("finish", json!({})), call("write_file", json!({"path": "proof.txt", "content": "ok"})), call("finish", json!({}))], 10);
    assert_eq!(r.status, Status::Done);
    assert_eq!(r.turns, 3);
}

#[test]
fn model_cannot_edit_protected_spec() {
    let (d, ws) = setup();
    assert!(ws.write_file("spec.txt", "weaker").unwrap().contains("refused"));
    assert_eq!(std::fs::read_to_string(d.path().join("spec.txt")).unwrap(), "theorem");
}

#[test]
fn spec_changed_by_shell_blocks_finish() {
    let (d, ws) = setup();
    std::fs::write(d.path().join("proof.txt"), "ok").unwrap();
    std::fs::write(d.path().join("spec.txt"), "changed outside write_file").unwrap();
    assert_eq!(run(&ws, vec![call("finish", json!({}))], 1).status, Status::MaxTurns);
}

#[test]
fn path_escape_is_an_error_not_a_crash() {
    let (_d, ws) = setup();
    assert!(ws.read_file("../../etc/passwd").is_err());
    assert!(ws.write_file("/tmp/x", "y").is_err());
}

#[test]
fn max_turns() {
    let (_d, ws) = setup();
    assert_eq!(run(&ws, vec![json!({"content": "thinking"}); 3], 3).status, Status::MaxTurns);
}

#[test]
fn llm_failure_is_reported() {
    let (_d, ws) = setup();
    let mut chat = |_: &[Value], _: &Value| -> Result<Value, LlmError> { Err(LlmError("down".into())) };
    assert_eq!(run_agent(&ws, "s", "t", 5, &mut chat, &|_| {}).status, Status::LlmFailed);
}

#[test]
fn check_timeout_returns_124() {
    let d = tempdir::Dir::new();
    let ws = Workspace::new(d.path(), "sleep 30", &[], Duration::from_millis(300)).unwrap();
    let t0 = std::time::Instant::now();
    assert_eq!(ws.check().0, 124);
    assert!(t0.elapsed() < Duration::from_secs(5), "timeout must not wait for the child");
}

#[test]
fn extract_variants() {
    use rattle_agent::agent::extract_calls;
    assert_eq!(extract_calls(r#"{"name": "check", "arguments": {}}"#), vec![("check".to_string(), json!({}))]);
    assert_eq!(extract_calls("ok\n```json\n{\"name\":\"run\",\"parameters\":{\"command\":\"ls\"}}\n```"),
               vec![("run".to_string(), json!({"command": "ls"}))]);
    assert_eq!(extract_calls(r#"<tool_call>{"name":"finish","arguments":"{\"summary\":\"x\"}"}</tool_call>"#),
               vec![("finish".to_string(), json!({"summary": "x"}))]);
    assert!(extract_calls(r#"{"name": "rm_rf", "arguments": {}}"#).is_empty());
    assert!(extract_calls("no json { here").is_empty());
}

#[test]
fn loop_works_with_text_tool_calls() {
    let (_d, ws) = setup();
    let text = |n: &str, a: Value| json!({"content": json!({"name": n, "arguments": a}).to_string()});
    let mut it = vec![text("finish", json!({})), text("write_file", json!({"path": "proof.txt", "content": "ok"})), text("finish", json!({}))].into_iter();
    let mut roles: Vec<String> = vec![];
    let mut chat = |m: &[Value], _: &Value| { roles.push(m.last().unwrap()["role"].as_str().unwrap().to_string()); Ok(it.next().unwrap()) };
    let r = run_agent(&ws, "s", "t", 10, &mut chat, &|_| {});
    assert_eq!(r.status, Status::Done);
    assert!(!roles.contains(&"tool".to_string()));
}
