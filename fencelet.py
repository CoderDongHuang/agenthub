"""Fencelet local worktree task manager. Run with Python 3.11 or later."""

import argparse
import base64
import collections
import contextlib
import ctypes
from ctypes import wintypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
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
GENESIS_HASH = "0" * 64
POLICY_FILENAME = "fencelet.policy.json"
VALIDATION_ENV = frozenset("""
    PATH PATHEXT SYSTEMROOT WINDIR COMSPEC TEMP TMP TMPDIR HOME USERPROFILE
    HOMEDRIVE HOMEPATH LOCALAPPDATA APPDATA PROGRAMFILES PROGRAMFILES(X86)
    PROGRAMDATA SYSTEMDRIVE LANG LC_ALL LC_CTYPE TZ CI
""".split())


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def policy_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError(f"Duplicate policy field: {key}")
        result[key] = value
    return result


def load_policy(store):
    path = store.root / POLICY_FILENAME
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError(f"{POLICY_FILENAME} must be a regular file")
    if not path.exists():
        return None
    raw = path.read_bytes()
    try:
        policy = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=policy_fields)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Invalid {POLICY_FILENAME}: {error}") from error
    if not isinstance(policy, dict) or type(policy.get("version")) is not int or policy["version"] != 1:
        raise RuntimeError(f"{POLICY_FILENAME} must be a JSON object with version 1")
    unknown = set(policy) - {"version", "claims_required", "validation", "stop_at_reported_tokens"}
    if unknown:
        raise RuntimeError(f"Unsupported policy fields: {sorted(unknown)}")
    limit = policy.get("stop_at_reported_tokens")
    if "stop_at_reported_tokens" in policy and (type(limit) is not int or limit <= 0):
        raise RuntimeError("stop_at_reported_tokens must be a positive integer")
    validation = policy.get("validation")
    if "validation" in policy:
        if not isinstance(validation, dict):
            raise RuntimeError(f"{POLICY_FILENAME}.validation must be an object")
        unknown = set(validation) - {"command", "cwd", "timeout_seconds", "environment"}
        if unknown:
            raise RuntimeError(f"Unsupported validation fields: {sorted(unknown)}")
        command = validation.get("command")
        if not isinstance(command, list) or not command or any(
                not isinstance(part, str) or not part or "\0" in part for part in command):
            raise RuntimeError(f"{POLICY_FILENAME}.validation.command must be a non-empty string array")
        cwd = validation.get("cwd", ".")
        if (not isinstance(cwd, str) or not cwd or "\0" in cwd or Path(cwd).anchor
                or ".." in Path(cwd).parts):
            raise RuntimeError(f"{POLICY_FILENAME}.validation.cwd must be a relative directory")
        timeout = validation.get("timeout_seconds", 600)
        if type(timeout) not in (int, float) or not 0 < timeout <= sys.maxsize:
            raise RuntimeError(f"{POLICY_FILENAME}.validation.timeout_seconds must be positive")
        environment = validation.get("environment", "sanitized")
        if environment not in ("sanitized", "inherited"):
            raise RuntimeError(f"{POLICY_FILENAME}.validation.environment must be sanitized or inherited")
    claims_required = policy.get("claims_required", False)
    if not isinstance(claims_required, bool):
        raise RuntimeError(f"{POLICY_FILENAME}.claims_required must be boolean")
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(),
            "stop_at_reported_tokens": limit,
            "version": 1, "claims_required": claims_required,
            "validation": validation and {"command": list(validation["command"]),
                "cwd": validation.get("cwd", "."), "timeout_seconds": validation.get("timeout_seconds", 600),
                "environment": validation.get("environment", "sanitized")}}


def validation_environment(mode="sanitized"):
    if mode == "inherited":
        return dict(os.environ), "inherited", None
    environment = {name: value for name, value in os.environ.items() if name.upper() in VALIDATION_ENV}
    removed = sorted(set(os.environ) - set(environment))
    environment["FENCELET_VALIDATION_ENV"] = "sanitized"
    removed_hash = hashlib.sha256(canonical_json(removed).encode("utf-8")).hexdigest()
    return environment, "sanitized", removed_hash


def public_policy(policy):
    if policy is None:
        return None
    return {key: value for key, value in policy.items() if key not in ("path", "validation")}


