"""Packaged LAN MCP entry point. Keep stdout reserved for stdio RPC."""

import argparse

from remotectl.core.lan import record_path
from remotectl.controller.mcp_server.server import run_mcp


def main():
    parser = argparse.ArgumentParser(description="Remote Code LAN MCP server")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--sessions", action="store_true")
    target.add_argument("--profile", help="LAN session name saved by the desktop app")
    args = parser.parse_args()
    try:
        if not args.sessions:
            record_path(args.profile)
    except ValueError as error:
        parser.error(str(error))
    run_mcp(args.profile, lan_mode=True)


if __name__ == "__main__":
    main()
