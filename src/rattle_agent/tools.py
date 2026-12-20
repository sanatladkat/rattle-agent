import hashlib, os, pathlib, signal, subprocess

MAX_OUT = 8000

TOOLS = [
    {"type": "function", "function": {
        "name": "read_file", "description": "Read a text file inside the workspace.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file", "description": "Create or overwrite a text file inside the workspace.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                       "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "run", "description": "Run a shell command in the workspace (grep, ls, build tools).",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "check", "description": "Run the project's checker. Exit 0 means accepted.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "finish", "description": "Declare the task done. Only accepted if the checker passes.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}}}},
]


def _clip(s: str) -> str:
    return s if len(s) <= MAX_OUT else s[:MAX_OUT // 2] + "\n...[clipped]...\n" + s[-MAX_OUT // 2:]


def _digest(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "<missing>"


class Workspace:
    def __init__(self, root, check_cmd: str, protect=(), timeout: float = 600):
        self.root = pathlib.Path(root).resolve()
        self.check_cmd = check_cmd
        self.timeout = timeout
        self.protect = {self._safe(p): None for p in protect}
        for p in self.protect:
            self.protect[p] = _digest(p)

    def _safe(self, rel: str) -> pathlib.Path:
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"path escapes workspace: {rel}")
        return p

    def tampered(self) -> list[str]:
        return [str(p.relative_to(self.root)) for p, d in self.protect.items() if _digest(p) != d]

    def read_file(self, path: str) -> str:
        return _clip(self._safe(path).read_text(encoding="utf-8", errors="replace"))

    def write_file(self, path: str, content: str) -> str:
        p = self._safe(path)
        if p in self.protect:
            return f"refused: {path} is a protected spec file and may not be changed"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
        return f"wrote {len(content)} chars to {path}"

    def _shell(self, cmd: str) -> tuple[int, str]:
        posix = os.name == "posix"
        proc = subprocess.Popen(cmd, shell=True, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", start_new_session=posix)
        try:
            out, _ = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            if posix:
                os.killpg(proc.pid, signal.SIGKILL)  # the shell and everything it started
            else:  # Windows: kill the whole process tree
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            proc.communicate()
            return 124, f"timed out after {self.timeout}s"
        return proc.returncode, _clip(out or "")

    def run(self, command: str) -> str:
        rc, out = self._shell(command)
        return f"exit {rc}\n{out}"

    def check(self) -> tuple[int, str]:
        return self._shell(self.check_cmd)
