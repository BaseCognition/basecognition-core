"""Fixture MCP server (stdio) exposing a read-only ticket lookup over a local JSON file.

Run: ``python -m basecognition.fixtures.mcp_ticket_server <data.json>``. For tests/demos only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

server = FastMCP("fixture-tickets")
_DATA: dict[str, Any] = {}


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_ticket(ticket_id: str) -> dict[str, Any]:
    """Return a ticket by id."""
    ticket = _DATA.get("tickets", {}).get(ticket_id)
    if ticket is None:
        raise ValueError(f"ticket {ticket_id} not found")
    return dict(ticket)


def main() -> None:
    if len(sys.argv) > 1:
        _DATA.update(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    server.run("stdio")


if __name__ == "__main__":
    main()
