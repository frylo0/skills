#!/usr/bin/env python3
"""Thin entry point. All logic lives in statoc/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from statoc.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
