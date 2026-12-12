#!/usr/bin/env python3
"""Transport example only: fixture interpreter, NOT a real Totem adapter.

Replace build_context(world) with your authenticated Totem connector.
Keep stdout reserved for a single Context JSON object; log to stderr.
"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from totem_bench.scenarios import build_context

world = json.load(sys.stdin)
json.dump(build_context(world, 'reference'), sys.stdout, ensure_ascii=False)
sys.stdout.write('\n')
