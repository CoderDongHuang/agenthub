"""Measure timeout and termination support using short-lived local fixtures."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from codex_probe import AppServer, find_codex


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex")
    executable = find_codex(parser.parse_args().codex)
    output = Path(__file__).resolve().parent / "results" / (time.strftime("%Y%m%d-%H%M%S") + "-stop")
    workspace = output / "workspace"
    workspace.mkdir(parents=True)
    shell = os.environ.get("CODEX_POWERSHELL_PATH", "pwsh.exe")
    child_fixture = workspace / "child_fixture.ps1"
    child_fixture.write_text("Start-Sleep -Seconds 15\n", encoding="utf-8")
    fixture = workspace / "process_fixture.ps1"
    fixture.write_text(
        "param([string]$Marker, [string]$ChildFixture)\n"
        "$child = Start-Process -FilePath (Join-Path $PSHOME 'pwsh.exe') -ArgumentList @('-NoProfile', '-File', ('\"' + $ChildFixture + '\"')) -WindowStyle Hidden -PassThru\n"
        "Set-Content -LiteralPath $Marker -Value $child.Id\n"
        "Start-Sleep -Seconds 15\n", encoding="utf-8")
    summary = {"probes": {}, "output": str(output)}
    server = None
    try:
        server = AppServer(executable, workspace, output)
        sandbox = {"type": "workspaceWrite", "networkAccess": False,
                   "writableRoots": [str(workspace)]}
        for mode in ("timeout", "terminate"):
            marker = workspace / f"{mode}.pid"
            params = {"command": [shell, "-NoProfile", "-File", str(fixture), str(marker), str(child_fixture)],
                      "cwd": str(workspace), "sandboxPolicy": sandbox,
                      "timeoutMs": 2000 if mode == "timeout" else 5000}
            print(f"Running {mode}", flush=True)
            started = time.monotonic()
            result = {}
            if mode == "timeout":
                try:
                    result["response"] = server.call("command/exec", params, timeout=15)
                except RuntimeError as error:
                    result["response_error"] = str(error)
            else:
                server.sequence += 1
                execution_id = server.sequence
                params["processId"] = "stop-fixture"
                server.send({"id": execution_id, "method": "command/exec", "params": params})
                deadline = time.monotonic() + 10
                while not marker.exists():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Process fixture did not start")
                    try:
                        message = server.receive(min(deadline, time.monotonic() + 0.25))
                    except TimeoutError:
                        continue
                    if message.get("id") == execution_id:
                        raise RuntimeError(f"Command ended before creating its fixture: {message}")
                try:
                    result["terminate_response"] = server.call(
                        "command/exec/terminate", {"processId": "stop-fixture"})
                except RuntimeError as error:
                    result["terminate_error"] = str(error)
                deadline = time.monotonic() + 15
                while True:
                    completed = next((message for message in server.observed
                                      if message.get("id") == execution_id and "method" not in message), None)
                    if completed:
                        result["command_result"] = completed
                        break
                    server.receive(deadline)
            result["elapsed_seconds"] = round(time.monotonic() - started, 2)
            result["child_fixture_started"] = marker.exists()
            if marker.exists():
                child_pid = int(marker.read_text(encoding="utf-8-sig").strip())
                identity_path = str(child_fixture).replace("'", "''")
                identity_command = (
                    f"$fixtureProcess = Get-CimInstance Win32_Process -Filter 'ProcessId = {child_pid}'; "
                    f"if ($fixtureProcess -and $fixtureProcess.CommandLine.Contains('{identity_path}')) {{ exit 0 }} else {{ exit 1 }}")
                checked = subprocess.run([shell, "-NoProfile", "-Command", identity_command],
                                         capture_output=True, check=False)
                result["child_survived_after_completion"] = checked.returncode == 0
            summary["probes"][mode] = result
        try:
            summary["probes"]["streaming"] = server.call("command/exec", {
                "command": [shell, "-NoProfile", "-Command", "Write-Output PROBE"],
                "cwd": str(workspace), "sandboxPolicy": sandbox,
                "processId": "stream-fixture", "streamStdoutStderr": True, "timeoutMs": 1000})
        except RuntimeError as error:
            summary["probes"]["streaming"] = {"response_error": str(error)}
    except (RuntimeError, TimeoutError, OSError) as error:
        summary["error"] = str(error)
    finally:
        if server:
            server.close()
        # Stop only fixture processes whose executable and unique script path still match.
        identity_path = str(child_fixture).replace("'", "''")
        cleanup_command = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'pwsh.exe'\" | "
            f"Where-Object {{ $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine.Contains('{identity_path}') }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        subprocess.run([shell, "-NoProfile", "-Command", cleanup_command], capture_output=True, check=False)
        (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2), flush=True)
    return 1 if "error" in summary else 0


if __name__ == "__main__":
    raise SystemExit(main())
