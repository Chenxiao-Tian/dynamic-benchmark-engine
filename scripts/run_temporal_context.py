#!/usr/bin/env python3
"""Run the independently versioned Context-only temporal demonstration."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from totem_bench.temporal_eval import main

if __name__ == "__main__":
    raise SystemExit(main())
