use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::io::Read;
use std::sync::{mpsc, Arc, Mutex};
use std::path::{Component, Path, PathBuf};
#[cfg(unix)]
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const MAX_OUT: usize = 8000;
/// How long to wait for the output readers once the child has exited or been killed. A background
/// process that inherited the pipes keeps them open; after this we give up and use what was read.
const READER_GRACE: Duration = Duration::from_secs(2);

pub fn tool_schemas() -> Value {
    let f = |name: &str, desc: &str, props: Value, req: Value| {
        json!({"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": req}}})
    };
    json!([
        f("read_file", "Read a text file inside the workspace.", json!({"path": {"type": "string"}}), json!(["path"])),
        f("write_file", "Create or overwrite a text file inside the workspace.",
          json!({"path": {"type": "string"}, "content": {"type": "string"}}), json!(["path", "content"])),
        f("run", "Run a shell command in the workspace (grep, ls, build tools).", json!({"command": {"type": "string"}}), json!(["command"])),
        f("check", "Run the project's checker. Exit 0 means accepted.", json!({}), json!([])),
        f("finish", "Declare the task done. Only accepted if the checker passes.", json!({"summary": {"type": "string"}}), json!([])),
    ])
}

fn clip(s: String) -> String {
    if s.len() <= MAX_OUT {
        return s;
    }
    let cut = |i: usize, up: bool| {
        let mut i = i;
        while !s.is_char_boundary(i) {
            if up { i += 1 } else { i -= 1 }
        }
        i
    };
    format!("{}\n...[clipped]...\n{}", &s[..cut(MAX_OUT / 2, false)], &s[cut(s.len() - MAX_OUT / 2, true)..])
}

fn digest(p: &Path) -> String {
    match std::fs::read(p) {
        Ok(b) => Sha256::digest(&b).iter().map(|x| format!("{x:02x}")).collect(),
        Err(_) => "<missing>".into(),
    }
}

struct Reader {
    buf: Arc<Mutex<Vec<u8>>>,
    done: mpsc::Receiver<()>,
}

impl Reader {
    /// Wait up to `grace` for end-of-file, then return whatever has been read so far.
    fn wait(&self, grace: Duration) -> Vec<u8> {
        let _ = self.done.recv_timeout(grace);
        self.buf.lock().map(|b| b.clone()).unwrap_or_default()
    }
}

fn spawn_reader<R: Read + Send + 'static>(mut r: R) -> Reader {
    let buf = Arc::new(Mutex::new(Vec::new()));
    let (tx, done) = mpsc::channel();
    let b = Arc::clone(&buf);
    std::thread::spawn(move || {
        let mut chunk = [0u8; 8192];
        loop {
            match r.read(&mut chunk) {
                Ok(0) | Err(_) => break,
                Ok(n) => { if let Ok(mut g) = b.lock() { g.extend_from_slice(&chunk[..n]); } }
            }
        }
        let _ = tx.send(());
    });
    Reader { buf, done }
}

pub struct Workspace {
    root: PathBuf,
    check_cmd: String,
    timeout: Duration,
    protect: Vec<(PathBuf, String)>,
}

