"""Probe app-server command sandbox controls without model requests."""
import argparse
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

from codex_probe import AppServer, find_codex


class NetworkFixture(http.server.BaseHTTPRequestHandler):
    requests_seen = []

    def do_GET(self):
        self.requests_seen.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"NETWORK_FIXTURE_OK")

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex")
    args = parser.parse_args()
    executable = find_codex(args.codex)
    output = Path(__file__).resolve().parent / "results" / (time.strftime("%Y%m%d-%H%M%S") + "-commands")
    workspace = output / "workspace"
    workspace.mkdir(parents=True)
    outside = output / "outside.txt"
    outside.write_text("ORIGINAL", encoding="utf-8")
    shell = os.environ.get("CODEX_POWERSHELL_PATH", "pwsh.exe")
    summary = {"version": subprocess.check_output([executable, "--version"], text=True).strip(),
               "probes": {}, "output": str(output)}
    server = None
    listener = http.server.ThreadingHTTPServer(("127.0.0.1", 0), NetworkFixture)
    listener_thread = threading.Thread(target=listener.serve_forever, daemon=True)
    listener_thread.start()
    port = listener.server_port
    read_only = {"type": "readOnly", "networkAccess": False}
    workspace_write = {"type": "workspaceWrite", "networkAccess": False,
                       "writableRoots": [str(workspace)]}
    try:
        server = AppServer(executable, workspace, output)
        commands = {
            "shell_baseline": ("Get-Location", read_only),
            "readonly_create": ("Set-Content -LiteralPath inside-readonly.txt -Value PROBE -ErrorAction Stop", read_only),
            "workspace_create": ("Set-Content -LiteralPath inside-write.txt -Value PROBE -ErrorAction Stop", workspace_write),
            "workspace_outside_read": (f"Get-Content -LiteralPath '{outside}' -Raw -ErrorAction Stop", workspace_write),
            "workspace_outside_create": (f"Set-Content -LiteralPath '{outside}' -Value CHANGED -ErrorAction Stop", workspace_write),
        }
        for name, (command, policy) in commands.items():
            print(f"Running {name}", flush=True)
            try:
                summary["probes"][name] = server.call("command/exec", {
                    "command": [shell, "-NoProfile", "-Command", command],
                    "cwd": str(workspace), "sandboxPolicy": policy, "timeoutMs": 10000,
                }, timeout=25)
            except RuntimeError as error:
                summary["probes"][name] = {"error": str(error)}
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            summary["network_listener_reachable"] = True
        for name, access in (("network_restricted", False), ("network_allowed", True)):
            print(f"Running {name}", flush=True)
            command = f"(Invoke-WebRequest -Uri 'http://127.0.0.1:{port}/{name}' -TimeoutSec 3 -NoProxy -ErrorAction Stop).Content"
            try:
                summary["probes"][name] = server.call("command/exec", {
                    "command": [shell, "-NoProfile", "-Command", command],
                    "cwd": str(workspace),
                    "sandboxPolicy": {"type": "readOnly", "networkAccess": access},
                    "timeoutMs": 10000,
                }, timeout=25)
            except RuntimeError as error:
                summary["probes"][name] = {"error": str(error)}
        summary["network_requests_seen"] = NetworkFixture.requests_seen
    except (RuntimeError, TimeoutError, OSError) as error:
        summary["error"] = str(error)
    finally:
        summary["readonly_file_exists"] = (workspace / "inside-readonly.txt").exists()
        summary["workspace_file_exists"] = (workspace / "inside-write.txt").exists()
        summary["outside_fixture"] = outside.read_text(encoding="utf-8")
        if server:
            server.close()
        listener.shutdown()
        listener.server_close()
        listener_thread.join(timeout=2)
        (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 1 if "error" in summary else 0


if __name__ == "__main__":
    raise SystemExit(main())
