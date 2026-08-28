from __future__ import annotations

import json
import sys
from typing import Any


def _reply(message_id: object, result: dict[str, Any]) -> None:
    sys.stdout.write(
        json.dumps(
            {"jsonrpc": "2.0", "id": message_id, "result": result},
            separators=(",", ":"),
        )
        + "\n"
    )
    sys.stdout.flush()


for raw_line in sys.stdin:
    request = json.loads(raw_line)
    method = request.get("method")
    message_id = request.get("id")

    if method == "initialize":
        _reply(
            message_id,
            {
                "protocolVersion": request["params"]["protocolVersion"],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "smartops-p0-probe", "version": "0.1.0"},
            },
        )
    elif method == "tools/list":
        _reply(
            message_id,
            {
                "tools": [
                    {
                        "name": "probe",
                        "description": "Return a fixed P0 protocol validation result.",
                        "annotations": {
                            "readOnlyHint": True,
                            "destructiveHint": False,
                            "idempotentHint": True,
                        },
                        "inputSchema": {
                            "type": "object",
                            "properties": {"value": {"type": "string"}},
                            "required": ["value"],
                            "additionalProperties": False,
                        },
                    }
                ]
            },
        )
    elif method == "tools/call":
        value = str(request.get("params", {}).get("arguments", {}).get("value", ""))
        _reply(
            message_id,
            {
                "content": [{"type": "text", "text": f"MCP_PROBE_OK:{value}"}],
                "structuredContent": {"ok": True, "value": value},
                "isError": False,
            },
        )
    elif message_id is not None:
        _reply(message_id, {})
