"""Fencelet local worktree task manager. Run with Python 3.11 or later."""

import argparse
import base64
import collections
import contextlib
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

from codex_client import Client, find_codex, terminate_tree

ACTIVE = ("starting", "running", "waiting_approval")
TASK_NAMESPACE = "fencelet"
LEGACY_NAMESPACE = "agenthub"


def git(repository, *arguments, env=None, input_text=None, allowed=(0,)):
    result = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repository), *arguments],
                            input=input_text, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=env)
    if result.returncode not in allowed:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"Git exited {result.returncode}")
    return result


def process_token(process_id):
    if not process_id:
        return None
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, process_id)
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                          ctypes.byref(system), ctypes.byref(user)):
                return None
            return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        return Path(f"/proc/{process_id}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


class Store:
    def __init__(self, repository):
        top = Path(git(repository, "rev-parse", "--show-toplevel").stdout.strip()).resolve()
        common = Path(git(top, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
        self.root = common.parent if common.name == ".git" else top
        legacy = self.root / f".{LEGACY_NAMESPACE}"
        self.directory = self.root / f".{TASK_NAMESPACE}"
        if (legacy / "tasks.sqlite3").is_file():
            if (self.directory / "tasks.sqlite3").exists():
                raise RuntimeError("Both .fencelet and .agenthub contain task databases. Select one before continuing.")
            self.directory = legacy
        self.database = self.directory / "tasks.sqlite3"
        self.common = common
        if self.database.exists():
            with self.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
                if "thread_path" not in columns:
                    connection.execute("ALTER TABLE tasks ADD COLUMN thread_path TEXT")
                if "shared_node_modules" not in columns:
                    connection.execute("ALTER TABLE tasks ADD COLUMN shared_node_modules TEXT")
                connection.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")

    @contextlib.contextmanager
    def connect(self):
        if not self.database.exists():
            raise RuntimeError("Run init in this repository first")
        connection = sqlite3.connect(self.database, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        git(self.root, "rev-parse", "--verify", "HEAD^{commit}")
        self.directory.mkdir(exist_ok=True)
        # SQLite's transaction context alone leaves the database handle open on Windows.
        with contextlib.closing(sqlite3.connect(self.database, timeout=15)) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, prompt TEXT NOT NULL, branch TEXT NOT NULL,
                    base TEXT NOT NULL, worktree TEXT NOT NULL, status TEXT NOT NULL,
                    created REAL NOT NULL, started REAL, finished REAL, timeout REAL NOT NULL,
                    codex TEXT NOT NULL, worker_pid INTEGER, worker_token TEXT,
                    server_pid INTEGER, server_token TEXT, thread_id TEXT, thread_path TEXT, turn_id TEXT,
                    stop_requested INTEGER NOT NULL DEFAULT 0, exit_code INTEGER,
                    error TEXT, usage TEXT, reply TEXT
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    method TEXT NOT NULL, params TEXT NOT NULL, decision TEXT,
                    delivered INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(tasks)")}
            if "shared_node_modules" not in columns:
                connection.execute("ALTER TABLE tasks ADD COLUMN shared_node_modules TEXT")
        exclude = self.common / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        exclude_entry = f"/{self.directory.name}/"
        if exclude_entry not in existing.splitlines():
            with exclude.open("a", encoding="utf-8") as stream:
                stream.write(f"\n{exclude_entry}\n")
        return {"repository": str(self.root), "database": str(self.database)}

    def update(self, task_id, **fields):
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self.connect() as connection:
            connection.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", (*fields.values(), task_id))

    def get(self, task_id):
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise RuntimeError(f"Unknown task {task_id}")
        return dict(row)

    @contextlib.contextmanager
    def task_locks(self, task_ids):
        directory = self.directory / "locks"
        directory.mkdir(exist_ok=True)
        with contextlib.ExitStack() as stack:
            for task_id in sorted(set(task_ids)):
                self.get(task_id)
                stream = stack.enter_context((directory / f"{task_id}.lock").open("a+b"))
                if os.fstat(stream.fileno()).st_size == 0:
                    stream.write(b"\0")
                    stream.flush()
                if os.name == "nt":
                    import msvcrt
                    acquire = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    release = lambda stream=stream: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    acquire = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    release = lambda stream=stream: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                deadline = time.monotonic() + 15
                while True:
                    stream.seek(0)
                    try:
                        acquire()
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise RuntimeError(f"Task {task_id} is busy with another lifecycle operation")
                        time.sleep(0.05)
                stack.callback(release)
            yield

    @contextlib.contextmanager
    def review(self, task_ids):
        # Per-task locks leave other workers free to persist events during a large review.
        with self.task_locks(task_ids):
            rows = [self.get(task_id) for task_id in task_ids]
            for row in rows:
                if row["status"] in ACTIVE or row["status"] == "creating":
                    raise RuntimeError(f"Task {row['id']} is active; inspect after it stops")
                if row["server_token"] and process_token(row["server_pid"]) == row["server_token"]:
                    raise RuntimeError(f"Task {row['id']} still has a live app-server; use stop first")
            yield rows

    def reconcile(self):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("SELECT * FROM tasks WHERE status IN ('creating','starting','running','waiting_approval')").fetchall()
            for row in rows:
                if row["worker_pid"] is None and time.time() - (row["started"] or row["created"]) < 15:
                    continue
                if row["worker_token"] and process_token(row["worker_pid"]) == row["worker_token"]:
                    continue
                if row["status"] == "creating":
                    available = Path(row["worktree"]).is_dir()
                    connection.execute("UPDATE tasks SET status=?,error=? WHERE id=?",
                                       ("ready" if available else "failed",
                                        "Task creation was interrupted; inspect its worktree before running", row["id"]))
                    continue
                connection.execute("UPDATE tasks SET status='lost', finished=?, error=? WHERE id=?",
                                   (time.time(), "Worker exited unexpectedly; worktree and logs retained", row["id"]))
                connection.execute("UPDATE approvals SET decision='decline', delivered=1 WHERE task_id=? AND delivered=0", (row["id"],))

    def tasks(self):
        self.reconcile()
        with self.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM tasks ORDER BY created")]

    def approvals(self, task_id=None):
        with self.connect() as connection:
            query = "SELECT * FROM approvals WHERE decision IS NULL AND delivered=0"
            arguments = ()
            if task_id:
                query += " AND task_id=?"
                arguments = (task_id,)
            return [dict(row) for row in connection.execute(query, arguments)]


def create_task(store, args):
    task_id = uuid.uuid4().hex[:12]
    branch = f"codex/{TASK_NAMESPACE}-{task_id}"
    base = git(store.root, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").stdout.strip()
    worktree = Path.home() / ".codex" / "worktrees" / f"{TASK_NAMESPACE}-{task_id}" / store.root.name
    with store.connect() as connection:
        setting = connection.execute("SELECT value FROM settings WHERE name='shared_node_modules'").fetchone()
        connection.execute("""INSERT INTO tasks
            (id,prompt,branch,base,worktree,status,created,timeout,codex,worker_pid,worker_token,shared_node_modules)
            VALUES (?,?,?,?,?,'creating',?,?,?,?,?,?)""",
                           (task_id, args.task, branch, base, str(worktree), time.time(), args.timeout,
                            find_codex(args.codex), os.getpid(), process_token(os.getpid()),
                            setting[0] if setting else None))
    try:
        worktree.parent.mkdir(parents=True, exist_ok=True)
        git(store.root, "worktree", "add", "-b", branch, str(worktree), base)
        store.update(task_id, status="ready")
    except BaseException as error:
        store.update(task_id, status="failed", error=str(error), finished=time.time())
        raise
    return task_id


def shared_dependency_path(store, value):
    relative = Path(value)
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise RuntimeError("Shared dependency directory must be a path inside the repository")
    source = store.root / relative
    if not source.resolve().is_relative_to(store.root.resolve()):
        raise RuntimeError("Shared dependency directory must stay inside the repository")
    if not (source / "package.json").is_file() or not (source / "node_modules").is_dir():
        raise RuntimeError(f"Expected package.json and node_modules in {source}")
    return relative


def prepare_node_modules(store, row):
    value = row["shared_node_modules"]
    if value is None:
        return None
    relative = shared_dependency_path(store, value)
    worktree = Path(row["worktree"])
    source = store.root / relative / "node_modules"
    destination = worktree / relative / "node_modules"
    for parent in [Path('.'), *[Path(*relative.parts[:index]) for index in range(1, len(relative.parts) + 1)]]:
        for name in ("package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "pnpm-workspace.yaml"):
            original, task_file = store.root / parent / name, worktree / parent / name
            if original.is_file() != task_file.is_file() or (original.is_file() and original.read_bytes() != task_file.read_bytes()):
                raise RuntimeError(f"Cannot share dependencies because {parent / name} differs from the task base")
    if not destination.parent.is_dir():
        raise RuntimeError(f"Dependency package directory is missing from task: {destination.parent}")
    if not destination.parent.resolve().is_relative_to(worktree.resolve()):
        raise RuntimeError("Dependency package directory resolves outside the task worktree")
    # Git treats a POSIX symlink as a file, even if its target is a directory.
    # Check the link name itself before creating it and when resuming a task.
    ignore_path = destination.relative_to(worktree).as_posix()
    if os.name == "nt":
        ignore_path += "/"
    ignored = git(worktree, "check-ignore", "-q", "--", ignore_path, allowed=(0, 1))
    if ignored.returncode != 0:
        raise RuntimeError(f"Git must ignore {ignore_path}. Use a node_modules pattern without a trailing slash for symlinks.")
    if os.path.lexists(destination):
        attributes = getattr(os.lstat(destination), "st_file_attributes", 0)
        is_link = destination.is_symlink() or bool(attributes & 0x400)
        if not is_link or not destination.samefile(source):
            raise RuntimeError(f"Dependency destination already exists: {destination}")
    elif os.name == "nt":
        script = "New-Item -ItemType Junction -Path $env:FENCELET_LINK -Target $env:FENCELET_TARGET -ErrorAction Stop | Out-Null"
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        environment = dict(os.environ, FENCELET_LINK=str(destination), FENCELET_TARGET=str(source))
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError(f"Unable to create dependency junction: {result.stderr.strip()}")
    else:
        destination.symlink_to(source, target_is_directory=True)
    return {"path": str(destination), "source": str(source), "shared": True}


def launch(store, task_id):
    store.reconcile()
    with store.task_locks([task_id]), store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None or row["status"] not in ("ready", "failed", "lost", "cancelled", "timed_out"):
            raise RuntimeError("Task must be ready, failed, lost, cancelled, or timed_out")
        if row["server_token"] and process_token(row["server_pid"]) == row["server_token"]:
            raise RuntimeError("Previous app-server is still alive; use stop before resume")
        if not Path(row["worktree"]).is_dir():
            raise RuntimeError("Task worktree is missing")
        worktree_root = git(row["worktree"], "rev-parse", "--show-toplevel").stdout.strip()
        branch = git(row["worktree"], "symbolic-ref", "--short", "HEAD").stdout.strip()
        if not Path(worktree_root).samefile(row["worktree"]) or branch != row["branch"]:
            raise RuntimeError("Task worktree registration or branch changed; inspect before resuming")
        dependency = prepare_node_modules(store, row)
        connection.execute("""UPDATE tasks SET status='starting', started=?, finished=NULL,
            worker_pid=NULL, worker_token=NULL, stop_requested=0, error=NULL, exit_code=NULL,
            turn_id=NULL, reply=NULL WHERE id=?""",
                           (time.time(), task_id))
        output = store.directory / "tasks" / task_id
        output.mkdir(parents=True, exist_ok=True)
        with (output / "worker.log").open("a", encoding="utf-8") as log:
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            worker = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                       "--repo", str(store.root), "_worker", task_id],
                                      stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                      creationflags=flags, start_new_session=os.name != "nt")
        connection.execute("UPDATE tasks SET worker_pid=?,worker_token=? WHERE id=?",
                           (worker.pid, process_token(worker.pid), task_id))
    result = public_task(store.get(task_id))
    result["dependency"] = dependency
    return result


def public_task(row):
    result = {key: row[key] for key in ("id", "prompt", "status", "branch", "base", "worktree",
                                       "exit_code", "error", "thread_id", "reply")}
    result["elapsed_seconds"] = round(max(0, (row["finished"] or time.time()) - (row["started"] or row["created"])), 1)
    result["usage"] = json.loads(row["usage"]) if row["usage"] else None
    result["thread_path"] = row["thread_path"]
    result["shared_node_modules"] = row["shared_node_modules"]
    return result


def resume_parameters(row, output):
    path = row["thread_path"]
    # Older task records retained this field only in the protocol log.
    log = output / "events.jsonl"
    if not path and log.exists():
        with log.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    thread = json.loads(line).get("message", {}).get("result", {}).get("thread", {})
                except json.JSONDecodeError:
                    continue
                if thread.get("path") and Path(thread.get("cwd", "")).samefile(row["worktree"]):
                    path = thread["path"]
                    break
    if not path and row["thread_id"] == str(uuid.UUID(int=0)):
        raise RuntimeError("Session identifier is ambiguous and its rollout path is unavailable")
    parameters = {"threadId": row["thread_id"], "cwd": row["worktree"],
                  "sandbox": "workspace-write", "approvalPolicy": "on-request"}
    if path:
        parameters["path"] = path
    return parameters


def run_worker(store, task_id):
    with store.connect() as connection:
        changed = connection.execute("""UPDATE tasks SET worker_pid=?,worker_token=?,status='running'
            WHERE id=? AND status='starting' AND worker_pid=?""",
                                     (os.getpid(), process_token(os.getpid()), task_id, os.getpid())).rowcount
        if changed != 1:
            raise RuntimeError("Worker no longer owns the task launch")
    row = store.get(task_id)
    output = store.directory / "tasks" / task_id
    client = None
    result_status, exit_code, error_text = "failed", 1, None
    pending = {}

    def on_event(message):
        params = message.get("params", {})
        method = message.get("method")
        if method == "thread/tokenUsage/updated":
            store.update(task_id, usage=json.dumps(params["tokenUsage"]))
        if method == "item/completed" and params.get("item", {}).get("type") == "agentMessage":
            item = params["item"]
            if item.get("phase") == "final_answer":
                store.update(task_id, reply=item.get("text", ""))

    def on_approval(transport, message):
        if message["method"] not in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            transport.send({"id": message["id"], "error": {"code": -32601, "message": "Unsupported client request"}})
            return
        approval_id = uuid.uuid4().hex[:12]
        with store.connect() as connection:
            connection.execute("INSERT INTO approvals (id,task_id,request_id,method,params,created) VALUES (?,?,?,?,?,?)",
                               (approval_id, task_id, json.dumps(message["id"]), message["method"],
                                json.dumps(message.get("params", {})), time.time()))
        pending[approval_id] = message["id"]
        store.update(task_id, status="waiting_approval")

    try:
        client = Client(row["codex"], row["worktree"], output, on_event, on_approval)
        store.update(task_id, server_pid=client.process.pid, server_token=process_token(client.process.pid))
        if row["thread_id"]:
            parameters = resume_parameters(row, output)
            thread = client.call("thread/resume", parameters)
            expected_path = parameters.get("path")
            actual_path = thread["thread"].get("path")
            if expected_path and (not actual_path or not Path(actual_path).samefile(expected_path)):
                raise RuntimeError("Resumed session rollout path does not match this task")
        else:
            thread = client.call("thread/start", {"cwd": row["worktree"], "sandbox": "workspace-write",
                                                   "approvalPolicy": "on-request", "ephemeral": False})
        thread_id = thread["thread"]["id"]
        if not Path(thread["thread"]["cwd"]).samefile(row["worktree"]):
            raise RuntimeError("Session working directory does not match this task")
        store.update(task_id, thread_id=thread_id, thread_path=thread["thread"].get("path"))
        turn = client.call("turn/start", {"threadId": thread_id, "input": [{"type": "text", "text": ("Continue the task after interruption. Inspect current files before making further changes. Original task: " if row["thread_id"] else "") + row["prompt"]}]})
        turn_id = turn["turn"]["id"]
        store.update(task_id, turn_id=turn_id)
        deadline = time.monotonic() + row["timeout"]
        interrupt_at = None
        interrupted_for = None
        started = False
        completed = None
        cursor = 0
        while completed is None:
            for message in client.observed[cursor:]:
                params = message.get("params", {})
                if message.get("method") == "turn/started" and params.get("turn", {}).get("id") == turn_id:
                    started = True
                if message.get("method") == "turn/completed" and params.get("turn", {}).get("id") == turn_id:
                    completed = params["turn"]
            cursor = len(client.observed)
            if completed:
                break
            with store.connect() as connection:
                decisions = connection.execute("SELECT * FROM approvals WHERE task_id=? AND decision IS NOT NULL AND delivered=0", (task_id,)).fetchall()
                stop_requested = connection.execute("SELECT stop_requested FROM tasks WHERE id=?", (task_id,)).fetchone()[0]
            for decision in decisions:
                if decision["id"] in pending:
                    client.send({"id": pending.pop(decision["id"]), "result": {"decision": decision["decision"]}})
                    with store.connect() as connection:
                        connection.execute("UPDATE approvals SET delivered=1 WHERE id=?", (decision["id"],))
            if not pending and store.get(task_id)["status"] == "waiting_approval":
                store.update(task_id, status="running")
            if interrupt_at is None and (stop_requested or time.monotonic() >= deadline):
                interrupted_for = "cancelled" if stop_requested else "timed_out"
                interrupt_at = time.monotonic()
                if started:
                    try:
                        client.call("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=8)
                    except (RuntimeError, TimeoutError) as error:
                        error_text = f"Interrupt request failed: {error}"
            if interrupt_at and time.monotonic() - interrupt_at > 8:
                terminate_tree(client.process.pid)
                result_status, exit_code = interrupted_for, 1
                error_text = "Interrupt grace period exceeded; terminated app-server process tree"
                break
            try:
                client.receive(time.monotonic() + 0.25)
            except TimeoutError:
                continue
        if completed:
            result_status = interrupted_for or completed["status"]
            if result_status == "interrupted":
                result_status = "cancelled"
            exit_code = 0 if result_status == "completed" else 1
            if completed.get("error"):
                error_text = json.dumps(completed["error"], ensure_ascii=False)
    except BaseException as error:
        error_text = str(error)
    finally:
        if client:
            try:
                client.close()
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                error_text = f"{error_text or ''} Cleanup failed: {error}".strip()
                result_status, exit_code = "failed", 1
        store.update(task_id, status=result_status, exit_code=exit_code, error=error_text, finished=time.time())
        with store.connect() as connection:
            connection.execute("UPDATE approvals SET decision=COALESCE(decision,'decline'),delivered=1 WHERE task_id=? AND delivered=0", (task_id,))
    return exit_code


def snapshot(store, row):
    worktree = Path(row["worktree"])
    if not worktree.is_dir():
        raise RuntimeError(f"Task worktree is missing: {worktree}")
    common = git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    branch = git(worktree, "symbolic-ref", "--short", "HEAD").stdout.strip()
    if not Path(common).samefile(store.common) or branch != row["branch"]:
        raise RuntimeError(f"Task {row['id']} repository or branch changed. Inspect it before review.")
    environment = os.environ.copy()
    with tempfile.TemporaryDirectory(prefix="snapshot-", dir=store.directory) as temporary:
        environment["GIT_INDEX_FILE"] = str(Path(temporary) / "index")
        git(worktree, "read-tree", "HEAD", env=environment)
        git(worktree, "add", "-A", env=environment)
        tree = git(worktree, "write-tree", env=environment).stdout.strip()
    environment.update({"GIT_AUTHOR_NAME": "Fencelet", "GIT_AUTHOR_EMAIL": "fencelet@localhost",
                        "GIT_COMMITTER_NAME": "Fencelet", "GIT_COMMITTER_EMAIL": "fencelet@localhost"})
    head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    commit = git(worktree, "commit-tree", tree, "-p", head, env=environment,
                 input_text=f"Fencelet review snapshot {row['id']}\n").stdout.strip()
    git(store.root, "update-ref", f"refs/{TASK_NAMESPACE}/snapshots/{row['id']}", commit)
    if store.directory.name == f".{LEGACY_NAMESPACE}":
        git(store.root, "update-ref", f"refs/{LEGACY_NAMESPACE}/snapshots/{row['id']}", commit)
    names = git(worktree, "diff", "--no-renames", "--name-only", "-z", row["base"], commit).stdout
    return commit, [name for name in names.split("\0") if name]


def show_task(store, task_id, include_diff=False):
    with store.review([task_id]) as rows:
        row = rows[0]
        commit, files = snapshot(store, row)
        result = public_task(row)
        result.update({"files": files, "snapshot": commit,
                       "stat": git(store.root, "diff", "--stat", row["base"], commit).stdout,
                       "approvals": store.approvals(task_id)})
        if include_diff:
            result["diff"] = git(store.root, "diff", "--no-ext-diff", row["base"], commit).stdout
    return result


def merge_check(store, task_ids, target, test_command=None, test_timeout=600, test_cwd="."):
    if not task_ids:
        raise RuntimeError("Provide at least one task for a merge check")
    if len(set(task_ids)) != len(task_ids):
        raise RuntimeError("Each task may appear only once in a merge check")
    with store.review(task_ids) as rows:
        return merge_snapshots(store, task_ids, rows, target, test_command, test_timeout, test_cwd)


def merge_snapshots(store, task_ids, rows, target, test_command=None, test_timeout=600, test_cwd="."):
    target_commit = git(store.root, "rev-parse", "--verify", "--end-of-options", f"{target}^{{commit}}").stdout.strip()
    entries = []
    owners = collections.defaultdict(list)
    for row in rows:
        task_id = row["id"]
        commit, files = snapshot(store, row)
        entries.append({"task": task_id, "status": row["status"], "snapshot": commit, "files": files})
        for name in files:
            owners[name].append(task_id)
    checks = []
    candidate = target_commit
    environment = os.environ.copy()
    environment.update({"GIT_AUTHOR_NAME": "Fencelet", "GIT_AUTHOR_EMAIL": "fencelet@localhost",
                        "GIT_COMMITTER_NAME": "Fencelet", "GIT_COMMITTER_EMAIL": "fencelet@localhost"})
    for entry in entries:
        tree, details = merge_pair(store, candidate, entry["snapshot"], environment)
        checks.append({"task": entry["task"], "clean": tree is not None, "details": details})
        if tree is None:
            break
        candidate = git(store.root, "commit-tree", tree, "-p", candidate, "-p", entry["snapshot"],
                        env=environment, input_text="Fencelet merge rehearsal\n").stdout.strip()
    clean = len(checks) == len(entries) and all(check["clean"] for check in checks)
    result = {"target": target_commit, "source_has_uncommitted_changes": bool(git(store.root, "status", "--porcelain").stdout),
              "tasks": entries, "modified_file_overlap": {name: ids for name, ids in owners.items() if len(ids) > 1},
              "merge_order": task_ids, "checks": checks, "clean": clean, "validation": None}
    # The tree identifies the checked content independently of snapshot timestamps.
    result["candidate_tree"] = tree if clean else None
    result["outcome"] = "merge_only" if clean else "conflict"
    if clean and test_command:
        if len({row["shared_node_modules"] for row in rows}) > 1:
            raise RuntimeError("Tasks use different shared dependency settings. Cannot select a shared environment.")
        candidate_row = dict(rows[0], worktree=None)
        result["validation"] = validate_merge_candidate(store, candidate, candidate_row,
                                                        test_command, test_timeout, test_cwd)
        validation = result["validation"]
        result["outcome"] = ("timed_out" if validation["timed_out"] else
                             "passed" if validation["passed"] else "failed")
    return result


def validate_merge_candidate(store, candidate, task_row, command, timeout, relative_cwd):
    with tempfile.TemporaryDirectory(prefix="validation-", dir=store.directory) as temporary:
        directory = Path(temporary).resolve()
        checkout = directory / "checkout"
        options = ("-c", f"core.hooksPath={directory / 'hooks'}", "-c", "submodule.recurse=false")
        git(store.root, *options, "worktree", "add", "--detach", str(checkout), candidate)
        try:
            if Path(relative_cwd).is_absolute() or Path(relative_cwd).drive:
                raise RuntimeError("Validation working directory must be inside the candidate worktree")
            working_directory = (checkout / relative_cwd).resolve()
            if not working_directory.is_relative_to(checkout) or not working_directory.is_dir():
                raise RuntimeError("Validation working directory must exist inside the candidate worktree")
            validation_row = dict(task_row, worktree=str(checkout))
            dependency = prepare_node_modules(store, validation_row)
            started = time.monotonic()
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            process = subprocess.Popen(command, cwd=working_directory, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                       errors="replace", creationflags=flags,
                                       start_new_session=os.name != "nt")
            try:
                output, _ = process.communicate(timeout=timeout)
                return {"command": command, "cwd": relative_cwd, "passed": process.returncode == 0,
                        "exit_code": process.returncode, "timed_out": False,
                        "elapsed_seconds": round(time.monotonic() - started, 1),
                        "shared_node_modules": dependency,
                        "output": output[-12000:]}
            except subprocess.TimeoutExpired:
                terminate_tree(process.pid)
                output, _ = process.communicate()
                return {"command": command, "cwd": relative_cwd, "passed": False, "exit_code": None,
                        "timed_out": True, "elapsed_seconds": round(time.monotonic() - started, 1),
                        "shared_node_modules": dependency, "output": output[-12000:]}
        finally:
            if checkout.resolve().parent != directory:
                raise RuntimeError("Temporary validation checkout path changed")
            detach_untracked_links(checkout)
            git(store.root, "worktree", "remove", "--force", str(checkout))


def merge_pair(store, candidate, incoming, environment):
    result = git(store.root, "merge-tree", "--write-tree", "--name-only", candidate, incoming, allowed=(0, 1, 129))
    if result.returncode != 129:
        return (result.stdout.splitlines()[0] if result.returncode == 0 else None), result.stdout
    # Git before 2.38 needs a disposable checkout for a real content merge.
    with tempfile.TemporaryDirectory(prefix="merge-", dir=store.directory) as temporary:
        directory = Path(temporary).resolve()
        checkout = directory / "checkout"
        options = ("-c", f"core.hooksPath={directory / 'hooks'}", "-c", "rerere.enabled=false",
                   "-c", "submodule.recurse=false")
        git(store.root, *options, "worktree", "add", "--detach", str(checkout), candidate)
        try:
            result = git(checkout, *options, "merge", "--no-commit", "--no-ff", "--no-edit",
                         "--no-autostash", incoming, env=environment, allowed=(0, 1))
            tree = git(checkout, "write-tree").stdout.strip() if result.returncode == 0 else None
            details = result.stdout + result.stderr
            return tree, details
        finally:
            if checkout.resolve().parent != directory:
                raise RuntimeError("Temporary merge checkout path changed")
            git(store.root, "worktree", "remove", "--force", str(checkout))


def stop_task(store, task_id):
    store.reconcile()
    with store.task_locks([task_id]), store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = store.get(task_id)
        if row["status"] in ACTIVE:
            connection.execute("UPDATE tasks SET stop_requested=1 WHERE id=?", (task_id,))
            return {"task": task_id, "stop_requested": True}
        if row["status"] == "lost":
            if row["server_token"] and process_token(row["server_pid"]) == row["server_token"]:
                terminate_tree(row["server_pid"])
                if process_token(row["server_pid"]) == row["server_token"]:
                    raise RuntimeError("App-server is still alive after termination")
            connection.execute("UPDATE tasks SET status='cancelled',finished=? WHERE id=?", (time.time(), task_id))
    return public_task(store.get(task_id))


def detach_directory_links(directory, root, tracked):
    # Old Git for Windows can recurse into junction targets during worktree removal.
    with os.scandir(directory) as entries:
        for entry in entries:
            relative = os.path.normcase(os.path.relpath(entry.path, root))
            attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            if entry.is_symlink() or attributes & 0x400:
                if relative in tracked:
                    continue
                if os.name == "nt" and attributes & 0x10:
                    os.rmdir(entry.path)
                elif entry.is_symlink():
                    os.unlink(entry.path)
                continue
            if entry.is_dir(follow_symlinks=False):
                detach_directory_links(entry.path, root, tracked)


def detach_untracked_links(path):
    tracked = {os.path.normcase(name.replace("/", os.sep)) for name in
               git(path, "ls-files", "-z").stdout.split("\0") if name}
    detach_directory_links(path, path, tracked)


def cleanup_task(store, task_id, discard):
    store.reconcile()
    with store.review([task_id]) as rows:
        row = rows[0]
        path = Path(row["worktree"]).resolve()
        expected_paths = {
            (Path.home() / ".codex" / "worktrees" / f"{namespace}-{task_id}" / store.root.name).resolve()
            for namespace in (TASK_NAMESPACE, LEGACY_NAMESPACE)
        }
        if path not in expected_paths:
            raise RuntimeError("Worktree path does not match the managed task path")
        if path.exists():
            branch = git(path, "symbolic-ref", "--short", "HEAD").stdout.strip()
            if branch != row["branch"]:
                raise RuntimeError("Worktree branch changed; inspect it manually")
            dirty = bool(git(path, "status", "--porcelain").stdout)
            if dirty and not discard:
                raise RuntimeError("Worktree has uncommitted changes; retain them or explicitly use --discard")
            detach_untracked_links(path)
            arguments = ["worktree", "remove"]
            if discard:
                arguments.append("--force")
            git(store.root, *arguments, str(path))
        store.update(task_id, status="cleaned", finished=row["finished"] or time.time())
    return {"task": task_id, "status": "cleaned", "branch": row["branch"]}


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init")
    initialize.add_argument("--share-node-modules", metavar="PACKAGE_DIR")
    initialize.add_argument("--clear-shared-node-modules", action="store_true")
    run = commands.add_parser("run")
    run.add_argument("--task", required=True)
    run.add_argument("--base", default="HEAD")
    run.add_argument("--timeout", type=float, default=600)
    run.add_argument("--codex")
    commands.add_parser("status")
    commands.add_parser("open").add_argument("task_id")
    show = commands.add_parser("show")
    show.add_argument("task_id")
    show.add_argument("--diff", action="store_true")
    check = commands.add_parser("check")
    check.add_argument("task_ids", nargs="+")
    check.add_argument("--target", default="HEAD")
    check.add_argument("--test-cwd", default=".")
    check.add_argument("--test", nargs=argparse.REMAINDER, metavar="COMMAND")
    check.add_argument("--test-timeout", type=float, default=600)
    for name in ("resume", "stop", "_worker"):
        commands.add_parser(name).add_argument("task_id")
    approve = commands.add_parser("approve")
    approve.add_argument("approval_id")
    approve.add_argument("--decision", choices=("accept", "decline"), required=True)
    cleanup = commands.add_parser("cleanup")
    cleanup.add_argument("task_id")
    cleanup.add_argument("--discard", action="store_true")
    args = parser.parse_args()
    try:
        store = Store(args.repo)
        if args.command == "_worker":
            return run_worker(store, args.task_id)
        exit_code = 0
        if args.command == "init":
            result = store.initialize()
            if args.share_node_modules is not None and args.clear_shared_node_modules:
                raise RuntimeError("Choose either --share-node-modules or --clear-shared-node-modules")
            with store.connect() as connection:
                if args.share_node_modules is not None:
                    relative = shared_dependency_path(store, args.share_node_modules)
                    connection.execute("INSERT OR REPLACE INTO settings (name,value) VALUES ('shared_node_modules',?)", (str(relative),))
                elif args.clear_shared_node_modules:
                    connection.execute("DELETE FROM settings WHERE name='shared_node_modules'")
                setting = connection.execute("SELECT value FROM settings WHERE name='shared_node_modules'").fetchone()
            result["shared_node_modules"] = setting[0] if setting else None
        elif args.command == "run":
            if not math.isfinite(args.timeout) or args.timeout <= 0:
                raise RuntimeError("Timeout must be finite and positive")
            if not args.task.strip():
                raise RuntimeError("Task description must contain text")
            task_id = create_task(store, args)
            try:
                result = launch(store, task_id)
            except (RuntimeError, OSError) as error:
                raise RuntimeError(f"Task {task_id} was created but could not start: {error}. Use resume after fixing the cause") from error
            result["source_has_uncommitted_changes"] = bool(git(store.root, "status", "--porcelain").stdout)
        elif args.command == "resume":
            result = launch(store, args.task_id)
        elif args.command == "status":
            result = {"tasks": [public_task(row) for row in store.tasks()], "pending_approvals": store.approvals()}
        elif args.command == "open":
            row = store.get(args.task_id)
            worktree = Path(row["worktree"])
            if not worktree.is_dir():
                raise RuntimeError("Task worktree is missing")
            if os.name != "nt":
                raise RuntimeError("Opening a task directory is currently supported on Windows")
            os.startfile(str(worktree))
            result = {"task": args.task_id, "opened": str(worktree)}
        elif args.command == "show":
            store.reconcile()
            result = show_task(store, args.task_id, args.diff)
        elif args.command == "check":
            store.reconcile()
            if not math.isfinite(args.test_timeout) or args.test_timeout <= 0:
                raise RuntimeError("Test timeout must be finite and positive")
            if args.test is not None and not args.test:
                raise RuntimeError("Provide a command after --test")
            result = merge_check(store, args.task_ids, args.target, args.test,
                                 args.test_timeout, args.test_cwd)
            validation_passed = result["validation"] is None or result["validation"]["passed"]
            exit_code = 0 if result["clean"] and validation_passed else 1
        elif args.command == "stop":
            result = stop_task(store, args.task_id)
        elif args.command == "cleanup":
            result = cleanup_task(store, args.task_id, args.discard)
        elif args.command == "approve":
            store.reconcile()
            with store.connect() as connection:
                changed = connection.execute("UPDATE approvals SET decision=? WHERE id=? AND decision IS NULL AND delivered=0",
                                             (args.decision, args.approval_id)).rowcount
                if changed != 1:
                    raise RuntimeError("Approval is unknown or has already been decided")
            result = {"approval": args.approval_id, "decision": args.decision}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return exit_code
    except (RuntimeError, OSError, sqlite3.Error, ValueError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
