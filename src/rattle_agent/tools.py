import hashlib, ntpath, os, pathlib, re, shlex, signal, stat, subprocess, threading, time

MAX_OUT = 8000                    # characters of command output handed back to the model
MAX_CAPTURE = 1024 * 1024         # bytes read from a command before it is killed
MAX_READ = 1024 * 1024            # largest file read_file will open
KILL_WAIT = 5.0                   # seconds to wait for a killed process and its output pipe
IS_WINDOWS = os.name == "nt"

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


def _digest(p) -> str:
    """sha256 of a regular file reached through p (symlinks followed at hash time), else <missing>."""
    try:
        if not stat.S_ISREG(os.stat(p).st_mode):
            return "<missing>"
        return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()
    except OSError:
        return "<missing>"


def _real(p) -> str:
    try:
        return os.path.realpath(p)
    except OSError:                                   # e.g. an untrusted mount point on PATH
        return os.path.abspath(p)


def _inside(path, root) -> bool:
    path, root = os.path.normcase(_real(path)), os.path.normcase(_real(root))
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def check_rel_path(rel) -> None:
    """Reject anything that is not a plain relative path, before any filesystem call touches it."""
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        raise ValueError("path must be a non-empty string")
    if rel[0] in "/\\" or ntpath.splitdrive(rel)[0] or re.match(r"[A-Za-z]:", rel):
        raise ValueError(f"absolute, drive-letter and UNC paths are not allowed: {rel}")
    if IS_WINDOWS and ":" in rel:
        raise ValueError(f"':' is not allowed in paths: {rel}")


def _split_first_token(cmd: str) -> tuple[str, str]:
    cmd = cmd.lstrip()
    quotes = '"' if IS_WINDOWS else "\"'"
    if cmd[:1] and cmd[0] in quotes:
        end = cmd.find(cmd[0], 1)
        if end < 0:
            raise ValueError(f"unbalanced quote in checker command: {cmd!r}")
        return cmd[1:end], cmd[end + 1:]
    m = re.match(r"(\S+)(.*)\Z", cmd, re.S)
    if not m:
        raise ValueError("empty checker command")
    return m.group(1), m.group(2)


def _executable(p: str) -> bool:
    return os.path.isfile(p) and (IS_WINDOWS or os.access(p, os.X_OK))


