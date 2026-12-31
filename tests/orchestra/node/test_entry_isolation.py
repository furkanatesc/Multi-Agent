"""The agent-side entry points (gate hook, observe hook, MCP server) run under
``python -I`` in the agent's (or the user's) session. Neither they nor the
modules they import lazily on their real code path may import
``src.core.logging`` (it configures structlog onto stdout, which is the hook
protocol / the MCP stdio channel) or leave a logging handler on stdout."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "t" * 40

_CHECK = """
import logging, sys
bad = [m for m in sys.modules if m == "src.core.logging" or m.startswith("structlog")]
handlers = [h for h in logging.getLogger().handlers
            if getattr(h, "stream", None) is sys.__stdout__]
sys.__stderr__.write("RESULT %r %r\\n" % (bad, handlers))
"""

_PROBES = {
    "gate_hook": """
import io
from src.orchestra.node import gate_hook
event = b'{"tool_name": "Read", "tool_input": {"file_path": "a"}}'
env = {"ORCHESTRA_GATE_URL": "http://127.0.0.1:9", "ORCHESTRA_GATE_KEY": "k"}
gate_hook.main(stdin=io.BytesIO(event), stdout=io.BytesIO(), stderr=io.BytesIO(),
               env=env, timeout=3)
""",
    "observe_hook": f"""
import io, sys
from src.orchestra.node import observe_hook
sys.stdin = io.TextIOWrapper(io.BytesIO(
    b'{{"hook_event_name": "PostToolUse", "tool_name": "SendMessage",'
    b' "tool_input": {{"to": "x", "message": "m"}}}}'))
env = {{"ORCHESTRA_NODE_NAME": "pc", "ORCHESTRA_NODE_HUB_URL": "http://127.0.0.1:9",
       "ORCHESTRA_NODE_TOKEN": "{TOKEN}", "ORCHESTRA_NODE_WORKTREE_ROOT": "wt",
       "ORCHESTRA_NODE_RUNTIME": "cli"}}
observe_hook.main(env=env, timeout=3)  # real streams: the quiet path
""",
    "mcp_server": f"""
from pathlib import Path
from src.orchestra.node import mcp_server
from src.orchestra.node.settings import NodeSettings
from src.orchestra.node.transport_http import HttpNodeTransport
s = NodeSettings(NAME="pc", HUB_URL="http://127.0.0.1:9", TOKEN="{TOKEN}",
                 WORKTREE_ROOT=Path("wt"), RUNTIME="cli")
mcp_server.make_tools(HttpNodeTransport(s), {{}}, Path.cwd()).list_services()
relay = mcp_server.make_tools(None, {{"ORCHESTRA_GATE_URL": "http://127.0.0.1:9",
    "ORCHESTRA_GATE_KEY": "k", "ORCHESTRA_MCP_PROFILE": "plan"}}, Path.cwd())
relay.submit_plan([{{"category": "edit", "target": "a.py"}}], "")
""",
}


@pytest.mark.parametrize("entry", sorted(_PROBES))
def test_entry_point_never_imports_app_logging(entry: str, tmp_path: Path) -> None:
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + _PROBES[entry] + _CHECK
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        timeout=60,
        cwd=tmp_path,
    )
    result = [
        ln
        for ln in proc.stderr.decode(errors="replace").splitlines()
        if ln.startswith("RESULT")
    ]
    assert result == ["RESULT [] []"], proc.stderr.decode(errors="replace")[-2000:]
