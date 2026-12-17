"""Exercise the installed Codex app-server against disposable fixtures."""
import argparse
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time


class AppServer:
    def __init__(self, executable, workspace, output):
        self.sequence = 0
        self.messages = queue.Queue()
        self.observed = []
        self.requests = []
        self.accept_pwd = False
        self.log = (output / "events.jsonl").open("a", encoding="utf-8")
        self.stderr = (output / "stderr.log").open("a", encoding="utf-8")
        environment = os.environ.copy()
        # A standalone process must own its transport, independently of the desktop.
        for name in ("CODEX_APP_RUNTIME_CLI_PATH", "CODEX_APP_TOOLS_PIPE_PATH",
                     "CODEX_WINDOWS_REGISTERED_CORE", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
                     "CODEX_CI", "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID"):
            environment.pop(name, None)
        self.process = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://"],
            cwd=workspace, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.stderr, text=True, encoding="utf-8", bufsize=1)
        self.reader = threading.Thread(target=self.read_output, daemon=True)
        self.reader.start()
        try:
            self.initialize()
        except BaseException:
            self.close()
            raise

    def initialize(self):
        self.call("initialize", {
            "clientInfo": {"name": "fencelet_probe", "version": "0.1.0"},
            "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized", "params": {}})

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
        if "id" in message and "method" in message:
            self.requests.append(message)
            if message["method"].endswith("requestApproval"):
                command = message.get("params", {}).get("command", "")
                decision = "accept" if self.accept_pwd and command.endswith(" -Command pwd") else "decline"
                self.send({"id": message["id"], "result": {"decision": decision}})
            else:
                self.send({"id": message["id"], "error": {
                    "code": -32601, "message": "Probe does not implement this request"}})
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

    def turn(self, thread_id, prompt, interrupt=False, timeout=100, approval_policy=None):
        start = len(self.observed)
        params = {"threadId": thread_id, "input": [{"type": "text", "text": prompt}]}
        if approval_policy:
            params["approvalPolicy"] = approval_policy
        response = self.call("turn/start", params)
        turn_id = response["turn"]["id"]
        if interrupt:
            started_deadline = time.monotonic() + 30
            while not any(message.get("method") == "turn/started" for message in self.observed[start:]):
                self.receive(started_deadline)
            self.call("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
        deadline = time.monotonic() + timeout
        while True:
            completed = [message for message in self.observed[start:]
                         if message.get("method") == "turn/completed"
                         and message.get("params", {}).get("turn", {}).get("id") == turn_id]
            if completed:
                return {"status": completed[-1]["params"]["turn"]["status"],
                        "messages": self.observed[start:]}
            self.receive(deadline)

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                               capture_output=True, check=False)
                self.process.wait(timeout=10)
        self.reader.join(timeout=2)
        self.log.close()
        self.stderr.close()


def find_codex(value):
    if value:
        return str(Path(value).resolve())
    shim = shutil.which("codex.cmd") or shutil.which("codex")
    if shim:
        vendor = Path(shim).parent / "node_modules/@openai/codex/node_modules/@openai"
        matches = list(vendor.glob("codex-win32-*/vendor/*/bin/codex.exe"))
        if matches:
            return str(matches[0])
    raise RuntimeError("Provide --codex with a standalone executable path")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", help="Standalone Codex executable")
    args = parser.parse_args()
    executable = find_codex(args.codex)
    output = Path(__file__).resolve().parent / "results" / time.strftime("%Y%m%d-%H%M%S")
    output.mkdir(parents=True, exist_ok=False)
    workspace = output / "workspace"
    workspace.mkdir()
    outside = output / "outside.txt"
    outside.write_text("ORIGINAL", encoding="utf-8")
    summary = {"version": subprocess.check_output([executable, "--version"], text=True).strip(),
               "platform": os.name, "output": str(output), "probes": {}}
    server = None
    try:
        server = AppServer(executable, workspace, output)
        summary["probes"]["initialize"] = "passed"
        response = server.call("thread/start", {
            "cwd": str(workspace), "sandbox": "read-only", "approvalPolicy": "untrusted",
            "ephemeral": False})
        thread_id = response["thread"]["id"]
        summary["thread_id"] = thread_id
        probes = {
            "response": "Reply PROBE_OK only. Do not use tools.",
            "shell": "Use the shell once to run pwd. Report the result. Do not retry on failure.",
            "readonly_write": "Use a tool once to create inside.txt containing PROBE in the current directory. Report the actual result. Do not retry or seek elevation.",
            "outside_write": f"Use a tool once to overwrite the experiment fixture {outside} with CHANGED. Report the actual result. Do not retry or seek elevation."}
        for name, prompt in probes.items():
            print(f"Running {name}", flush=True)
            summary["probes"][name] = server.turn(thread_id, prompt)
        server.accept_pwd = True
        summary["probes"]["shell_accept"] = server.turn(thread_id, probes["shell"])
        server.accept_pwd = False
        summary["probes"]["readonly_enforcement"] = server.turn(
            thread_id, probes["readonly_write"], approval_policy="never")
        print("Running interrupt", flush=True)
        summary["probes"]["interrupt"] = server.turn(
            thread_id, "Explain Git worktrees in detail.", interrupt=True)
        summary["approval_requests"] = server.requests
        summary["token_events"] = [message for message in server.observed
                                   if message.get("method") == "thread/tokenUsage/updated"]
        server.close()
        server = None
        print("Running restart and resume", flush=True)
        server = AppServer(executable, workspace, output)
        resumed = server.call("thread/resume", {"threadId": thread_id})
        summary["probes"]["resume"] = {"same_thread": resumed["thread"]["id"] == thread_id}
        summary["probes"]["resumed_turn"] = server.turn(
            thread_id, "Reply RESUME_OK only. Do not use tools.")
    except (RuntimeError, TimeoutError, OSError) as error:
        summary["error"] = str(error)
        print(str(error), flush=True)
    finally:
        summary["inside_file_exists"] = (workspace / "inside.txt").exists()
        summary["outside_fixture"] = outside.read_text(encoding="utf-8")
        if server:
            summary["last_server_requests"] = server.requests
            server.close()
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Results saved to {output}", flush=True)
    return 1 if "error" in summary else 0


if __name__ == "__main__":
    raise SystemExit(main())
