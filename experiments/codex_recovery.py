"""Check persisted experimental history after abruptly killing app-server."""
import argparse
import json
from pathlib import Path
import time

from codex_probe import AppServer, find_codex


def history_snapshot(thread):
    return [{"status": turn.get("status"),
             "messages": [item.get("text") for item in turn.get("items", [])
                          if item.get("type") == "agentMessage"]}
            for turn in thread.get("turns", [])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="summary.json from codex_probe.py")
    parser.add_argument("--codex")
    args = parser.parse_args()
    source = json.loads(args.summary.read_text(encoding="utf-8-sig"))
    executable = find_codex(args.codex)
    workspace = Path(source["output"]) / "workspace"
    output = Path(__file__).resolve().parent / "results" / (time.strftime("%Y%m%d-%H%M%S") + "-recovery")
    output.mkdir(parents=True)
    summary = {"source": str(args.summary), "thread_id": source["thread_id"]}
    server = None
    try:
        server = AppServer(executable, workspace, output)
        server.call("thread/resume", {"threadId": source["thread_id"]})
        before = server.call("thread/read", {"threadId": source["thread_id"], "includeTurns": True})
        before_snapshot = history_snapshot(before["thread"])
        server.process.kill()
        server.process.wait(timeout=10)
        server.close()
        server = None
        server = AppServer(executable, workspace, output)
        server.call("thread/resume", {"threadId": source["thread_id"]})
        after = server.call("thread/read", {"threadId": source["thread_id"], "includeTurns": True})
        after_snapshot = history_snapshot(after["thread"])
        summary.update({"turns_before": len(before_snapshot), "turns_after": len(after_snapshot),
                        "history_equal": before_snapshot == after_snapshot,
                        "same_rollout_path": before["thread"].get("path") == after["thread"].get("path"),
                        "has_resume_reply": any("RESUME_OK" in turn["messages"] for turn in after_snapshot)})
        if not before_snapshot or not summary["history_equal"] or not summary["has_resume_reply"]:
            raise RuntimeError("Persisted experiment history did not match after restart")
    except (RuntimeError, TimeoutError, OSError) as error:
        summary["error"] = str(error)
    finally:
        if server:
            server.close()
        (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2), flush=True)
    return 1 if "error" in summary else 0


if __name__ == "__main__":
    raise SystemExit(main())
