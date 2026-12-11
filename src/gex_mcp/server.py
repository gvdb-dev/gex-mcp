"""The MCP server: ``gex-mcp`` on the command line, over standard input and output."""
from __future__ import annotations

import asyncio
import functools
from typing import Optional

from .tools import GexTools

try:                                                    # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:                                     # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError

from .client import GexError

INSTRUCTIONS = ('Options gamma exposure (GEX) for US stocks, ETFs and indexes. Start with gamma_levels. The numbers '
                'are estimates that rest on an assumption about who holds the options. They are analysis, not advice.')


def _in_thread(fn):
    """Run a blocking tool off the event loop, and pass its error messages on to the agent."""
    @functools.wraps(fn)
    async def call(*args, **kwargs):
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except GexError as e:
            raise ToolError(str(e)) from None
    return call


def build_server(tools: Optional[GexTools] = None):
    server = _Server('gex-mcp', instructions=INSTRUCTIONS)
    for fn in (tools or GexTools()).all():
        server.tool()(_in_thread(fn))
    return server


def main() -> None:
    build_server().run()


if __name__ == '__main__':
    main()