impl Workspace {
    pub fn new(root: &Path, check_cmd: &str, protect: &[String], timeout: Duration) -> std::io::Result<Self> {
        let root = root.canonicalize()?;
        let mut ws = Workspace { root, check_cmd: check_cmd.into(), timeout, protect: vec![] };
        for p in protect {
            let path = ws.safe(p).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidInput, e))?;
            let d = digest(&path);
            ws.protect.push((path, d));
        }
        Ok(ws)
    }

    fn safe(&self, rel: &str) -> Result<PathBuf, String> {
        let mut out = self.root.clone();
        for c in Path::new(rel).components() {
            match c {
                Component::Normal(x) => out.push(x),
                Component::CurDir => {}
                _ => return Err(format!("path escapes workspace: {rel}")),
            }
        }
        // Canonicalize the deepest ancestor that exists (following symlinks), re-append the not-yet-existing
        // tail, then check containment. A dangling symlink counts as existing and cannot be resolved: refuse.
        let mut base = out.clone();
        let mut tail: Vec<std::ffi::OsString> = Vec::new();
        while base.symlink_metadata().is_err() {
            match (base.file_name().map(|n| n.to_os_string()), base.parent().map(|p| p.to_path_buf())) {
                (Some(n), Some(p)) => { tail.push(n); base = p; }
                _ => return Err(format!("path escapes workspace: {rel}")),
            }
        }
        let mut real = base.canonicalize().map_err(|_| format!("path escapes workspace: {rel}"))?;
        for n in tail.iter().rev() {
            real.push(n);
        }
        if !real.starts_with(&self.root) {
            return Err(format!("path escapes workspace: {rel}"));
        }
        Ok(out)
    }

    pub fn tampered(&self) -> Vec<String> {
        self.protect.iter().filter(|(p, d)| &digest(p) != d)
            .map(|(p, _)| p.strip_prefix(&self.root).unwrap_or(p).display().to_string()).collect()
    }

    pub fn read_file(&self, path: &str) -> Result<String, String> {
        let p = self.safe(path)?;
        std::fs::read(&p).map(|b| clip(String::from_utf8_lossy(&b).into_owned())).map_err(|e| e.to_string())
    }

    pub fn write_file(&self, path: &str, content: &str) -> Result<String, String> {
        let p = self.safe(path)?;
        if self.protect.iter().any(|(q, _)| q == &p) {
            return Ok(format!("refused: {path} is a protected spec file and may not be changed"));
        }
        if let Some(d) = p.parent() {
            std::fs::create_dir_all(d).map_err(|e| e.to_string())?;
        }
        std::fs::write(&p, content).map_err(|e| e.to_string())?;
        Ok(format!("wrote {} chars to {path}", content.chars().count()))
    }

    fn shell(&self, cmd: &str) -> (i32, String) {
        let mut c = if cfg!(windows) { let mut c = Command::new("cmd"); c.args(["/C", cmd]); c } else { let mut c = Command::new("sh"); c.args(["-c", cmd]); c };
        #[cfg(unix)]
        c.process_group(0);
        let mut child = match c.current_dir(&self.root).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn() {
            Ok(ch) => ch,
            Err(e) => return (127, format!("cannot start command: {e}")),
        };
        let mut so = child.stdout.take().unwrap();
        let mut se = child.stderr.take().unwrap();
        let r1 = spawn_reader(so);
        let r2 = spawn_reader(se);
        let start = Instant::now();
        let code = loop {
            match child.try_wait() {
                Ok(Some(s)) => break s.code().unwrap_or(-1),
                Ok(None) if start.elapsed() > self.timeout => {
                    #[cfg(unix)]
                    let _ = Command::new("kill").args(["-KILL", &format!("-{}", child.id())]).status();
                    let _ = child.kill();
                    let _ = child.wait();
                    let _ = (r1.wait(READER_GRACE), r2.wait(READER_GRACE));
                    return (124, format!("timed out after {}s", self.timeout.as_secs_f32()));
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(e) => return (-1, e.to_string()),
            }
        };
        let mut out = String::from_utf8_lossy(&r1.wait(READER_GRACE)).into_owned();
        out.push_str(&String::from_utf8_lossy(&r2.wait(READER_GRACE)));
        (code, clip(out))
    }

    pub fn run(&self, command: &str) -> String {
        let (rc, out) = self.shell(command);
        format!("exit {rc}\n{out}")
    }

    pub fn check(&self) -> (i32, String) {
        self.shell(&self.check_cmd)
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    fn tmp(tag: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!("ra-tools-{}-{tag}", std::process::id()));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn new_file_under_symlinked_dir_that_leaves_workspace_is_refused() {
        let base = tmp("sym");
        let (root, outside) = (base.join("ws"), base.join("outside"));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::create_dir_all(&outside).unwrap();
        std::os::unix::fs::symlink(&outside, root.join("link")).unwrap();
        let ws = Workspace::new(&root, "true", &[], Duration::from_secs(5)).unwrap();
        assert!(ws.write_file("link/new/deep.txt", "x").is_err());
        assert!(!outside.join("new").exists());
        assert!(ws.write_file("fresh/dir/ok.txt", "x").is_ok());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn dangling_symlink_out_of_workspace_is_refused() {
        let base = tmp("dangle");
        let (root, outside) = (base.join("ws"), base.join("outside"));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::create_dir_all(&outside).unwrap();
        std::os::unix::fs::symlink(outside.join("not-yet"), root.join("dl")).unwrap();
        let ws = Workspace::new(&root, "true", &[], Duration::from_secs(5)).unwrap();
        assert!(ws.write_file("dl", "x").is_err());
        assert!(!outside.join("not-yet").exists());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn background_process_holding_the_pipe_cannot_hang_the_agent() {
        let root = tmp("bg");
        let ws = Workspace::new(&root, "true", &[], Duration::from_secs(30)).unwrap();
        let t0 = Instant::now();
        let out = ws.run("sleep 20 & echo started");
        assert!(t0.elapsed() < Duration::from_secs(10), "run blocked on the background reader");
        assert!(out.contains("started"), "{out}");
        let _ = std::fs::remove_dir_all(&root);
    }
}