def append_audit(connection, event_type, data):
    previous = connection.execute("SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
    seq = previous["seq"] + 1 if previous else 1
    event = {"seq": seq, "timestamp": time.time(), "type": event_type,
             "data": data, "previous_hash": previous["hash"] if previous else GENESIS_HASH}
    digest = hashlib.sha256(canonical_json(event).encode("utf-8")).hexdigest()
    connection.execute("INSERT INTO audit_events(seq,timestamp,type,data,previous_hash,hash) VALUES(?,?,?,?,?,?)",
                       (seq, event["timestamp"], event_type, canonical_json(data), event["previous_hash"], digest))
    return {**event, "hash": digest}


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
                self._ensure_record_tables(connection)

    @staticmethod
    def _ensure_record_tables(connection):
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS path_claims (
                task_id TEXT NOT NULL, path TEXT NOT NULL, created REAL NOT NULL,
                PRIMARY KEY(task_id,path)
            );
            CREATE INDEX IF NOT EXISTS path_claims_path ON path_claims(path);
            CREATE TABLE IF NOT EXISTS audit_events (
                seq INTEGER PRIMARY KEY, timestamp REAL NOT NULL, type TEXT NOT NULL,
                data TEXT NOT NULL, previous_hash TEXT NOT NULL, hash TEXT NOT NULL UNIQUE
            );
            CREATE TRIGGER IF NOT EXISTS audit_events_no_update
            BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
            BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
            CREATE TABLE IF NOT EXISTS reviews (
                id TEXT PRIMARY KEY, created REAL NOT NULL, report TEXT NOT NULL,
                report_hash TEXT, audit_seal_hash TEXT,
                decision TEXT, decided REAL, reason TEXT
            );
        """)
        review_columns = {row[1] for row in connection.execute("PRAGMA table_info(reviews)")}
        if "report_hash" not in review_columns:
            connection.execute("ALTER TABLE reviews ADD COLUMN report_hash TEXT")
        if "audit_seal_hash" not in review_columns:
            connection.execute("ALTER TABLE reviews ADD COLUMN audit_seal_hash TEXT")
        for review_id, report in connection.execute("SELECT id,report FROM reviews WHERE report_hash IS NULL").fetchall():
            connection.execute("UPDATE reviews SET report_hash=? WHERE id=?",
                               (hashlib.sha256(report.encode("utf-8")).hexdigest(), review_id))
        connection.executescript("""
            CREATE TRIGGER IF NOT EXISTS reviews_report_no_update
            BEFORE UPDATE OF id,created,report,report_hash,audit_seal_hash ON reviews
            BEGIN SELECT RAISE(ABORT, 'sealed review reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS reviews_no_delete
            BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT, 'review reports are retained'); END;
            CREATE TRIGGER IF NOT EXISTS reviews_decision_once
            BEFORE UPDATE OF decision,decided,reason ON reviews WHEN OLD.decision IS NOT NULL
            BEGIN SELECT RAISE(ABORT, 'review decision is final'); END;
        """)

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
            self._ensure_record_tables(connection)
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
            changed = connection.execute(f"UPDATE tasks SET {assignments} WHERE id = ?",
                                          (*fields.values(), task_id)).rowcount
            if changed and "audit_events" in {r["name"] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
                public = {name: fields[name] for name in ("status", "exit_code", "stop_requested", "branch", "base")
                          if name in fields}
                if public:
                    append_audit(connection, "task.updated", {"task_id": task_id, **public})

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
                    append_audit(connection, "task.reconciled_creation",
                                 {"task_id": row["id"], "status": "ready" if available else "failed"})
                    continue
                connection.execute("UPDATE tasks SET status='lost', finished=?, error=? WHERE id=?",
                                   (time.time(), "Worker exited unexpectedly; worktree and logs retained", row["id"]))
                declined = [approval["id"] for approval in connection.execute(
                    "SELECT id FROM approvals WHERE task_id=? AND delivered=0", (row["id"],))]
                connection.execute("UPDATE approvals SET decision='decline', delivered=1 WHERE task_id=? AND delivered=0", (row["id"],))
                append_audit(connection, "task.reconciled_lost",
                             {"task_id": row["id"], "auto_declined_approvals": declined})

    def tasks(self):
        self.reconcile()
        with self.connect() as connection:
            rows = [dict(row) for row in connection.execute("SELECT * FROM tasks ORDER BY created")]
        for row in rows:
            row["claimed_paths"] = self.claims(row["id"])
        return rows

    def approvals(self, task_id=None):
        with self.connect() as connection:
            query = "SELECT * FROM approvals WHERE decision IS NULL AND delivered=0"
            arguments = ()
            if task_id:
                query += " AND task_id=?"
                arguments = (task_id,)
            return [dict(row) for row in connection.execute(query, arguments)]

    def claims(self, task_id):
        with self.connect() as connection:
            return [row["path"] for row in connection.execute(
                "SELECT path FROM path_claims WHERE task_id=? ORDER BY path", (task_id,))]

    def audit_entries(self):
        with self.connect() as connection:
            return [{"seq": row["seq"], "timestamp": row["timestamp"], "type": row["type"],
                     "data": json.loads(row["data"]), "previous_hash": row["previous_hash"],
                     "hash": row["hash"]} for row in connection.execute(
                         "SELECT * FROM audit_events ORDER BY seq")]

    def save_review(self, report):
        review_id = uuid.uuid4().hex[:12]
        report["review_id"] = review_id
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            event = append_audit(connection, "review.created", {
                "review_id": review_id, "target": report["target"],
                "candidate_tree": report["candidate_tree"], "outcome": report["outcome"],
                "out_of_scope": report["out_of_scope"],
                "tasks": [{"id": task["task"], "snapshot": task["snapshot"]} for task in report["tasks"]]})
            report["audit_head"] = event["hash"]
            serialized = canonical_json(report)
            report_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            export_hash = hashlib.sha256(canonical_json(redact_review(report)).encode("utf-8")).hexdigest()
            sealed = append_audit(connection, "review.report_sealed", {
                "review_id": review_id, "report_hash": report_hash,
                "export_hash": export_hash, "created_event_hash": event["hash"]})
            connection.execute("""INSERT INTO reviews
                (id,created,report,report_hash,audit_seal_hash) VALUES(?,?,?,?,?)""",
                (review_id, time.time(), serialized, report_hash, sealed["hash"]))
        return report


def create_task(store, args):
    task_id = uuid.uuid4().hex[:12]
    branch = f"codex/{TASK_NAMESPACE}-{task_id}"
    base = git(store.root, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").stdout.strip()
    worktree = Path.home() / ".codex" / "worktrees" / f"{TASK_NAMESPACE}-{task_id}" / store.root.name
    claims = normalize_claims(store, getattr(args, "claim", None) or [])
    require_claims(load_policy(store), claims)
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for path in claims:
            holders = connection.execute("""SELECT c.task_id,c.path FROM path_claims c
                JOIN tasks t ON t.id=c.task_id WHERE t.status!='cleaned'""").fetchall()
            holders = [holder for holder in holders if claim_key(holder["path"]) == claim_key(path)]
            if holders:
                raise RuntimeError(f"Path {path} is already claimed by task {holders[0]['task_id']}; clean it up before retrying")
        setting = connection.execute("SELECT value FROM settings WHERE name='shared_node_modules'").fetchone()
        connection.execute("""INSERT INTO tasks
            (id,prompt,branch,base,worktree,status,created,timeout,codex,worker_pid,worker_token,shared_node_modules)
            VALUES (?,?,?,?,?,'creating',?,?,?,?,?,?)""",
                           (task_id, args.task, branch, base, str(worktree), time.time(), args.timeout,
                            find_codex(args.codex), os.getpid(), process_token(os.getpid()),
                            setting[0] if setting else None))
        connection.executemany("INSERT INTO path_claims(task_id,path,created) VALUES(?,?,?)",
                               [(task_id, path, time.time()) for path in claims])
        append_audit(connection, "task.created", {
            "task_id": task_id, "branch": branch, "base": base,
            "claimed_paths": claims, "task_hash": hashlib.sha256(args.task.encode("utf-8")).hexdigest()})
    try:
        worktree.parent.mkdir(parents=True, exist_ok=True)
        git(store.root, "worktree", "add", "-b", branch, str(worktree), base)
        store.update(task_id, status="ready")
    except BaseException as error:
        store.update(task_id, status="failed", error=str(error), finished=time.time())
        raise
    return task_id


def normalize_claims(store, claims):
    normalized = set()
    for value in claims:
        path = value.replace("\\", "/").strip()
        parts = path.split("/")
        if (not path or path.startswith("/") or (len(path) > 1 and path[1] == ":")
                or any(part in ("", ".", "..") for part in parts)
                or any(any(char in part for char in "*?[]") for part in parts)
                or "\0" in path):
            raise RuntimeError(f"Claim must be a literal repository-relative file path: {value}")
        normalized.add("/".join(parts))
    return sorted(normalized)


def claim_key(path):
    return path.casefold() if os.name == "nt" else path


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


def require_claims(policy, claims):
    if policy and policy["claims_required"] and not claims:
        raise RuntimeError("Repository policy requires at least one --claim before launch")


def unclaimed(files, claims):
    allowed = {claim_key(path) for path in claims}
    return sorted({name for name in files if name and allowed and claim_key(name) not in allowed})


def scope_changes(row, claims):
    if not claims:
        return []
    tracked = git(row["worktree"], "diff", "--no-renames", "--name-only", "-z", row["base"], "--").stdout
    new = git(row["worktree"], "ls-files", "-z", "--others", "--exclude-standard").stdout
    return unclaimed(tracked.split("\0") + new.split("\0"), claims)


def reported_total(usage):
    total = usage.get("total") if isinstance(usage, dict) else None
    value = total.get("totalTokens") if isinstance(total, dict) else None
    return value if type(value) is int and value >= 0 else None


def worker_limits(store, row):
    policy = load_policy(store) or {}
    claims = store.claims(row["id"])
    require_claims(policy, claims)
    if scope_changes(row, claims):
        raise RuntimeError("Correct out-of-scope changes before resuming")
    limit = policy.get("stop_at_reported_tokens")
    if limit and (row["usage"] or row["thread_id"]):
        total = reported_total(json.loads(row["usage"] or "null"))
        if total is None or total >= limit:
            raise RuntimeError("Reported token threshold reached or usage unavailable. Review policy before resuming.")
    return claims, limit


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
        worker_limits(store, row)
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
        append_audit(connection, "task.started", {"task_id": task_id, "worker_pid": worker.pid})
    result = public_task(store.get(task_id))
    result["claimed_paths"] = store.claims(task_id)
    result["dependency"] = dependency
    return result


def public_task(row):
    result = {key: row[key] for key in ("id", "prompt", "status", "branch", "base", "worktree",
                                       "exit_code", "error", "thread_id", "reply")}
    result["elapsed_seconds"] = round(max(0, (row["finished"] or time.time()) - (row["started"] or row["created"])), 1)
    result["usage"] = json.loads(row["usage"]) if row["usage"] else None
    result["thread_path"] = row["thread_path"]
    result["shared_node_modules"] = row["shared_node_modules"]
    if "claimed_paths" in row:
        result["claimed_paths"] = row["claimed_paths"]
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
        append_audit(connection, "task.worker_started", {"task_id": task_id, "worker_pid": os.getpid()})
    row = store.get(task_id)
    output = store.directory / "tasks" / task_id
    client = None
    result_status, exit_code, error_text = "failed", 1, None
    pending = {}
    violation = None
    usage_received = False

    def on_event(message):
        nonlocal violation, usage_received
        params = message.get("params", {})
        method = message.get("method")
        if method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            total = reported_total(usage)
            usage_received = total is not None
            store.update(task_id, usage=json.dumps(usage))
            if limit and (not usage_received or total >= limit):
                violation = {"cause": "reported_tokens", "limit": limit, "total": total}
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
            append_audit(connection, "approval.requested",
                         {"task_id": task_id, "approval_id": approval_id, "method": message["method"]})
        pending[approval_id] = message["id"]
        store.update(task_id, status="waiting_approval")

    try:
        claims, limit = worker_limits(store, row)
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
        if violation:
            raise RuntimeError("Reported usage prevents starting another turn")
        usage_received = False
        prompt = row["prompt"]
        if row["thread_id"]:
            prompt = "Continue the interrupted task. Inspect current files first. Original task: " + prompt
        if claims:
            prompt += "\nOnly edit these repository-relative files: " + canonical_json(claims)
        turn = client.call("turn/start", {"threadId": thread_id, "input": [{"type": "text", "text": prompt}]})
        turn_id = turn["turn"]["id"]
        store.update(task_id, turn_id=turn_id)
        deadline = time.monotonic() + row["timeout"]
        interrupt_at = None
        interrupted_for = None
        started = False
        completed = None
        cursor = 0
        next_scan = time.monotonic() + 1
        while completed is None:
            for message in client.observed[cursor:]:
                params = message.get("params", {})
                if message.get("method") == "turn/started" and params.get("turn", {}).get("id") == turn_id:
                    started = True
                if message.get("method") == "turn/completed" and params.get("turn", {}).get("id") == turn_id:
                    completed = params["turn"]
            cursor = len(client.observed)
            if claims and not violation and (completed or time.monotonic() >= next_scan):
                unexpected = scope_changes(row, claims)
                next_scan = time.monotonic() + 1
                if unexpected:
                    violation = {"cause": "out_of_scope", "paths": unexpected}
            if completed and limit and not usage_received and not violation and completed["status"] == "completed":
                violation = {"cause": "missing_token_usage", "limit": limit}
                store.update(task_id, usage=None)
            if violation and interrupt_at is None:
                interrupted_for = "failed"
                error_text = "Policy stopped task: " + canonical_json(violation)
                with store.connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    append_audit(connection, "task.policy_stop", {"task_id": task_id, **violation})
            if completed:
                break
            with store.connect() as connection:
                decisions = connection.execute("SELECT * FROM approvals WHERE task_id=? AND decision IS NOT NULL AND delivered=0", (task_id,)).fetchall()
                stop_requested = connection.execute("SELECT stop_requested FROM tasks WHERE id=?", (task_id,)).fetchone()[0]
            for decision in (decisions if not (stop_requested or violation or interrupt_at) else []):
                if decision["id"] in pending:
                    client.send({"id": pending.pop(decision["id"]), "result": {"decision": decision["decision"]}})
                    with store.connect() as connection:
                        connection.execute("UPDATE approvals SET delivered=1 WHERE id=?", (decision["id"],))
            if not pending and store.get(task_id)["status"] == "waiting_approval":
                store.update(task_id, status="running")
            if interrupt_at is None and (violation or stop_requested or time.monotonic() >= deadline):
                interrupted_for = interrupted_for or ("cancelled" if stop_requested else "timed_out")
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
            declined = [approval["id"] for approval in connection.execute(
                "SELECT id FROM approvals WHERE task_id=? AND delivered=0", (task_id,))]
            connection.execute("UPDATE approvals SET decision=COALESCE(decision,'decline'),delivered=1 WHERE task_id=? AND delivered=0", (task_id,))
            if declined:
                append_audit(connection, "approval.auto_declined",
                             {"task_id": task_id, "approval_ids": declined})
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
                       "approvals": store.approvals(task_id), "claimed_paths": store.claims(task_id)})
        if include_diff:
            result["diff"] = git(store.root, "diff", "--no-ext-diff", row["base"], commit).stdout
    return result


def merge_check(store, task_ids, target, test_command=None, test_timeout=None, test_cwd=None, policy_sha256=None):
    if not task_ids:
        raise RuntimeError("Provide at least one task for a merge check")
    if len(set(task_ids)) != len(task_ids):
        raise RuntimeError("Each task may appear only once in a merge check")
    policy = load_policy(store)
    if policy_sha256 is not None and (not policy or policy_sha256 != policy["sha256"]):
        raise RuntimeError("Trusted policy digest does not match fencelet.policy.json")
    configured = policy and policy["validation"]
    if configured:
        for supplied, key in ((test_command, "command"), (test_cwd, "cwd"), (test_timeout, "timeout_seconds")):
            if supplied is not None and supplied != configured[key]:
                raise RuntimeError(f"Validation {key} does not match fencelet.policy.json")
        # A plain rehearsal must never execute commands from a newly cloned repository.
        if test_command is not None and policy_sha256 is None and configured["environment"] == "inherited":
            raise RuntimeError("Inherited environment requires a reviewed --policy-sha256")
        if policy_sha256 is not None:
            test_command = configured["command"]
        test_cwd, test_timeout = configured["cwd"], configured["timeout_seconds"]
    if test_timeout is None:
        test_timeout = 600
    if not math.isfinite(test_timeout) or test_timeout <= 0:
        raise RuntimeError("Test timeout must be finite and positive")
    if test_command is not None and not test_command:
        raise RuntimeError("Provide a command after --test")
    with store.review(task_ids) as rows:
        return merge_snapshots(store, task_ids, rows, target, test_command, test_timeout, test_cwd or ".", policy)


def merge_snapshots(store, task_ids, rows, target, test_command=None, test_timeout=600, test_cwd=".", validation_policy=None):
    target_commit = git(store.root, "rev-parse", "--verify", "--end-of-options", f"{target}^{{commit}}").stdout.strip()
    entries = []
    owners = collections.defaultdict(list)
    out_of_scope = {}
    for row in rows:
        task_id = row["id"]
        commit, files = snapshot(store, row)
        claims = store.claims(task_id)
        unexpected = unclaimed(files, claims)
        if unexpected:
            out_of_scope[task_id] = unexpected
        entries.append({"task": task_id, "status": row["status"], "snapshot": commit,
                        "reported_tokens": reported_total(json.loads(row["usage"] or "null")),
                        "files": files, "claimed_paths": claims})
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
    result = {"target": target_commit, "target_ref": target,
              "source_has_uncommitted_changes": bool(git(store.root, "status", "--porcelain").stdout),
              "tasks": entries, "modified_file_overlap": {name: ids for name, ids in owners.items() if len(ids) > 1},
              "merge_order": task_ids, "checks": checks, "clean": clean, "validation": None,
              "out_of_scope": out_of_scope, "policy": public_policy(validation_policy)}
    # The tree identifies the checked content independently of snapshot timestamps.
    result["candidate_tree"] = tree if clean else None
    policy = validation_policy or {}
    limit = policy.get("stop_at_reported_tokens")
    violations = {}
    for entry in entries:
        causes = []
        if policy.get("claims_required") and not entry["claimed_paths"]:
            causes.append("missing_claims")
        if limit and (entry["reported_tokens"] is None or entry["reported_tokens"] >= limit):
            causes.append("missing_token_usage" if entry["reported_tokens"] is None else "reported_tokens")
        if causes:
            violations[entry["task"]] = causes
    result["policy_violations"] = violations
    policy_violation = bool(violations)
    result["policy_violation"] = policy_violation
    result["outcome"] = ("conflict" if not clean else "policy_violation" if policy_violation
                          else "out_of_scope" if out_of_scope else "merge_only")
    if clean and test_command and not out_of_scope and not policy_violation:
        if len({row["shared_node_modules"] for row in rows}) > 1:
            raise RuntimeError("Tasks use different shared dependency settings. Cannot select a shared environment.")
        candidate_row = dict(rows[0], worktree=None)
        environment_mode = ((validation_policy or {}).get("validation") or {}).get("environment", "sanitized")
        result["validation"] = validate_merge_candidate(store, candidate, candidate_row,
                                                        test_command, test_timeout, test_cwd, environment_mode)
        validation = result["validation"]
        result["outcome"] = ("timed_out" if validation["timed_out"] else
                             "passed" if validation["passed"] else "failed")
    return store.save_review(result)


def current_worktree_tree(store, worktree):
    environment = os.environ.copy()
    with tempfile.TemporaryDirectory(prefix="acceptance-", dir=store.directory) as temporary:
        environment["GIT_INDEX_FILE"] = str(Path(temporary) / "index")
        git(worktree, "read-tree", "HEAD", env=environment)
        git(worktree, "add", "-A", env=environment)
        return git(worktree, "write-tree", env=environment).stdout.strip()


def decide_review(store, review_id, decision, reason):
    with store.connect() as connection:
        row = connection.execute("SELECT report FROM reviews WHERE id=?", (review_id,)).fetchone()
    if not row:
        raise RuntimeError(f"Unknown review {review_id}")
    report = json.loads(row["report"])
    with store.task_locks(report.get("merge_order", [])):
        return record_decision(store, review_id, decision, reason)


def record_decision(store, review_id, decision, reason):
    if decision not in ("accept", "decline"):
        raise RuntimeError("Decision must be accept or decline")
    if not reason.strip():
        raise RuntimeError("A non-empty decision reason is required")
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if not row:
            raise RuntimeError(f"Unknown review {review_id}")
        if row["decision"]:
            raise RuntimeError(f"Review already decided as {row['decision']}")
        report = json.loads(row["report"])
        seal = verify_review_seal(connection, row)
        if not seal["valid"]:
            raise RuntimeError(f"Review report is not verifiably sealed: {seal['error']}")
        if decision == "accept":
            current_policy = public_policy(load_policy(store))
            if current_policy != report.get("policy"):
                raise RuntimeError("Repository policy changed after this review. Run check again.")
            if report["outcome"] != "passed" or not report["validation"] or not report["validation"]["passed"]:
                raise RuntimeError("Only a passing, tested candidate can be accepted")
            if (report["source_has_uncommitted_changes"] or report["out_of_scope"]
                    or git(store.root, "status", "--porcelain").stdout):
                raise RuntimeError("Cannot accept a candidate with a dirty source or out-of-scope changes")
            current_target = git(store.root, "rev-parse", "--verify", "--end-of-options",
                                 f"{report['target_ref']}^{{commit}}").stdout.strip()
            if current_target != report["target"]:
                raise RuntimeError("The target moved after this review. Run check again.")
            for task in report["tasks"]:
                live = connection.execute("SELECT status,worktree,branch,usage FROM tasks WHERE id=?",
                                          (task["task"],)).fetchone()
                if not live or live["status"] != "completed":
                    raise RuntimeError(f"Task {task['task']} is not completed")
                if current_policy and current_policy.get("stop_at_reported_tokens"):
                    total = reported_total(json.loads(live["usage"] or "null"))
                    if total is None or total != task.get("reported_tokens") or total >= current_policy["stop_at_reported_tokens"]:
                        raise RuntimeError("Reported usage is missing, changed or over threshold. Run check again.")
                worktree = Path(live["worktree"])
                expected_tree = git(store.root, "rev-parse", f"{task['snapshot']}^{{tree}}").stdout.strip()
                if (not worktree.is_dir()
                        or git(worktree, "symbolic-ref", "--short", "HEAD").stdout.strip() != live["branch"]
                        or not Path(git(worktree, "rev-parse", "--path-format=absolute",
                                        "--git-common-dir").stdout.strip()).samefile(store.common)
                        or current_worktree_tree(store, worktree) != expected_tree):
                    raise RuntimeError(f"Task {task['task']} changed after this review. Run check again.")
        connection.execute("UPDATE reviews SET decision=?,decided=?,reason=? WHERE id=?",
                           (decision, time.time(), reason.strip(), review_id))
        append_audit(connection, "review.decided", {
            "review_id": review_id, "decision": decision,
            "candidate_tree": report["candidate_tree"],
            "reason_hash": hashlib.sha256(reason.strip().encode("utf-8")).hexdigest()})
    return {"review_id": review_id, "decision": decision, "candidate_tree": report["candidate_tree"]}


def verify_review_seal(connection, row):
    """Verify stored report bytes against the report's creation and seal audit events."""
    serialized = row["report"]
    report_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    if not row["report_hash"] or report_hash != row["report_hash"]:
        return {"valid": False, "error": "Stored report hash does not match"}
    if not row["audit_seal_hash"]:
        return {"valid": False, "error": "Review has no audit seal"}
    entries = [
        {"seq": event["seq"], "timestamp": event["timestamp"], "type": event["type"],
         "data": json.loads(event["data"]), "previous_hash": event["previous_hash"],
         "hash": event["hash"]}
        for event in connection.execute("SELECT * FROM audit_events ORDER BY seq")
    ]
    audit = verify_audit_entries(entries)
    if not audit["valid"]:
        return {"valid": False, "error": f"Audit chain is invalid: {audit['error']}"}
    decisions = [e["data"] for e in entries if e["type"] == "review.decided"
                 and e["data"].get("review_id") == row["id"]]
    expected = []
    if row["decision"]:
        expected.append({"review_id": row["id"], "decision": row["decision"],
                         "candidate_tree": json.loads(serialized)["candidate_tree"],
                         "reason_hash": hashlib.sha256((row["reason"] or "").encode("utf-8")).hexdigest()})
    if decisions != expected:
        return {"valid": False, "error": "Decision does not match the audit ledger"}
    events = connection.execute("SELECT * FROM audit_events WHERE hash IN (?,?)",
                                (row["audit_seal_hash"], json.loads(serialized).get("audit_head"))).fetchall()
    by_hash = {event["hash"]: event for event in events}
    created_hash = json.loads(serialized).get("audit_head")
    created, sealed = by_hash.get(created_hash), by_hash.get(row["audit_seal_hash"])
    if not created or created["type"] != "review.created":
        return {"valid": False, "error": "Review creation event is missing"}
    if not sealed or sealed["type"] != "review.report_sealed":
        return {"valid": False, "error": "Review seal event is missing"}
    created_data, seal_data = json.loads(created["data"]), json.loads(sealed["data"])
    if created_data.get("review_id") != row["id"]:
        return {"valid": False, "error": "Review creation event identity does not match"}
    report = json.loads(serialized)
    if not review_creation_matches(report, created_data, row["id"]):
        return {"valid": False, "error": "Review creation event does not match the report"}
    if (seal_data.get("review_id") != row["id"] or seal_data.get("report_hash") != report_hash
            or seal_data.get("created_event_hash") != created_hash):
        return {"valid": False, "error": "Review seal does not match the report and creation event"}
    exported_hash = hashlib.sha256(canonical_json(redact_review(json.loads(serialized))).encode("utf-8")).hexdigest()
    if seal_data.get("export_hash") != exported_hash:
        return {"valid": False, "error": "Review seal does not match its redacted export"}
    return {"valid": True, "report_hash": report_hash, "audit_seal_hash": row["audit_seal_hash"]}


def review_creation_matches(report, event_data, review_id):
    if (not isinstance(report, dict) or not isinstance(event_data, dict)
            or not isinstance(report.get("tasks"), list)
            or any(not isinstance(task, dict) or "task" not in task or "snapshot" not in task
                   for task in report["tasks"])):
        return False
    expected_tasks = [{"id": task["task"], "snapshot": task["snapshot"]} for task in report["tasks"]]
    return (report.get("review_id") == review_id and event_data.get("review_id") == review_id
            and event_data.get("target") == report.get("target")
            and event_data.get("candidate_tree") == report.get("candidate_tree")
            and event_data.get("outcome") == report.get("outcome")
            and event_data.get("out_of_scope") == report.get("out_of_scope")
            and event_data.get("tasks") == expected_tasks)


def verify_audit_entries(entries, expected_head=None):
    previous = GENESIS_HASH
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        return {"valid": False, "error": "Audit entries must be JSON objects", "entries": 0}
    if [entry.get("seq") for entry in entries] != list(range(1, len(entries) + 1)):
        return {"valid": False, "error": "Audit sequence has a gap or duplicate", "entries": len(entries)}
    for entry in entries:
        if (set(entry) != {"seq", "timestamp", "type", "data", "previous_hash", "hash"}
                or type(entry["seq"]) is not int or type(entry["timestamp"]) not in (int, float)
                or not 0 <= entry["timestamp"] <= sys.maxsize
                or not isinstance(entry.get("type"), str)
                or not isinstance(entry.get("data"), dict)
                or not isinstance(entry.get("previous_hash"), str)
                or not isinstance(entry.get("hash"), str)):
            return {"valid": False, "error": f"Malformed event at sequence {entry.get('seq')}",
                    "entries": len(entries)}
        event = {key: entry[key] for key in ("seq", "timestamp", "type", "data", "previous_hash")}
        if entry["previous_hash"] != previous:
            return {"valid": False, "error": f"Previous hash mismatch at sequence {entry['seq']}",
                    "entries": len(entries)}
        digest = hashlib.sha256(canonical_json(event).encode("utf-8")).hexdigest()
        if digest != entry.get("hash"):
            return {"valid": False, "error": f"Event hash mismatch at sequence {entry['seq']}",
                    "entries": len(entries)}
        previous = digest
    if expected_head is not None and previous != expected_head:
        return {"valid": False, "error": "Trusted anchor does not match the export head", "entries": len(entries)}
    return {"valid": True, "entries": len(entries), "head": previous}


def audit_command(store, action, output=None, input_path=None, anchor=None, signature=None):
    if action == "export":
        entries = store.audit_entries()
        result = verify_audit_entries(entries)
        if not result["valid"]:
            return result
        envelope = {"type": "fencelet_audit_export", "schema": 1, "count": len(entries),
                    "head": result["head"]}
        contents = "\n".join([canonical_json(envelope), *(canonical_json(entry) for entry in entries)]) + "\n"
        if output:
            Path(output).write_text(contents, encoding="utf-8")
            return {"exported": str(Path(output).resolve()), **result}
        return {"export": contents, **result}
    if input_path:
        return read_ledger(input_path, anchor, signature)[0]
    if signature:
        raise RuntimeError("Signature verification requires --input")
    return verify_audit_entries(store.audit_entries(), anchor)


def signature_options(args):
    values = tuple(getattr(args, name, None) for name in ("signature", "allowed_signers", "signer"))
    if all(value is None for value in values):
        return None
    if not all(values):
        raise RuntimeError("Provide --signature, --allowed-signers and --signer together")
    return values


def read_ledger(path, anchor=None, signature=None):
    raw = Path(path).read_bytes()
    if signature:
        detached, allowed, signer = signature
        # Verify the same immutable bytes we parse. Private keys stay with the external signer.
        verified = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(Path(allowed).resolve()), "-I", signer,
             "-n", "fencelet-audit", "-s", str(Path(detached).resolve())],
            input=raw, capture_output=True, timeout=30)
        if verified.returncode:
            return {"valid": False, "error": "Audit signature verification failed"}, []
    lines = raw.decode("utf-8").splitlines()
    if not lines:
        raise RuntimeError("Audit export is empty")
    header = json.loads(lines[0])
    if (not isinstance(header, dict) or header.get("type") != "fencelet_audit_export"
            or header.get("schema") != 1 or not isinstance(header.get("head"), str)):
        raise RuntimeError("Unsupported audit export format")
    events = [json.loads(line) for line in lines[1:] if line.strip()]
    if type(header.get("count")) is not int or header["count"] != len(events):
        return {"valid": False, "error": "Export entry count does not match header"}, []
    if anchor is not None and anchor != header["head"]:
        return {"valid": False, "error": "Trusted anchor does not match the export head"}, []
    result = verify_audit_entries(events, header["head"])
    if signature and result["valid"]:
        result["verified_signer"] = signature[2]
    return result, events


