"""Wire contract between the stdio ``orchestrator`` MCP server and the node's
loopback gate server (Task 8 implements the receiving side and imports these).

The plan profile's ``submit_plan`` tool POSTs JSON to ``<gate url>/plan`` with
the per-run key in a header. Bodies never go in URLs.
"""

from __future__ import annotations

ENV_GATE_URL = "ORCHESTRA_GATE_URL"
ENV_GATE_KEY = "ORCHESTRA_GATE_KEY"
ENV_MCP_PROFILE = "ORCHESTRA_MCP_PROFILE"
ENV_MCP_FROM_SERVICE = "ORCHESTRA_MCP_FROM_SERVICE"
ENV_MCP_PARENT_ID = "ORCHESTRA_MCP_PARENT_ID"

PLAN_PROFILE = "plan"
GATE_PLAN_PATH = "/plan"
GATE_KEY_HEADER = "X-Orchestra-Gate-Key"
# Body: {"steps": [{"category": str, "target": str, "detail": str}, ...],
#        "risk_notes": str}
