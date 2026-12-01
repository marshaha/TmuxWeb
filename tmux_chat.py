#!/usr/bin/env python3
"""Compatibility entry point for scripts/tmux_chat.py."""
import sys
from scripts import tmux_chat

if __name__ == "__main__":
    raise SystemExit(tmux_chat.main())

sys.modules[__name__] = tmux_chat