def resolve_executable(token: str, root, path_env: str | None = None) -> str:
    """Absolute path of the executable `token` names, searching PATH but never the workspace or the
    current directory. Raises ValueError if it is missing or only exists inside the workspace."""
    if not token or re.search(r"[;&|<>()$`%^=*?!]", token):
        raise ValueError(f"checker must start with a plain executable name or path, not {token!r}")
    exts = [""]
    if IS_WINDOWS and not os.path.splitext(token)[1]:
        exts = [e.lower() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    if os.sep in token or (os.altsep and os.altsep in token):
        base = token if os.path.isabs(token) else os.path.join(str(root), token)
        dirs, names = [os.path.dirname(base)], [os.path.basename(base)]
    else:
        dirs = (os.environ.get("PATH", "") if path_env is None else path_env).split(os.pathsep)
        names = [token]
    seen_inside = None
    for d in dirs:
        if not d or not os.path.isabs(d):
            continue                                   # '' and '.' mean the current directory
        for n in names:
            for e in exts:
                cand = os.path.join(d, n + e)
                if _executable(cand):
                    if _inside(cand, root):
                        seen_inside = cand
                        continue
                    return os.path.abspath(cand)
    if seen_inside:
        raise ValueError(f"checker executable {token!r} only resolves inside the workspace ({seen_inside}); "
                         "install it outside the workspace or give an absolute path to it")
    raise ValueError(f"checker executable {token!r} not found on PATH (the workspace is never searched)")


class _WinJob:
    """Windows job object that kills every process in it, including orphans, when terminated."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.c = ctypes
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.nt = ctypes.WinDLL("ntdll")
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.nt.NtResumeProcess.argtypes = [wintypes.HANDLE]

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ro", "wo", "oo", "rb", "wb", "ob")]

        class Ext(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.h = k.CreateJobObjectW(None, None)
        if not self.h:
            raise OSError("CreateJobObject failed")
        info = Ext()
        info.Basic.LimitFlags = 0x2000                 # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(self.h, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError("SetInformationJobObject failed")

    def attach_and_resume(self, proc) -> None:
        handle = int(proc._handle)
        if not self.k.AssignProcessToJobObject(self.h, handle):
            raise OSError("AssignProcessToJobObject failed")
        if self.nt.NtResumeProcess(handle) != 0:
            raise OSError("NtResumeProcess failed")

    def kill(self) -> None:
        self.k.TerminateJobObject(self.h, 1)

    def close(self) -> None:
        self.k.CloseHandle(self.h)


def _taskkill(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=KILL_WAIT)


class Workspace:
    def __init__(self, root, check_cmd: str, protect=(), timeout: float = 600, *, allow_run: bool = True,
                 env_drop=("RATTLE_AGENT_API_KEY",)):
        self.root = pathlib.Path(root).resolve()
        if not self.root.is_dir():
            raise ValueError(f"workdir is not a directory: {root}")
        self.timeout = timeout
        self.allow_run = allow_run
        self.env_drop = {n.upper() if IS_WINDOWS else n for n in env_drop if n}
        self.check_cmd = check_cmd
        token, rest = _split_first_token(check_cmd)
        exe = resolve_executable(token, self.root)
        self.check_cmd_resolved = (f'"{exe}"' if IS_WINDOWS else shlex.quote(exe)) + rest
        # Unresolved, normalised paths: hashing follows a symlink at hash time, so retargeting it changes the hash.
        self.protect: dict[str, str] = {}
        for rel in protect:
            lex = self._lexical(rel)
            self._contained(lex, rel)
            if not os.path.isfile(lex):
                raise ValueError(f"--protect needs an existing regular file: {rel}")
            self.protect[lex] = _digest(lex)

    @property
    def tool_schemas(self) -> list:
        return [t for t in TOOLS if self.allow_run or t["function"]["name"] != "run"]

    def _lexical(self, rel: str) -> str:
        check_rel_path(rel)
        lex = os.path.normpath(os.path.join(str(self.root), rel))
        if not _inside_lexically(lex, str(self.root)):
            raise ValueError(f"path escapes workspace: {rel}")
        return lex

    def _contained(self, lex: str, rel: str) -> pathlib.Path:
        p = pathlib.Path(lex).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"path escapes workspace: {rel}")
        return p

    def _safe(self, rel: str) -> pathlib.Path:
        return self._contained(self._lexical(rel), rel)

    def _is_protected(self, p: pathlib.Path) -> bool:
        for q in self.protect:
            try:
                if pathlib.Path(q).resolve() == p or (os.path.exists(q) and p.exists() and os.path.samefile(q, p)):
                    return True
            except OSError:
                continue
        return False

    def tampered(self) -> list[str]:
        return [os.path.relpath(p, self.root) for p, d in self.protect.items() if _digest(p) != d]

    def read_file(self, path: str) -> str:
        p = self._safe(path)
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        if not stat.S_ISREG(os.stat(p).st_mode):
            raise ValueError(f"not a regular file: {path}")
        fd = os.open(p, flags)                         # O_NONBLOCK: a FIFO swapped in meanwhile cannot hang us
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"not a regular file: {path}")
            if st.st_size > MAX_READ:
                raise ValueError(f"file too large ({st.st_size} bytes, limit {MAX_READ}): {path}")
            data = os.read(fd, MAX_READ + 1)
            while len(data) <= MAX_READ:
                more = os.read(fd, MAX_READ + 1 - len(data))
                if not more:
                    break
                data += more
        finally:
            os.close(fd)
        if len(data) > MAX_READ:
            raise ValueError(f"file too large (limit {MAX_READ}): {path}")
        return _clip(data.decode("utf-8", errors="replace"))

    def write_file(self, path: str, content: str) -> str:
        p = self._safe(path)
        if self._is_protected(p):
            return f"refused: {path} is a protected spec file and may not be changed"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
        return f"wrote {len(content)} chars to {path}"

    def _child_env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if (k.upper() if IS_WINDOWS else k) not in self.env_drop}
        pk = next((k for k in env if k.upper() == "PATH"), "PATH") if IS_WINDOWS else "PATH"
        # No relative or workspace entries on PATH: a planted program cannot shadow a real one.
        env[pk] = os.pathsep.join(d for d in env.get(pk, "").split(os.pathsep)
                                  if d and os.path.isabs(d) and not _inside(d, self.root))
        if IS_WINDOWS:
            env["NoDefaultCurrentDirectoryInExePath"] = "1"
        return env

    def _shell(self, cmd: str) -> tuple[int, str]:
        kw, job = {}, None
        if IS_WINDOWS:
            try:
                job = _WinJob()
                kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | 0x4   # CREATE_SUSPENDED
            except Exception:
                job = None                             # fall back to taskkill /T below
                kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        proc = subprocess.Popen(cmd, shell=True, cwd=self.root, env=self._child_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)

        def kill_all():
            try:
                if IS_WINDOWS:
                    if job:
                        job.kill()
                    else:
                        _taskkill(proc.pid)
                else:
                    os.killpg(proc.pid, signal.SIGKILL)   # the shell and everything it started
            except (ProcessLookupError, PermissionError, OSError, subprocess.SubprocessError):
                pass

        if job:
            try:
                job.attach_and_resume(proc)
            except Exception as e:
                kill_all(); proc.kill(); proc.wait(KILL_WAIT)
                job.close()
                return 125, f"cannot contain command: {e}"
        buf, state = bytearray(), {"over": False}

        def reader():
            try:
                while True:
                    chunk = proc.stdout.read1(65536)
                    if not chunk:
                        return
                    if len(buf) + len(chunk) > MAX_CAPTURE:
                        state["over"] = True
                        buf.extend(chunk[:max(0, MAX_CAPTURE - len(buf))])
                        return
                    buf.extend(chunk)
            except (OSError, ValueError):
                return

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        deadline, why = time.monotonic() + self.timeout, None
        try:
            while True:
                if self._exited(proc):
                    break
                if state["over"]:
                    why = f"output exceeded {MAX_CAPTURE} bytes; command killed"
                    break
                if time.monotonic() > deadline:
                    why = f"timed out after {self.timeout}s"
                    break
                t.join(0.01)
        finally:
            kill_all()                                 # after EVERY command: no background process survives
            if job:
                job.close()
            try:
                proc.wait(KILL_WAIT)
            except subprocess.TimeoutExpired:
                pass
            t.join(KILL_WAIT)
            if not t.is_alive():
                proc.stdout.close()
        text = bytes(buf).decode("utf-8", errors="replace")
        if state["over"] and why is None:
            why = f"output exceeded {MAX_CAPTURE} bytes; command killed"
        if why:
            return (124 if why.startswith("timed") else 125), why + ("\n" + _clip(text) if text and not why.startswith("timed") else "")
        return (proc.returncode if proc.returncode is not None else -1), _clip(text)

    @staticmethod
    def _exited(proc) -> bool:
        """True once the shell has exited. On POSIX it is NOT reaped yet, so its pid (the process group id)
        cannot be recycled before we kill the group."""
        if IS_WINDOWS:
            return proc.poll() is not None
        return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None

    def run(self, command: str) -> str:
        if not self.allow_run:
            raise ValueError("the run tool is disabled in this session")
        rc, out = self._shell(command)
        return f"exit {rc}\n{out}"

    def check(self) -> tuple[int, str]:
        return self._shell(self.check_cmd_resolved)


def _inside_lexically(path: str, root: str) -> bool:
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)
