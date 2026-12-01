#!/usr/bin/env python3
"""Compatibility entry point for scripts/mcp_server.py."""
import sys
from scripts import mcp_server

if __name__ == "__main__":
    raise SystemExit(mcp_server.main())

sys.modules[__name__] = mcp_server
