#!/usr/bin/env python3
"""Compatibility entry point for scripts/mailbox.py."""
import sys
from scripts import mailbox

if __name__ == "__main__":
    raise SystemExit(mailbox.main())

sys.modules[__name__] = mailbox
