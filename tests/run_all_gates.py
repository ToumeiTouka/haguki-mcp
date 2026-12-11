#!/usr/bin/env python3
"""Master 4-Stage Gated Verification Runner (21 Suites) for HAGUKI MCP v1.0.0."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_stage1_foundation import run_gate1
from test_stage2_attend_fo import run_gate2
from test_stage3_growth_curiosity import run_gate3
from test_stage4_release_gates import run_gate4


def main() -> int:
    t0 = time.perf_counter()
    print("=== STAGE 1 GATE: FOUNDATION, ALIAS RECALL, ROLES, TIMELINE & SECURITY ===")
    run_gate1()
    print("\n=== STAGE 2 GATE: SPONTANEOUS RECALL HOOK, FO 1+3 & 2-WINDOW PRIMING ===")
    run_gate2()
    print("\n=== STAGE 3 GATE: 3,000-TURN CO-OCCURRENCE GROWTH & CURIOSITY LOOP ===")
    run_gate3()
    print("\n=== STAGE 4 GATE: BOARD DOMAINS, MULTI-WINDOW SYNC & BUDGET INVARIANTS (21 SUITES) ===")
    run_gate4()
    elapsed = round(time.perf_counter() - t0, 3)
    print(f"\nALL 4 STAGES (21/21 GATED SUITES) PASSED CLEANLY in {elapsed}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