SECRET_VALUE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|authorization)"
    r"(\s*[:=]\s*)([^\s,;]+)")
BEARER_VALUE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
USER_PATH = re.compile(r"(?i)(?:[A-Z]:\\Users\\)[^\\\s]+|/(?:home|Users)/[^/\s]+")


def redact_text(value):
    value = BEARER_VALUE.sub("Bearer [REDACTED]", value)
    value = SECRET_VALUE.sub(r"\1\2[REDACTED]", value)
    return USER_PATH.sub("[LOCAL_USER_PATH]", value)


def redact_command(command):
    parts = []
    hide_next = False
    for part in command:
        parts.append("[REDACTED]" if hide_next else redact_text(str(part)))
        hide_next = bool(re.fullmatch(
            r"(?i)--(?:api[_-]?key|(?:access[_-]?|refresh[_-]?)?token|password|secret|authorization)", part))
    return parts


def redact_review(report):
    safe = json.loads(canonical_json(report))
    validation = safe.get("validation")
    if validation:
        validation["command"] = redact_command(validation.get("command", []))
        if "candidate_modified" in validation and validation.get("shared_node_modules"):
            validation["shared_node_modules"] = {"shared": validation["shared_node_modules"]["shared"]}
        validation["output"] = redact_text(validation.get("output", ""))
    policy_check = (safe.get("policy") or {}).get("validation")
    if policy_check:
        policy_check["command"] = redact_command(policy_check["command"])
    return safe


