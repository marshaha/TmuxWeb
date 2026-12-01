#!/usr/bin/env python3
"""Compatibility entry point for scripts/relay_client.py."""
import sys
from scripts import relay_client

if __name__ == "__main__":
    raise SystemExit(relay_client.main())

sys.modules[__name__] = relay_client
