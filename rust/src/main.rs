use rattle_agent::{agent, llm, tools::Workspace};
use std::{env, path::PathBuf, process::exit, time::Duration};

const USAGE: &str = "usage: rattle-agent --workdir DIR --check CMD (--task TEXT | --task-file FILE) \
[--protect FILE]... [--model M] [--base-url URL] [--api-key-env VAR] [--prompt FILE] [--max-turns N] [--step-timeout SECS]";

fn session_note(check: &str, protect: &[String]) -> String {
    let mut s = format!("\n---\n## This session\n- The `check` tool runs this command in the workspace: `{check}`.\n\
- Use `check` to run the checker and read its output. `run` is only for grep, ls, cat and similar; the checker may not be installed where `run` executes.\n\
- Call `finish` only after `check` exits 0.\n");
    if !protect.is_empty() {
        let list: Vec<String> = protect.iter().map(|p| format!("`{p}`")).collect();
        s.push_str(&format!("- Files you must not edit (they hold the specification): {}\n", list.join(", ")));
    }
    s
}

fn main() {
    let mut a = env::args().skip(1);
    let (mut workdir, mut check, mut task, mut task_file) = (None, None, None, None);
    let mut protect = vec![];
    let mut model = env::var("RATTLE_AGENT_MODEL").unwrap_or_else(|_| "qwen2.5-coder:32b".into());
    let mut base = env::var("RATTLE_AGENT_BASE_URL").unwrap_or_else(|_| "http://localhost:11434/v1".into());
    let mut key_env = "RATTLE_AGENT_API_KEY".to_string();
    let mut prompt = "skills-cache/prompt/all.md".to_string();
    let (mut max_turns, mut step_timeout) = (40usize, 600f64);
    while let Some(flag) = a.next() {
        let mut val = || a.next().unwrap_or_else(|| { eprintln!("missing value for {flag}\n{USAGE}"); exit(2) });
        match flag.as_str() {
            "--workdir" => workdir = Some(val()),
            "--check" => check = Some(val()),
            "--task" => task = Some(val()),
            "--task-file" => task_file = Some(val()),
            "--protect" => protect.push(val()),
            "--model" => model = val(),
            "--base-url" => base = val(),
            "--api-key-env" => key_env = val(),
            "--prompt" => prompt = val(),
            "--max-turns" => max_turns = val().parse().unwrap_or(40),
            "--step-timeout" => step_timeout = val().parse().unwrap_or(600.0),
            _ => { eprintln!("unknown flag {flag}\n{USAGE}"); exit(2) }
        }
    }
    let (Some(workdir), Some(check)) = (workdir, check) else { eprintln!("{USAGE}"); exit(2) };
    let task = match (task, task_file) {
        (Some(t), None) => t,
        (None, Some(f)) => std::fs::read_to_string(&f).unwrap_or_else(|e| { eprintln!("{f}: {e}"); exit(2) }),
        _ => { eprintln!("give exactly one of --task / --task-file\n{USAGE}"); exit(2) }
    };
    let mut system = std::fs::read_to_string(&prompt).unwrap_or_else(|e| { eprintln!("{prompt}: {e} (run scripts/sync_skills.py first)"); exit(2) });
    system.push_str(&session_note(&check, &protect));
    let ws = Workspace::new(&PathBuf::from(&workdir), &check, &protect, Duration::from_secs_f64(step_timeout))
        .unwrap_or_else(|e| { eprintln!("workdir/protect: {e}"); exit(2) });
    let key = env::var(&key_env).unwrap_or_else(|_| "none".into());
    let mut chat = |m: &[serde_json::Value], t: &serde_json::Value| llm::chat(&base, &key, &model, m, t);
    let res = agent::run_agent(&ws, &system, &task, max_turns, &mut chat, &|s| eprintln!("{s}"));
    let rc = res.last_check_rc.map(|r| r.to_string()).unwrap_or_else(|| "none".into());
    println!("{} after {} turns; last checker exit: {rc}. {}", res.status.as_str(), res.turns, res.detail);
    exit(if res.status == agent::Status::Done { 0 } else { 1 });
}
