#!/usr/bin/env python3
"""Universal Per-Turn Spontaneous Recall CLI Hook Script (`hooks/haguki_hook.py`) — v1.0.0."""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

MCP_ROOT = Path(__file__).resolve().parent.parent
if str(MCP_ROOT) not in sys.path:
    sys.path.insert(0, str(MCP_ROOT))

from haguki_core.hook_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
