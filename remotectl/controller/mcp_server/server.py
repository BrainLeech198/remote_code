"""Serve the controller MCP protocol over stdio."""

import asyncio

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from ... import __version__
from . import tools


def create_server(profile, lan_mode=False):
    dynamic_mode = lan_mode and profile is None

    async def list_tools(context, params):
        available = [tools.health_tool()]
        if lan_mode:
            available.extend(tools.file_tools())
            available.append(tools.app_status_tool())
            available.extend(tools.window_tools())
            available.append(tools.shell_check_tool())
            available.extend(tools.project_task_tools())
            available.extend(tools.project_read_tools())
            available.extend(tools.desktop_control_tools())
        if dynamic_mode:
            from .dynamic import definitions
            available = definitions(available)
        return types.ListToolsResult(tools=available)

    async def call_tool(context, params):
        null = (context.params is not None and "arguments" in context.params
                and context.params["arguments"] is None)
        if dynamic_mode:
            from .dynamic import call
            return await call(params.name, params.arguments, null)
        return await tools.call(profile, params.name, params.arguments, lan_mode=lan_mode, explicit_null=null)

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
