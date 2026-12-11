#!/usr/bin/env python3
"""Gate 3 Verification Suite: Stage 3 Curiosities & 3,000-Turn Co-occurrence Turnover Simulation."""

from __future__ import annotations

import json
import random
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
MCP_ROOT = Path(__file__).resolve().parent.parent
if str(MCP_ROOT) not in sys.path:
    sys.path.insert(0, str(MCP_ROOT))

from haguki_core.config import HagukiConfig
from haguki_core.engine import HagukiEngine


def g3_01_curiosity_no_spam_and_no_false_close() -> dict:
    with tempfile.TemporaryDirectory(prefix="hgk_g3_01_") as tmp:
        eng = HagukiEngine(HagukiConfig.create(profile="claude", memory_dir=tmp, stage=3))

        # 1. 40 empty-DB misses must create ZERO open_gaps!
        for i in range(40):
            eng.attend(focus=f"まだ覚えていない話題{i} 未知素材{i}")
        assert len(eng.storage.list_open_gaps(limit=50)) == 0, "Empty misses spammed open_gaps!"

        # 2. 3-miss streak on a known registered concept surfaces `repeated_miss_concepts` suggestion
        eng.upsert_concept(canonical_name="未定仕様X", domain="structural")
        sug = []
        for _ in range(3):
            att = eng.attend(focus=["未定仕様X"])
            sug = att["server_signals"]["repeated_miss_concepts"]
        assert "未定仕様X" in sug

        # 3. Register 10 explicit questions, then record 10 NON-ANSWERS with the exact same words!
        gap_ids = []
        for i in range(10):
            cname = f"検証項目_{i}"
            eng.upsert_concept(canonical_name=cname)
            att_q = eng.attend(
                focus=[cname],
                unanswered_question=f"{cname}の数値はいくつに設定するか？",
            )
            gap_ids.append(att_q["server_signals"]["registered_gap"]["gap_id"])

        assert len(eng.storage.list_open_gaps(limit=50)) == 10

        # Record non-answers ("質問した・まだ決めていない") -> 0/10 may auto-close, while maybe_resolves hints!
        hinted = 0
        for i in range(10):
            cname = f"検証項目_{i}"
            rec_non = eng.record_episode(
                content=f"担当者が{cname}の数値はいくつに設定するか質問した。まだ決めていない。",
                concepts=[cname],
            )
            if any(m["gap_id"] == gap_ids[i] for m in rec_non["maybe_resolves"]):
                hinted += 1

        still_open = len(eng.storage.list_open_gaps(limit=50))
        assert still_open == 10, f"False auto-close occurred on non-answer! still_open={still_open}/10"
        assert hinted == 10, f"maybe_resolves failed to hint matching open_gaps: {hinted}/10"

        # Now LLM explicitly closes via `resolves_gap_id` on real answers!
        for i in range(10):
            cname = f"検証項目_{i}"
            eng.record_episode(
                content=f"{cname}は 42.0 に決定した。",
                concepts=[cname],
                resolves_gap_id=gap_ids[i],
            )
        assert len(eng.storage.list_open_gaps(limit=50)) == 0
        eng.close()

    return {"passed": True, "false_closes_on_non_answers": "0/10", "explicit_llm_closes": "10/10"}


