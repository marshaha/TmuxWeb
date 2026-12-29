#!/usr/bin/env python3
"""Probe every free translation provider; run on every regression.

Prints one line per provider. Exit status is non-zero only when the
default fallback provider (google2) is unreachable, so a single dead
unofficial endpoint is reported without masking real regressions.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from plugins.translate import free  # noqa: E402


def main():
    results = asyncio.run(free.probe_all())
    for name in free.PROVIDERS:
        ok, detail = results[name]
        print(f"free-translate {name}: {'ok' if ok else 'FAIL'} {detail}")
    return 0 if results[free.DEFAULT_PROVIDER][0] else 1


if __name__ == "__main__":
    sys.exit(main())
