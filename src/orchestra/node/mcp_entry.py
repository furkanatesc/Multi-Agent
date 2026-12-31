"""Script entry of a run's stdio ``orchestrator`` MCP server.

The CLI runtime starts it as ``<python> -I <absolute path of this file>``: no
``PYTHONPATH`` in the agent's environment, no user site-packages, no script
directory on ``sys.path``. It puts the repository root (three levels above
``src/orchestra/node``) on ``sys.path`` and runs ``mcp_server.main``.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from src.orchestra.node.mcp_server import main

    main()
