"""Serve the controller MCP protocol over stdio."""

import asyncio

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from ... import __version__
from . import tools


def create_server(profile, lan_mode=False):
    async def list_tools(context, params):
        return types.ListToolsResult(tools=[tools.health_tool()])

    async def call_tool(context, params):
        return await tools.call(profile, params.name, params.arguments, lan_mode=lan_mode,
                                explicit_null=(context.params is not None
                                               and "arguments" in context.params
                                               and context.params["arguments"] is None))

    return Server("remotectl", version=__version__, on_list_tools=list_tools,
                  on_call_tool=call_tool)


async def _serve(profile, lan_mode=False):
    server = create_server(profile, True) if lan_mode else create_server(profile)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream, write_stream, server.create_initialization_options()
        )


def run_mcp(profile, lan_mode=False):
    asyncio.run(_serve(profile, lan_mode))
