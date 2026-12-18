"""Run the OpenYuGi MCP server.

    OPENYUGI_URL=http://127.0.0.1:8080 OPENYUGI_API_KEY=oyk_... python -m src.mcp            # stdio
    OPENYUGI_API_KEY=oyk_... python -m src.mcp --transport streamable-http --port 8765        # HTTP

The streamable HTTP transport listens on 127.0.0.1 and has no authentication of its own:
anyone who can reach it acts with the configured key. Keep it on loopback.
"""

from __future__ import annotations

import argparse
import logging
import sys

from src.mcp.client import from_env
from src.mcp.server import build_server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.mcp", description="OpenYuGi MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--port", type=int, default=8765, help="streamable-http port (127.0.0.1 only)")
    args = parser.parse_args(argv)
    # stdout is the MCP channel for stdio: logs go to stderr, and never include the key.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        api = from_env()
    except ValueError as exc:
        print(f"openyugi-mcp: {exc}", file=sys.stderr)
        return 2
    server = build_server(api)
    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
