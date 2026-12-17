"""Small stdio client for the installed Codex app-server."""

import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time


def find_codex(value=None):
    if value:
        executable = Path(value).resolve()
        if not executable.is_file():
            raise RuntimeError(f"Codex executable does not exist: {executable}")
        return str(executable)
    executable = shutil.which("codex.exe")
    if executable:
        return executable
    shim = shutil.which("codex.cmd") or shutil.which("codex")
    if shim:
        vendor = Path(shim).parent / "node_modules/@openai/codex/node_modules/@openai"
        matches = list(vendor.glob("codex-win32-*/vendor/*/bin/codex.exe"))
        if matches:
            return str(matches[0])
        if Path(shim).suffix.lower() not in (".cmd", ".ps1"):
            return shim
    raise RuntimeError("Pass --codex with the standalone Codex executable path")


def terminate_tree(process_id):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process_id), "/T", "/F"],
                       capture_output=True, check=False)
    else:
        import signal
        os.killpg(process_id, signal.SIGKILL)


class Client:
    def __init__(self, executable, workspace, output, event_handler=None, approval_handler=None):
        self.sequence = 0
        self.messages = queue.Queue()
        self.observed = []
        self.requests = []
        self.event_handler = event_handler
        self.approval_handler = approval_handler
        self.closed = False
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        self.log = (output / "events.jsonl").open("a", encoding="utf-8")
        self.stderr = (output / "stderr.log").open("a", encoding="utf-8")
        environment = os.environ.copy()
        for name in ("CODEX_APP_RUNTIME_CLI_PATH", "CODEX_APP_TOOLS_PIPE_PATH",
                     "CODEX_WINDOWS_REGISTERED_CORE", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
                     "CODEX_CI", "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID"):
            environment.pop(name, None)
        try:
            self.process = subprocess.Popen(
                [executable, "app-server", "--listen", "stdio://"],
                cwd=workspace, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.stderr, text=True, encoding="utf-8", bufsize=1,
                start_new_session=os.name != "nt")
            self.reader = threading.Thread(target=self.read_output, daemon=True)
            self.reader.start()
            self.call("initialize", {
                "clientInfo": {"name": "fencelet", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True}})
            self.send({"method": "initialized", "params": {}})
        except BaseException:
            self.close()
            raise

    def read_output(self):
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except json.JSONDecodeError:
                self.messages.put({"unparsed_stdout": line.rstrip()})
        self.messages.put({"process_closed": True})

    def send(self, message):
        self.log.write(json.dumps({"direction": "out", "message": message}) + "\n")
        self.log.flush()
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def receive(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for app-server")
        try:
            message = self.messages.get(timeout=remaining)
        except queue.Empty as error:
            raise TimeoutError("Timed out waiting for app-server") from error
        self.log.write(json.dumps({"direction": "in", "message": message}) + "\n")
        self.log.flush()
        self.observed.append(message)
        if message.get("process_closed"):
            raise RuntimeError("App-server exited before completing the request")
        if self.event_handler:
            self.event_handler(message)
        if "id" in message and "method" in message:
            self.requests.append(message)
            if self.approval_handler:
                self.approval_handler(self, message)
            elif message["method"].endswith("requestApproval"):
                self.send({"id": message["id"], "result": {"decision": "decline"}})
            else:
                self.send({"id": message["id"], "error": {
                    "code": -32601, "message": "Unsupported client request"}})
        return message

    def call(self, method, params, timeout=30):
        self.sequence += 1
        request_id = self.sequence
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            message = self.receive(deadline)
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message["result"]

    def close(self):
        if self.closed:
            return
        self.closed = True
        process = getattr(self, "process", None)
        if process and process.poll() is None:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                terminate_tree(process.pid)
                process.wait(timeout=10)
        reader = getattr(self, "reader", None)
        if reader:
            reader.join(timeout=2)
        self.log.close()
        self.stderr.close()
