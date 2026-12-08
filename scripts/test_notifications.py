#!/usr/bin/env python3
"""CLI entry point for the standalone, operator-run notification test tool."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from notification_test_tool import main

if __name__ == '__main__':
    raise SystemExit(main())
