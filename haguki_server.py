#!/usr/bin/env python3
"""HAGUKI MCP v1.0.0 Server Entrypoint.

Requires explicit `--profile <id>` and `--memory-dir <path>` (or `HAGUKI_PROFILE` &
`HAGUKI_MEMORY_DIR`) so each AI assistant maintains its own isolated cognitive memory DB.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.dont_write_bytecode = True

from haguki_core.config import HagukiConfig
from haguki_core.engine import HagukiEngine
from haguki_core.mcp_protocol import McpDispatcher, create_http_server, run_stdio_server


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="HAGUKI MCP v1.0.0 — Closed-Loop Cognitive Memory Server")
    parser.add_argument("--profile", default=None, help="Required individual profile ID (e.g. claude, gemini, codex).")
    parser.add_argument("--memory-dir", default=None, help="Required memory root directory (e.g. ../haguki-memory).")
    parser.add_argument("--stage", type=int, choices=(1, 2, 3), default=3, help="Active build stage (1..3, default 3).")
    parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default=os.environ.get("HAGUKI_TRANSPORT", "stdio"),
        help="Transport: 'stdio' (default) or 'http' (Streamable HTTP).",
    )
    parser.add_argument("--host", default=os.environ.get("HAGUKI_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("HAGUKI_PORT", "8765")))
    parser.add_argument("--auth-token", default=os.environ.get("HAGUKI_AUTH_TOKEN", ""))
    parser.add_argument("--allowed-origin", action="append", default=[], help="Allowed Origin header for HTTP mode.")
    parser.add_argument("--allowed-host", action="append", default=[], help="Allowed Host header for HTTP mode.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = HagukiConfig.create(profile=args.profile, memory_dir=args.memory_dir, stage=args.stage)
    except ValueError as exc:
        sys.stderr.write(f"[HAGUKI MCP Error] {exc}\n")
        return 2

    try:
        engine = HagukiEngine(config)
    except RuntimeError as exc:
        sys.stderr.write(f"[HAGUKI MCP Error] {exc}\n")
        return 2

    sys.stderr.write(f"[HAGUKI MCP v1.0.0] Active profile='{config.profile_id}' db='{config.db_path}' stage={config.stage}\n")
    dispatcher = McpDispatcher(engine)
    try:
        if args.transport == "stdio":
            run_stdio_server(dispatcher)
            return 0

        if not (args.auth_token or "").strip():
            sys.stderr.write("[HAGUKI MCP Error] HTTP mode requires a non-empty --auth-token (or HAGUKI_AUTH_TOKEN).\n")
            return 2

        httpd = create_http_server(
            dispatcher,
            host=args.host,
            port=args.port,
            auth_token=args.auth_token,
            allowed_origins=args.allowed_origin,
            allowed_hosts=args.allowed_host,
        )
        httpd.serve_forever()
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        engine.close()


if __name__ == "__main__":
    raise SystemExit(main())
