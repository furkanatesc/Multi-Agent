"""A fake ``claude`` CLI for test_runtime_cli (run as ``python fake_claude.py``).

Configured by ``FAKE_CLAUDE_SCENARIO`` (a JSON file) and records what it saw
to ``FAKE_CLAUDE_RECORD``. ``--help`` prints ``FAKE_CLAUDE_HELP`` (default: a
help text listing --setting-sources and --strict-mcp-config).

Scenario: ``{"steps": [...]}``, each step one of
- ``{"emit": {...}}``: print one stream-json line;
- ``{"raw": "text"}``: print a raw line;
- ``{"big": n}``: print a line of n bytes;
- ``{"hook": {"tool_name": ..., "tool_input": ...}}``: run the PreToolUse hook
  command from the ``--settings`` JSON through the shell, as Claude Code does,
  record its exit code and stdout, and emit a tool_result for it unless
  ``"no_result": true``;
- ``{"wait": seconds}``: wait for an interrupt (CTRL_BREAK / SIGINT); on one,
  print a result line (unless ``"ignore_signal"`` is set) and exit 130;
- ``{"orphan": seconds}``: start a grandchild that inherits stdout and
  sleeps, record its pid;
- ``{"exit": code}``.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

RECORD = os.environ.get("FAKE_CLAUDE_RECORD", "")
DEFAULT_HELP = """Usage: claude [options]
  --settings <file-or-json>   Settings
  --setting-sources <sources> Comma-separated list of setting sources
  --strict-mcp-config         Only use MCP servers from --mcp-config
  --mcp-config <configs...>   Load MCP servers
"""

record: dict[str, object] = {}
interrupted = False


def save() -> None:
    if RECORD:
        Path(RECORD).write_text(json.dumps(record), encoding="utf-8")


def emit(obj: object) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def arg_after(flag: str) -> str | None:
    argv = sys.argv[1:]
    return argv[argv.index(flag) + 1] if flag in argv else None


def on_signal(signum: int, frame: object) -> None:
    global interrupted
    interrupted = True


def main() -> int:
    if "--help" in sys.argv:
        helplog = os.environ.get("FAKE_CLAUDE_HELPLOG")
        if helplog:
            with open(helplog, "a", encoding="utf-8") as f:
                f.write("help\n")
        sys.stdout.write(os.environ.get("FAKE_CLAUDE_HELP", DEFAULT_HELP))
        return 0
    scenario = json.loads(Path(os.environ["FAKE_CLAUDE_SCENARIO"]).read_text())
    for name in ("SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(
                sig, signal.SIG_IGN if scenario.get("ignore_signal") else on_signal
            )
    record["argv"] = sys.argv[1:]
    record["env"] = dict(os.environ)
    record["cwd"] = os.getcwd()
    record["stdin"] = sys.stdin.read()
    files = {}
    for flag in ("--settings", "--mcp-config"):
        path = arg_after(flag)
        if path:
            files[flag] = {"path": path, "body": json.loads(Path(path).read_text())}
    record["files"] = files
    record["hooks"] = []
    save()
    for step in scenario["steps"]:
        if "emit" in step:
            emit(step["emit"])
        elif "raw" in step:
            sys.stdout.write(step["raw"] + "\n")
            sys.stdout.flush()
        elif "big" in step:
            sys.stdout.write("x" * int(step["big"]) + "\n")
            sys.stdout.flush()
        elif "hook" in step:
            settings = files["--settings"]["body"]
            cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            payload = {
                "hook_event_name": "PreToolUse",
                "tool_use_id": step.get("id", "toolu_1"),
                **step["hook"],
            }
            proc = subprocess.run(
                cmd,
                shell=True,
                input=json.dumps(payload).encode(),
                capture_output=True,
                timeout=60,
            )
            hooks = record["hooks"]
            assert isinstance(hooks, list)
            hooks.append(
                {
                    "code": proc.returncode,
                    "stdout": proc.stdout.decode(),
                    "stderr": proc.stderr.decode(),
                }
            )
            save()
            if not step.get("no_result"):
                emit(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": step.get("id", "toolu_1"),
                                    "is_error": proc.returncode == 2,
                                    "content": "x",
                                }
                            ],
                        },
                    }
                )
        elif "wait" in step:
            end = time.monotonic() + float(step["wait"])
            while time.monotonic() < end and not interrupted:
                time.sleep(0.02)
            if interrupted:
                record["interrupted"] = True
                save()
                emit(
                    {
                        "type": "result",
                        "subtype": "error_during_execution",
                        "is_error": True,
                        "session_id": "sess-int",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    }
                )
                return 130
        elif "orphan" in step:
            # a grandchild that inherits our stdout and outlives us
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import time; time.sleep(%d)" % int(step["orphan"]),
                ],
                stdout=sys.stdout,
                stdin=subprocess.DEVNULL,
            )
            record["orphan_pid"] = child.pid
            save()
        elif "exit" in step:
            return int(step["exit"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
