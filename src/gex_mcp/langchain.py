"""The same tools for LangChain: ``pip install "gex-mcp[langchain]"``, then ``get_tools()``."""
from __future__ import annotations

import functools
from typing import List, Optional

from langchain_core.tools import StructuredTool, ToolException

from .client import GexError, PolygonClient
from .tools import GexTools


def _tool(fn) -> StructuredTool:
    @functools.wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except GexError as e:
            raise ToolException(str(e)) from None
    return StructuredTool.from_function(call, handle_tool_error=True)


def get_tools(api_key: Optional[str] = None, tools: Optional[GexTools] = None) -> List[StructuredTool]:
    """Every tool, ready for an agent. ``api_key`` defaults to POLYGON_API_KEY."""
    tools = tools or GexTools(PolygonClient(api_key))
    return [_tool(fn) for fn in tools.all()]