def matches_ledger(payload, events):
    report = payload["report"]
    review_id = payload["review_id"]
    by_hash = {event["hash"]: event for event in events}
    created = by_hash.get(report.get("audit_head"))
    sealed = by_hash.get(payload.get("audit_seal_hash"))
    decisions = [event for event in events if event["type"] == "review.decided"
                 and event["data"].get("review_id") == review_id]
    decision = payload["decision"]
    if decision is None:
        if decisions:
            return False
    elif (len(decisions) != 1 or decisions[0]["data"].get("decision") != decision
          or decisions[0]["data"].get("candidate_tree") != report.get("candidate_tree")
          or not sealed or decisions[0]["seq"] <= sealed["seq"]):
        return False
    return bool(created and created["type"] == "review.created"
                and review_creation_matches(report, created["data"], review_id)
                and sealed and sealed["type"] == "review.report_sealed"
                and sealed["previous_hash"] == created["hash"]
                and sealed["data"].get("review_id") == review_id
                and sealed["data"].get("report_hash") == payload.get("report_sha256")
                and sealed["data"].get("export_hash") == payload["sha256"]
                and sealed["data"].get("created_event_hash") == created["hash"])


def export_digest(payload):
    body = {key: value for key, value in payload.items() if key != "export_sha256"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def review_export(store, review_id, output=None, input_path=None, audit_path=None, anchor=None, signature=None):
    if input_path:
        if (anchor is not None or signature) and not audit_path:
            raise RuntimeError("--anchor or signature verification requires --audit")
        payload = json.loads(Path(input_path).read_text(encoding="utf-8"))
        if (not isinstance(payload, dict) or payload.get("type") != "fencelet_review_export"
                or payload.get("schema") not in (1, 2) or not isinstance(payload.get("report"), dict)):
            raise RuntimeError("Unsupported review export format")
        report = payload["report"]
        digest = hashlib.sha256(canonical_json(report).encode("utf-8")).hexdigest()
        valid = (payload.get("sha256") == digest and payload.get("sealed") is True
                 and isinstance(payload.get("review_id"), str) and payload["review_id"] == report.get("review_id")
                 and "decision" in payload and payload["decision"] in (None, "accept", "decline")
                 and isinstance(report.get("audit_head"), str) and isinstance(payload.get("audit_seal_hash"), str)
                 and isinstance(payload.get("report_sha256"), str))
        if payload["schema"] == 2:
            valid = valid and payload.get("export_sha256") == export_digest(payload)
        elif not audit_path:
            raise RuntimeError("Legacy review exports require --audit to verify decision metadata")
        if audit_path and valid:
            ledger, events = read_ledger(audit_path, anchor, signature)
            valid = ledger["valid"] and matches_ledger(payload, events)
        return {"valid": valid, "review_id": payload.get("review_id"),
                "verification": "signed" if signature else "anchored" if anchor is not None else "ledger" if audit_path else "checksum",
                "candidate_tree": report.get("candidate_tree")}
    with store.connect() as connection:
        row = connection.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
    if not row:
        raise RuntimeError(f"Unknown review {review_id}")
    with store.connect() as connection:
        seal_status = verify_review_seal(connection, row)
    if not seal_status["valid"]:
        raise RuntimeError(f"Cannot export an unverified review: {seal_status['error']}")
    safe_report = redact_review(json.loads(row["report"]))
    payload = {"type": "fencelet_review_export", "schema": 2, "review_id": review_id,
               "decision": row["decision"], "report": safe_report,
               "report_sha256": row["report_hash"], "audit_seal_hash": row["audit_seal_hash"],
               "sealed": seal_status["valid"],
               "sha256": hashlib.sha256(canonical_json(safe_report).encode("utf-8")).hexdigest()}
    payload["export_sha256"] = export_digest(payload)
    contents = canonical_json(payload) + "\n"
    if output:
        Path(output).write_text(contents, encoding="utf-8")
        return {"exported": str(Path(output).resolve()), "review_id": review_id,
                "candidate_tree": safe_report["candidate_tree"], "sha256": payload["sha256"]}
    return payload


def validate_merge_candidate(store, candidate, task_row, command, timeout, relative_cwd, environment_mode="sanitized"):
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
            environment, environment_policy, removed_environment_hash = validation_environment(environment_mode)
            process = subprocess.Popen(command, cwd=working_directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                       errors="replace", creationflags=flags,
                                       start_new_session=os.name != "nt", env=environment)
            timed_out = False
            try:
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                terminate_tree(process.pid)
                output, _ = process.communicate()
            mutation = (git(checkout, "rev-parse", "HEAD").stdout.strip() != candidate
                        or bool(git(checkout, "status", "--porcelain", "--untracked-files=all").stdout))
            if mutation:
                output += "\nFencelet rejected validation because the candidate checkout was modified.\n"
            return {"command": command, "cwd": relative_cwd, "timeout_seconds": timeout,
                    "passed": not timed_out and not mutation and process.returncode == 0,
                    "exit_code": None if timed_out else process.returncode, "timed_out": timed_out,
                    "elapsed_seconds": round(time.monotonic() - started, 1),
                    "shared_node_modules": dependency, "environment": environment_policy,
                    "removed_environment_hash": removed_environment_hash,
                    "candidate_modified": mutation, "output": output[-12000:]}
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
            append_audit(connection, "task.stop_requested", {"task_id": task_id})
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
        with store.connect() as connection:
            claims = [claim["path"] for claim in connection.execute(
                "SELECT path FROM path_claims WHERE task_id=?", (task_id,))]
            connection.execute("DELETE FROM path_claims WHERE task_id=?", (task_id,))
            append_audit(connection, "task.claims_released", {"task_id": task_id, "paths": claims})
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
    run.add_argument("--claim", action="append", metavar="PATH",
                     help="Claim one exact repository-relative file path until cleanup. Repeat as needed.")
    commands.add_parser("status")
    commands.add_parser("open").add_argument("task_id")
    show = commands.add_parser("show")
    show.add_argument("task_id")
    show.add_argument("--diff", action="store_true")
    check = commands.add_parser("check")
    check.add_argument("task_ids", nargs="+")
    check.add_argument("--target", default="HEAD")
    check.add_argument("--test-cwd")
    check.add_argument("--policy-sha256", help="Run the configured check after verifying this trusted digest")
    check.add_argument("--test", nargs=argparse.REMAINDER, metavar="COMMAND")
    check.add_argument("--test-timeout", type=float)
    policy_command = commands.add_parser("policy")
    policy_actions = policy_command.add_subparsers(dest="policy_action", required=True)
    policy_actions.add_parser("show")
    review_command = commands.add_parser("review")
    review_actions = review_command.add_subparsers(dest="review_action", required=True)
    review_show = review_actions.add_parser("show")
    review_show.add_argument("review_id")
    review_export_parser = review_actions.add_parser("export")
    review_export_parser.add_argument("review_id")
    review_export_parser.add_argument("--output")
    review_verify = review_actions.add_parser("verify")
    review_verify.add_argument("--input", required=True)
    review_verify.add_argument("--audit")
    review_verify.add_argument("--anchor")
    decision = commands.add_parser("decide")
    decision.add_argument("review_id")
    decision.add_argument("--decision", choices=("accept", "decline"), required=True)
    decision.add_argument("--reason", required=True)
    audit = commands.add_parser("audit")
    audit_actions = audit.add_subparsers(dest="audit_action", required=True)
    audit_export = audit_actions.add_parser("export")
    audit_export.add_argument("--output")
    audit_verify = audit_actions.add_parser("verify")
    audit_verify.add_argument("--input")
    audit_verify.add_argument("--anchor")
    for verifier in (audit_verify, review_verify):
        verifier.add_argument("--signature")
        verifier.add_argument("--allowed-signers")
        verifier.add_argument("--signer")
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
        offline = ((args.command == "review" and args.review_action == "verify") or
                   (args.command == "audit" and args.audit_action == "verify" and args.input))
        store = None if offline else Store(args.repo)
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
        elif args.command == "policy":
            policy = load_policy(store)
            if not policy:
                raise RuntimeError(f"No {POLICY_FILENAME} found at repository root")
            result = policy
        elif args.command == "check":
            store.reconcile()
            result = merge_check(store, args.task_ids, args.target, args.test,
                                 args.test_timeout, args.test_cwd, args.policy_sha256)
            exit_code = 0 if result["outcome"] in ("merge_only", "passed") else 1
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
                approval = connection.execute("SELECT task_id FROM approvals WHERE id=?",
                                              (args.approval_id,)).fetchone()
                append_audit(connection, "approval.decided", {
                    "task_id": approval["task_id"], "approval_id": args.approval_id,
                    "decision": args.decision})
            result = {"approval": args.approval_id, "decision": args.decision}
        elif args.command == "review":
            if args.review_action in ("export", "verify"):
                result = review_export(store, getattr(args, "review_id", None),
                                       getattr(args, "output", None), getattr(args, "input", None),
                                       getattr(args, "audit", None), getattr(args, "anchor", None),
                                       signature_options(args))
                if result.get("valid") is False:
                    exit_code = 1
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return exit_code
            with store.connect() as connection:
                row = connection.execute("SELECT * FROM reviews WHERE id=?", (args.review_id,)).fetchone()
            if not row:
                raise RuntimeError(f"Unknown review {args.review_id}")
            with store.connect() as connection:
                seal_status = verify_review_seal(connection, row)
            result = {"review_id": args.review_id, "report": json.loads(row["report"]), "decision": row["decision"],
                      "reason": row["reason"], "decided": row["decided"],
                      "report_sha256": row["report_hash"], "audit_seal_hash": row["audit_seal_hash"],
                      "sealed": seal_status["valid"], "seal_error": seal_status.get("error")}
        elif args.command == "decide":
            result = decide_review(store, args.review_id, args.decision, args.reason)
        elif args.command == "audit":
            result = audit_command(store, args.audit_action, getattr(args, "output", None),
                                   getattr(args, "input", None), getattr(args, "anchor", None),
                                   signature_options(args))
            if result.get("valid") is False:
                exit_code = 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return exit_code
    except (RuntimeError, OSError, sqlite3.Error, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