def g3_02_3000_turn_partner_turnover_and_stability_simulation() -> dict:
    """Long-horizon 3,000-turn co-occurrence turnover simulation:
    - Turns 1..1500: hub concept co-occurs with Partner Set A (32 concepts) + 20% one-off noise concepts.
    - Turns 1501..3000: complete partner turnover to Partner Set B (16 new recurring partners) + 20% one-off noise!
    Checks:
      1. Set B partners are NOT frozen out by Set A's 32 slots (3-tier 12 Core + 14 Active + 6 Nursery).
      2. Unrelated query false-fire rate does NOT drift up between turn 300 and turn 3,000.
      3. open_gaps stays strictly <= 32.
      4. Engine restart returns identical recall results.
    """
    rng = random.Random(20261210)
    unseen_probes = [f"完全無関係プローブ語彙_{k}_銀河鉄道" for k in range(30)]

    with tempfile.TemporaryDirectory(prefix="hgk_g3_02_") as tmp:
        cfg = HagukiConfig.create(profile="gemini", memory_dir=tmp, stage=3)
        eng = HagukiEngine(cfg)
        eng.upsert_concept(canonical_name="中心概念ハブ", domain="conceptual")

        set_a = [f"前半相棒A_{i:02d}" for i in range(32)]
        set_b = [f"後半新相棒B_{i:02d}" for i in range(16)]

        false_fires_early = 0
        false_fires_late = 0

        cur = eng.storage._conn.cursor()
        hub_cid, _ = eng.storage._ensure_concept_in_tx(cur, "中心概念ハブ", ts=1_700_000_000.0)
        a_cids = [eng.storage._ensure_concept_in_tx(cur, name, ts=1_700_000_000.0)[0] for name in set_a]
        b_cids = [eng.storage._ensure_concept_in_tx(cur, name, ts=1_700_000_000.0)[0] for name in set_b]

        base_ts = 1_700_000_000.0
        for turn in range(1, 3001):
            ts = base_ts + turn * 10.0
            if rng.random() < 0.20:
                cur.execute("BEGIN IMMEDIATE;")
                noise_cid, _ = eng.storage._ensure_concept_in_tx(cur, f"単発ノイズ_{turn}", ts=ts)
                eng.storage._record_co_occurrences_in_tx(cur, [hub_cid, noise_cid], ts)
                cur.execute("COMMIT;")
            else:
                pool = a_cids if turn <= 1500 else b_cids
                partner = rng.choice(pool)
                cur.execute("BEGIN IMMEDIATE;")
                eng.storage._record_co_occurrences_in_tx(cur, [hub_cid, partner], ts)
                cur.execute("COMMIT;")

            if turn % 75 == 0:
                p_name = rng.choice(set_a if turn <= 1500 else set_b)
                eng.record_episode(
                    content=f"ターン{turn}の実験記録: 中心概念ハブと {p_name} の結合検証ログ",
                    concepts=["中心概念ハブ", p_name],
                    now=ts,
                )
                eng.attend(
                    focus=["中心概念ハブ", p_name],
                    unanswered_question=f"ターン{turn}の未解決疑問: {p_name} の最適値は？",
                    now=ts,
                )

            if turn == 300:
                false_fires_early = sum(
                    1 for q in unseen_probes if eng.attend(focus=q, update_priming=False, now=ts)["data"]["focal"] is not None
                )

        false_fires_late = sum(
            1 for q in unseen_probes if eng.attend(focus=q, update_priming=False, now=base_ts + 40000)["data"]["focal"] is not None
        )

        d_hub = eng.query_dictionary(concept_ref="中心概念ハブ", limit=40)
        neighbor_names = {
            e["dst_name"] if e["src_name"] == "中心概念ハブ" else e["src_name"]
            for e in d_hub["edges"]
        }
        set_b_present = len(neighbor_names & set(set_b))
        open_gap_count = len(eng.storage.list_open_gaps(now=base_ts + 40000, limit=100))

        pre_restart = eng.attend(focus="中心概念ハブ 後半新相棒B_01", update_priming=False)
        eng.close()

        eng_reopened = HagukiEngine(cfg)
        post_restart = eng_reopened.attend(focus="中心概念ハブ 後半新相棒B_01", update_priming=False)
        eng_reopened.close()

    assert len(d_hub["edges"]) <= 32, f"Exceeded 32 auto-link cap: {len(d_hub['edges'])}"
    assert set_b_present == 16, f"Nursery slots failed to admit all 16 new recurring Set B partners! got {set_b_present}/16"
    assert false_fires_early == 0 and false_fires_late == 0, f"False fire drift: {false_fires_early} -> {false_fires_late}"
    assert open_gap_count <= 32, f"open_gaps exceeded 32 cap: {open_gap_count}"
    assert pre_restart["data"]["focal"]["frame_id"] == post_restart["data"]["focal"]["frame_id"]

    return {
        "passed": True,
        "turns_simulated": 3000,
        "new_setB_partners_in_32_slots": f"{set_b_present}/16",
        "false_fires_turn300_vs_3000": f"{false_fires_early}->{false_fires_late}",
        "open_gaps_capped_at": open_gap_count,
        "restart_deterministic": True,
    }


def run_gate3() -> None:
    tests = [
        ("G3_01_Curiosity_NoSpam_And_NoFalseClose", g3_01_curiosity_no_spam_and_no_false_close),
        ("G3_02_3000Turn_Turnover_And_Stability", g3_02_3000_turn_partner_turnover_and_stability_simulation),
    ]
    for name, fn in tests:
        res = fn()
        print(f"[GATE-3 PASS] {name}: {json.dumps(res, ensure_ascii=False)}")


if __name__ == "__main__":
    run_gate3()
