"""Closed-Loop Cognitive Retrieval, Body-Floor Budget Enforcement, Subject-Less Follow-Up & Lossless Scoped Delta Engine for HAGUKI MCP v1.0.0.

Key Mechanisms:
- Body-Floor + Body-First Character Budget: Reserves a JSON-escaped minimum body floor (`max_chars // 3`
  at normal budgets) before trimming `active_curiosities`, `maybe_resolves`, or `recent_updates_since_last_turn`,
  omits duplicate `question` strings in `maybe_resolves` when already listed in `active_curiosities`, and runs a
  universal binary-search refill pass on both `focal["content"]` and truncated curiosity questions so freed space
  is never wasted and control-character-heavy bodies never drop metadata fields.
- Lossless Deferred Cursor Advance & Pending Count Visibility: Runs `_enforce_char_budget` against the exact
  outer envelope budget BEFORE `save_session_priming`, advancing `last_notified_int_id` ONLY past updates that
  actually survived inside `recent_updates_since_last_turn` while retaining `more_pending_updates` (exact SQL count
  even above 128 items) whenever update items are deferred under small `< 500` caps.
- Fail-Safe Cross-Window Invalidation: Excludes only exact same-session `writer_session_id` so `user_stated`
  corrections from hook-less sibling windows are always delivered.
- Linguistic Tense/Deixis Follow-Up Separation: Excludes wall-clock checks ("いま何時？", "いま何分？"), proximal
  deixis ("これ何？"), and present/future proposals ("それでいい？", "時間ある？") while capping passive-hook
  `context_followup` to 1 emission per focal hit.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
import time
from typing import Any

sys.dont_write_bytecode = True

from .config import HagukiConfig, normalize_filter_domain
from .storage import VALID_ROLES, HagukiStorage, _iso_utc
from .tokenizer import (
    extract_index_tokens,
    find_safe_aliases_in_text,
    match_and_mask_safe_aliases,
    normalize_alias_key,
)

_ANAPHORIC_OR_INTERROGATIVE_RE = re.compile(
    r"(\?|？|いつ|何|なに|どこ|だれ|誰|どれ|どっち|どちら|どう|なぜ|なんで|いくら|いくつ|"
    r"あれ|それ|さっき|前に|前回|次回|結局|もう一回|もう一度|教えて|だっけ|たっけ|when|what|where|which|who|how)",
    re.IGNORECASE,
)

_SMALL_TALK_BLOCK_RE = re.compile(
    r"(?:^\s*(?:いま|今)\s*何(?:時|分|日|曜)|"
    r"^\s*(?:今日|明日|昨日|今年|今月|今週)|"
    r"(?:どうすれば|それで|どっちが|どちらが)\s*(?:いい|良い)|"
    r"(?:結局|じゃあ|それじゃ)?\s*どう(?:する|しよう|しましょう)\s*(?:の|かな|かしら)?\s*[？\?]?\s*$|"
    r"^\s*(?:これ|ここ)\s*(?:何|なに|どこ)|"
    r"^\s*(?:時間|予定|暇)\s*(?:ある|ありますか|大丈夫)|"
    r"^\s*(?:もう一回|もう一度)\s*(?:やる|やろう|試す)|"
    r"^\s*(?:なんで|なぜ)\s*そうなる|"
    r"^\s*(?:何してる|どうした|何かあった|何か用|どう思う|大丈夫そう|問題ない|聞こえてる|手伝って|準備できた))",
    re.IGNORECASE,
)

_ELLIPTICAL_FILLER_TERMS = sorted(
    [
        "言っていた", "話していた", "聞いていた", "書いていた", "決まってる", "決まっている",
        "合っている", "だったっけ", "にしたっけ", "について", "に関して", "ちなみに", "ところで",
        "もう一回", "もう一度", "開始時刻", "終了時刻", "締め切り", "連絡先", "設定値",
        "担当者", "参加者", "何曜日", "何時間", "何分間", "何時頃", "何時ごろ", "でしょう",
        "言ってた", "話してた", "聞いてた", "書いてた", "決まった", "変わった", "始まった", "終わった",
        "合ってる", "確定した", "決定した", "参加する", "準備する",
        "それで", "じゃあ", "さっき", "どっち", "どちら", "いくつ", "いくら", "なんで", "くらい", "ぐらい",
        "だっけ", "たっけ", "始まる", "始める", "終わる", "終わり", "なった", "決まる", "決めた", "動かす", "変わる", "変えた",
        "あった", "だった", "教えて", "でした", "ました", "ですか", "ますか", "かしら", "だろう",
        "では", "なら", "結局", "いま", "あと", "前に", "あれ", "それ", "どれ", "どこ", "だれ", "なに", "いつ", "どう", "なぜ",
        "から", "まで", "より", "だけ", "ほど", "とか", "って", "です", "ます", "かな", "なの", "んだ", "のだ", "っけ", "やつ",
        "のは", "ので", "のに", "ごろ", "辺り", "あたり", "でやる", "もう", "やる", "くる", "いく", "いる", "ある",
        "何時", "何分", "何日", "何曜", "何月", "何年", "何秒", "何個", "何件", "何人", "何回", "何番",
        "時間", "時刻", "予定", "日時", "曜日", "場所", "料金", "値段", "費用", "金額", "担当", "条件", "詳細",
        "理由", "結果", "中身", "内容", "続き", "変更", "訂正", "確認", "開始", "終了",
        "次回", "前回", "毎回", "毎週", "毎月", "最初", "最後", "確定", "決定", "参加", "準備", "連絡", "期限", "締切",
        "対象", "設定", "上限", "下限", "番号", "記録",
        "なる", "動く", "合って", "話す", "聞く", "書く", "した",
        "今", "誰", "何", "件", "頃", "時",
        "where", "which", "when", "what", "time", "status", "who", "how",
    ],
    key=len,
    reverse=True,
)
_ELLIPTICAL_FILLER_RE = re.compile(
    "(?:" + "|".join(re.escape(t) for t in _ELLIPTICAL_FILLER_TERMS) + ")",
    re.IGNORECASE,
)


def _is_truly_subjectless_followup(focus_text: str, matched_cids: set[str]) -> bool:
    """True ONLY when the query is an anaphoric/slot memory follow-up with zero independent topic nouns."""
    if matched_cids or not focus_text:
        return False
    if _SMALL_TALK_BLOCK_RE.search(focus_text):
        return False
    if not _ANAPHORIC_OR_INTERROGATIVE_RE.search(focus_text):
        return False
    stripped = _ELLIPTICAL_FILLER_RE.sub(" ", focus_text)
    rem_pins, _ = extract_index_tokens(stripped, is_query=True)
    return len(rem_pins) == 0


def _chunked(seq: list[Any], size: int = 400) -> list[list[Any]]:
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _prefix_len_for_json_budget(text: str, target_json_chars: int) -> int:
    """Return the largest prefix length `k` of `text` whose JSON-escaped content length is `<= target_json_chars`."""
    if target_json_chars <= 0 or not text:
        return 0
    init_k = min(len(text), target_json_chars)
    if len(json.dumps(text[:init_k], ensure_ascii=False)) - 2 <= target_json_chars:
        return init_k
    lo, hi, best = 0, init_k, 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if len(json.dumps(text[:mid], ensure_ascii=False)) - 2 <= target_json_chars:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return best


class HagukiEngine:
    """Stateless-index (SQLite-backed) closed-loop cognitive memory engine."""

    def __init__(self, config: HagukiConfig) -> None:
        self.config = config
        self.storage = HagukiStorage(config)
        self._initialized_sessions: set[str] = set()

    def close(self) -> None:
        self.storage.close()

    def upsert_concept(self, **kwargs: Any) -> dict[str, Any]:
        return self.storage.upsert_concept(**kwargs)

    def merge_concepts(self, *, keep_concept: str, merge_concept: str) -> dict[str, Any]:
        return self.storage.merge_concepts(keep_concept=keep_concept, merge_concept=merge_concept)

    def link_concepts(self, **kwargs: Any) -> dict[str, Any]:
        return self.storage.mutate_concept_link(**kwargs)

    def query_dictionary(self, **kwargs: Any) -> dict[str, Any]:
        return self.storage.query_dictionary(**kwargs)

    def step_timeline(self, **kwargs: Any) -> dict[str, Any]:
        return self.storage.step_timeline(**kwargs)

    def resolve_gap(self, **kwargs: Any) -> dict[str, Any]:
        return self.storage.resolve_gap(**kwargs)

    def record_episode(self, **kwargs: Any) -> dict[str, Any]:
        return self.storage.record_episode(**kwargs)

    def attend(
        self,
        *,
        focus: str | list[str],
        role_filter: dict[str, str] | None = None,
        domain_filter: str | list[str] | None = None,
        unanswered_question: str | None = None,
        session_id: str = "default_window",
        max_chars: int | None = None,
        is_first_turn: bool = False,
        update_priming: bool = True,
        passive_hook: bool = False,
        is_hook_session: bool = False,
        envelope_overhead: int = 0,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Execute one closed-loop cognitive attention cycle."""
        ts = time.time() if now is None else float(now)

        if max_chars is not None:
            mc_int = int(max_chars)
            if mc_int < self.config.min_max_chars:
                raise ValueError(f"max_chars must be >= {self.config.min_max_chars}, got {mc_int}")
            char_budget = min(self.config.hard_max_chars, mc_int)
        else:
            char_budget = self.config.default_mcp_max_chars

        inner_budget = max(70, char_budget - max(0, int(envelope_overhead)))

        explicit_terms: list[str] = []
        if isinstance(focus, str):
            focus_text = focus.strip()
            if not focus_text:
                raise ValueError("focus must be a non-empty string")
        elif isinstance(focus, list):
            if not focus:
                raise ValueError("focus list must not be empty")
            if len(focus) > 64:
                raise ValueError(f"focus list exceeds maximum of 64 items (got {len(focus)})")
            if not all(isinstance(x, str) for x in focus):
                raise TypeError("All items in focus list must be strings")
            explicit_terms = [x.strip() for x in focus if x.strip()]
            if not explicit_terms:
                raise ValueError("focus list must contain at least one non-empty string")
            focus_text = " ".join(explicit_terms)
        else:
            raise TypeError("focus must be a string or a list of strings")

        if len(focus_text) > 16000:
            focus_text = focus_text[:16000]

        if role_filter is not None:
            if not isinstance(role_filter, dict):
                raise TypeError("role_filter must be an object mapping role -> concept string")
            bad_r = set(role_filter.keys()) - VALID_ROLES
            if bad_r:
                raise ValueError(f"Invalid role_filter keys {sorted(bad_r)}; allowed: {sorted(VALID_ROLES)}")
            for rk, rv in role_filter.items():
                if not isinstance(rv, str):
                    raise TypeError(f"role_filter value for '{rk}' must be a string")

        req_domains: set[str] | None = None
        if domain_filter is not None:
            if isinstance(domain_filter, str):
                req_domains = {normalize_filter_domain(domain_filter)}
            elif isinstance(domain_filter, list) and all(isinstance(x, str) for x in domain_filter):
                if not domain_filter:
                    raise ValueError("domain_filter list must not be empty")
                req_domains = {normalize_filter_domain(x) for x in domain_filter}
            else:
                raise TypeError("domain_filter must be a domain string or list of domain strings")

        conn = self.storage._conn
        total_frames = int(conn.execute("SELECT COUNT(*) FROM frames WHERE superseded_by IS NULL").fetchone()[0])
        avg_dl = float(
            conn.execute("SELECT COALESCE(AVG(doc_pin_len), 12.0) FROM frames WHERE superseded_by IS NULL").fetchone()[0]
        )

        alias_map = self.storage.load_alias_map()
        matched_cids, residual_text = match_and_mask_safe_aliases(focus_text, alias_map)
        q_pins, fts_phrases = extract_index_tokens(residual_text, is_query=True)

        for k_dup in [k for k in q_pins if (k.startswith("kj2:") and f"kj:{k[4:]}" in q_pins) or (k.startswith("kk2:") and f"kk:{k[4:]}" in q_pins)]:
            q_pins.pop(k_dup, None)

        for term in explicit_terms:
            cid_direct = self.storage.resolve_concept_id(term)
            if cid_direct:
                matched_cids.add(cid_direct)
            else:
                anorm = normalize_alias_key(term)
                if anorm in alias_map:
                    matched_cids.update(alias_map[anorm])

        if len(focus_text) == 1:
            anorm1 = normalize_alias_key(focus_text)
            if anorm1 in alias_map:
                matched_cids.update(alias_map[anorm1])
            crow = conn.execute("SELECT concept_id FROM concepts WHERE canonical_name = ?", (focus_text,)).fetchone()
            if crow:
                matched_cids.add(str(crow["concept_id"]))
            if matched_cids:
                q_pins.pop(f"kj1:{focus_text.lower()}", None)
                q_pins.pop(f"id:{focus_text.lower()}", None)

        equiv_groups: list[tuple[str, float, set[str]]] = []
        covered_by_group: set[str] = set()

        for cid in sorted(matched_cids):
            alt_pins: set[str] = {f"cid:{cid}"}
            al_rows = conn.execute(
                "SELECT raw_alias FROM concept_aliases WHERE concept_id = ?", (cid,)
            ).fetchall()
            for ar in al_rows:
                raw_al = str(ar["raw_alias"])
                apins, afts = extract_index_tokens(raw_al, is_query=True)
                for pk in apins.keys():
                    if len(raw_al) >= 2 and pk.startswith(("kj1:", "kj2:", "kk2:")):
                        continue
                    alt_pins.add(pk)
                    covered_by_group.add(pk)
                for fp in afts:
                    fts_phrases.append(fp)
            equiv_groups.append((f"concept:{cid}", 8.0, alt_pins))

        required_role_cids: dict[str, set[str]] = {}
        if role_filter:
            for r_key, r_val in role_filter.items():
                rv_s = r_val.strip()
                if not rv_s:
                    continue
                rcid = self.storage.resolve_concept_id(rv_s)
                anorm = normalize_alias_key(rv_s)
                cands = {rcid} if rcid else set(alias_map.get(anorm, []))
                if not cands:
                    required_role_cids[r_key] = {"__nonexistent__"}
                else:
                    required_role_cids[r_key] = cands
                    matched_cids.update(cands)
                    for c_id in cands:
                        q_pins[f"role:{r_key}:{c_id}"] = 3.5

        standalone_pins: dict[str, float] = {
            pk: pw for pk, pw in q_pins.items() if pk not in covered_by_group
        }

        priming_c1: dict[str, float] = {}
        priming_c2: dict[str, float] = {}
        next_ctx: dict[str, float] = {}
        door_factor = 1.0
        already_shown_in_db = False
        has_existing_session_row = False
        prev_last_focal_fid: str | None = None
        prev_focal_age = 0
        prev_followup_count = 0
        seen_cids: list[str] = []
        seen_fids: list[str] = []
        prev_notified_int_id = self.storage.current_max_int_id()

        if self.config.stage >= 2:
            pstate = self.storage.load_session_priming(
                session_id,
                now=ts,
            )
            priming_c1 = {str(k): float(v) for k, v in pstate.get("c1", {}).items()}
            priming_c2 = {str(k): float(v) for k, v in pstate.get("c2", {}).items()}
            prev_ctx = {str(k): float(v) for k, v in pstate.get("ctx", {}).items()}
            already_shown_in_db = bool(pstate.get("curiosities_shown", False))
            has_existing_session_row = bool(pstate.get("has_existing_row", False))
            prev_last_focal_fid = pstate.get("last_focal_fid")
            prev_focal_age = int(pstate.get("focal_age", 0))
            prev_followup_count = int(pstate.get("followup_count", 0))
            seen_cids = [str(x) for x in pstate.get("seen_cids", [])]
            seen_fids = [str(x) for x in pstate.get("seen_fids", [])]
            prev_notified_int_id = int(pstate.get("last_notified_int_id", prev_notified_int_id))

            curr_vec: dict[str, float] = {k: v for k, v in standalone_pins.items()}
            for glabel, gw, _alts in equiv_groups:
                curr_vec[glabel] = gw
            door_factor, next_ctx = self._compute_door_step(prev_ctx, curr_vec)
            if update_priming:
                step1 = self.config.gamma_c1 * door_factor
                step2 = self.config.gamma_c2 * door_factor
                priming_c1 = {k: v * step1 for k, v in priming_c1.items() if v * step1 >= 0.05}
                priming_c2 = {k: v * step2 for k, v in priming_c2.items() if v * step2 >= 0.05}

        gap_pressure_by_cid: dict[str, float] = {}
        open_gaps_list = self.storage.list_open_gaps(now=ts, limit=32) if self.config.stage >= 3 else []
        for g in open_gaps_list:
            gp = float(g["effective_pressure"])
            for gcid in g["concept_ids"]:
                if gp > gap_pressure_by_cid.get(gcid, 0.0):
                    gap_pressure_by_cid[gcid] = gp

        all_lookup_pins = sorted(
            set(standalone_pins.keys()) | {ap for _gl, _gw, alts in equiv_groups for ap in alts}
        )

        frame_pin_hits: dict[int, dict[str, float]] = {}
        pin_df: dict[str, int] = {}

        for batch in _chunked(all_lookup_pins, 400):
            ph = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"SELECT pin, int_id, tf_q FROM short_pins WHERE pin IN ({ph})",
                batch,
            ).fetchall()
            for r in rows:
                p = str(r["pin"])
                iid = int(r["int_id"])
                frame_pin_hits.setdefault(iid, {})[p] = float(r["tf_q"]) / 100.0
                pin_df[p] = pin_df.get(p, 0) + 1

        fts_unique = sorted({fp.replace('"', "") for fp in fts_phrases if len(fp.replace('"', "")) >= 3})[:16]
        fts_hit_iids: dict[int, int] = {}
        if fts_unique:
            fts_expr = " OR ".join(f'"{fp}"' for fp in fts_unique)
            try:
                frows = conn.execute(
                    "SELECT rowid FROM frames_fts WHERE frames_fts MATCH ? LIMIT 64",
                    (fts_expr,),
                ).fetchall()
                for fr in frows:
                    iid = int(fr["rowid"])
                    fts_hit_iids[iid] = fts_hit_iids.get(iid, 0) + 1
            except sqlite3.OperationalError:
                pass

        n_eff = max(1, total_frames)
        weighted_standalone: dict[str, float] = {}
        for pk, q_tf in standalone_pins.items():
            df = pin_df.get(pk, 0)
            idf = math.log((n_eff + 1.0) / (df + 1.0)) + 1.0
            weighted_standalone[pk] = q_tf * idf

        weighted_groups: list[tuple[float, set[str]]] = []
        for _glabel, base_w, alts in equiv_groups:
            cid_pins = [ap for ap in alts if ap.startswith("cid:")]
            if cid_pins and pin_df.get(cid_pins[0], 0) > 0:
                g_df = pin_df[cid_pins[0]]
            else:
                g_df = min(n_eff, max((pin_df.get(ap, 0) for ap in alts), default=0))
            idf = math.log((n_eff + 1.0) / (g_df + 1.0)) + 1.0
            weighted_groups.append((base_w * idf, alts))

        q_denom = sum(weighted_standalone.values()) + sum(gw for gw, _a in weighted_groups)

        candidate_raw_iids = set(frame_pin_hits.keys()) | set(fts_hit_iids.keys())
        resolved_candidates: dict[str, dict[str, Any]] = {}

        if q_denom > 0.0 and candidate_raw_iids:
            raw_meta: dict[int, sqlite3.Row] = {}
            for ibatch in _chunked(sorted(candidate_raw_iids), 400):
                ph = ",".join("?" for _ in ibatch)
                for r in conn.execute(f"SELECT * FROM frames WHERE int_id IN ({ph})", ibatch).fetchall():
                    raw_meta[int(r["int_id"])] = r

            for raw_iid in candidate_raw_iids:
                r_raw = raw_meta.get(raw_iid)
                if r_raw is None:
                    continue
                doc_len = max(1, int(r_raw["doc_pin_len"]))
                hits = frame_pin_hits.get(raw_iid, {})

                num = 0.0
                for pk, w_q in weighted_standalone.items():
                    tf_d = hits.get(pk)
                    if tf_d is not None:
                        num += w_q * self._bm25_unit(tf_d, doc_len, avg_dl)

                for gw, alts in weighted_groups:
                    best_u = 0.0
                    for ap in alts:
                        tf_d = hits.get(ap)
                        if tf_d is not None:
                            u = self._bm25_unit(tf_d, doc_len, avg_dl)
                            if u > best_u:
                                best_u = u
                    num += gw * best_u

                if num == 0.0 and raw_iid in fts_hit_iids and fts_unique:
                    raw_body = f"{r_raw['title']}\n{r_raw['content']}".lower()
                    matched_sub = sum(1 for fp in fts_unique if fp in raw_body)
                    s_match = 0.45 * (matched_sub / len(fts_unique))
                else:
                    s_match = num / q_denom

                min_possible_gate = (
                    self.config.theta_peripheral if self.config.stage >= 2 else self.config.theta_focal
                )
                if s_match < min_possible_gate:
                    continue

                if r_raw["superseded_by"] is None:
                    active_row, forwarded_from = r_raw, []
                else:
                    active_row, forwarded_from = self.storage.resolve_active_frame_chain(str(r_raw["frame_id"]))
                act_fid = str(active_row["frame_id"])

                slot_rows = conn.execute(
                    """
                    SELECT s.role, s.concept_id, c.domain, c.domains_json
                    FROM frame_slots s
                    LEFT JOIN concepts c ON c.concept_id = s.concept_id
                    WHERE s.frame_id = ?
                    """,
                    (act_fid,),
                ).fetchall()
                act_cids = {str(sr["concept_id"]) for sr in slot_rows}

                if req_domains:
                    frame_doms: set[str] = set()
                    for sr in slot_rows:
                        if sr["domains_json"]:
                            frame_doms.update(json.loads(sr["domains_json"]))
                        elif sr["domain"]:
                            frame_doms.add(str(sr["domain"]))
                    if not (frame_doms & req_domains):
                        continue

                if required_role_cids:
                    role_ok = True
                    for rk, req_set in required_role_cids.items():
                        if not any(str(sr["role"]) == rk and str(sr["concept_id"]) in req_set for sr in slot_rows):
                            role_ok = False
                            break
                    if not role_ok:
                        continue

                p_star = 0.0
                g_star = 0.0
                if self.config.stage >= 2:
                    for c_id in act_cids:
                        p_val = min(1.0, priming_c1.get(c_id, 0.0) + 0.6 * priming_c2.get(c_id, 0.0))
                        if p_val > p_star:
                            p_star = p_val
                        g_val = gap_pressure_by_cid.get(c_id, 0.0)
                        if g_val > g_star:
                            g_star = g_val

                age_days = max(0.0, (ts - float(active_row["recorded_at"])) / 86400.0)
                r_eff = math.exp(-age_days / (self.config.tau_base_days * max(1.0, float(active_row["stability"]))))

                s_total = (
                    s_match
                    + self.config.alpha_prime_tie * min(s_match, p_star)
                    + self.config.alpha_ret_tie * r_eff
                )

                prev = resolved_candidates.get(act_fid)
                if prev is None or s_total > prev["total_score"]:
                    merged_fwd = forwarded_from or (prev["forwarded_from"] if prev else [])
                    resolved_candidates[act_fid] = {
                        "row": active_row,
                        "cids": act_cids,
                        "match_score": round(float(s_match), 4),
                        "priming": round(float(p_star), 4),
                        "gap_pressure": round(float(g_star), 4),
                        "total_score": round(float(s_total), 4),
                        "forwarded_from": merged_fwd,
                    }
                elif forwarded_from and not prev["forwarded_from"]:
                    prev["forwarded_from"] = forwarded_from

        focal_eligible = [
            c for c in resolved_candidates.values() if c["match_score"] >= self.config.theta_focal
        ]
        focal_eligible.sort(
            key=lambda c: (c["total_score"], c["match_score"], int(c["row"]["int_id"])),
            reverse=True,
        )

        primed_peripheral_only: list[dict[str, Any]] = []
        if self.config.stage >= 2:
            primed_peripheral_only = [
                c for c in resolved_candidates.values()
                if self.config.theta_peripheral <= c["match_score"] < self.config.theta_focal
                and max(c["priming"], c["gap_pressure"]) >= self.config.prime_gate_min
            ]
            primed_peripheral_only.sort(
                key=lambda c: (c["total_score"], c["priming"], int(c["row"]["int_id"])),
                reverse=True,
            )

        focal_out: dict[str, Any] | None = None
        peripheral_out: list[dict[str, Any]] = []
        focal_preview_budget = max(200, inner_budget - 140)

        next_last_focal_fid: str | None = prev_last_focal_fid
        next_focal_age = prev_focal_age
        next_followup_count = prev_followup_count

        if focal_eligible:
            top = focal_eligible[0]
            f_row = top["row"]
            focal_out = self.storage.format_frame_dict(
                f_row, full_content=False, preview_chars=focal_preview_budget
            )
            t_cap = self.config.max_frame_title_chars
            if isinstance(focal_out.get("title"), str) and len(focal_out["title"]) > t_cap:
                focal_out["title"] = focal_out["title"][: t_cap - 1] + "…"
            focal_out["match_score"] = top["match_score"]
            focal_out["total_score"] = top["total_score"]
            focal_out["priming"] = top["priming"]
            if top["forwarded_from"]:
                focal_out["forwarded_from"] = top["forwarded_from"]

            next_last_focal_fid = str(f_row["frame_id"])
            next_focal_age = 0
            next_followup_count = 0

            ep_id = str(f_row["episode_id"])
            seq_no = int(f_row["seq_no"])
            prev_fr = conn.execute(
                """
                SELECT frame_id, seq_no, event_time, title FROM frames
                WHERE episode_id = ? AND superseded_by IS NULL AND seq_no < ?
                ORDER BY seq_no DESC LIMIT 1
                """,
                (ep_id, seq_no),
            ).fetchone()
            next_fr = conn.execute(
                """
                SELECT frame_id, seq_no, event_time, title FROM frames
                WHERE episode_id = ? AND superseded_by IS NULL AND seq_no > ?
                ORDER BY seq_no ASC LIMIT 1
                """,
                (ep_id, seq_no),
            ).fetchone()
            focal_out["timeline_neighbors"] = {
                "prev": dict(prev_fr) if prev_fr else None,
                "next": dict(next_fr) if next_fr else None,
            }

            if not passive_hook:
                dict_edges: list[dict[str, Any]] = []
                seen_edges: set[tuple[str, str, str]] = set()
                for cid in sorted(top["cids"]):
                    qd = self.storage.query_dictionary(cid, limit=4)
                    for ed in qd.get("edges", []):
                        ek = (ed["src_id"], ed["relation"], ed["dst_id"])
                        if ek not in seen_edges:
                            seen_edges.add(ek)
                            dict_edges.append({
                                "src": ed["src_name"],
                                "relation": ed["relation"],
                                "dst": ed["dst_name"],
                                "dst_domains": ed.get("dst_domains", []),
                                "weight": ed["weight"],
                                "explicit": ed["explicit"],
                            })
                        if len(dict_edges) >= self.config.fo_dict_edges_max:
                            break
                    if len(dict_edges) >= self.config.fo_dict_edges_max:
                        break
                focal_out["concept_dictionary"] = dict_edges

            for p_cand in focal_eligible[1 : 1 + self.config.fo_peripheral_max]:
                pr = p_cand["row"]
                peripheral_out.append({
                    "frame_id": str(pr["frame_id"]),
                    "episode_id": str(pr["episode_id"]),
                    "seq_no": int(pr["seq_no"]),
                    "event_time": str(pr["event_time"]),
                    "recorded_at": _iso_utc(float(pr["recorded_at"])),
                    "title": str(pr["title"])[:80],
                    "match_score": p_cand["match_score"],
                    "total_score": p_cand["total_score"],
                    "primed_hint": False,
                })

        if len(peripheral_out) < self.config.fo_peripheral_max:
            needed = self.config.fo_peripheral_max - len(peripheral_out)
            for p_cand in primed_peripheral_only[:needed]:
                pr = p_cand["row"]
                peripheral_out.append({
                    "frame_id": str(pr["frame_id"]),
                    "episode_id": str(pr["episode_id"]),
                    "seq_no": int(pr["seq_no"]),
                    "event_time": str(pr["event_time"]),
                    "recorded_at": _iso_utc(float(pr["recorded_at"])),
                    "title": str(pr["title"])[:80],
                    "match_score": p_cand["match_score"],
                    "total_score": p_cand["total_score"],
                    "primed_hint": True,
                })

        followup_matched = False
        max_followup_repeats = 1 if passive_hook else 2
        if (
            self.config.stage >= 2
            and focal_out is None
            and prev_last_focal_fid
            and prev_focal_age <= 1
            and not required_role_cids
            and not req_domains
            and _is_truly_subjectless_followup(focus_text, matched_cids)
        ):
            try:
                act_last_row, _fwd = self.storage.resolve_active_frame_chain(prev_last_focal_fid)
                cfid = str(act_last_row["frame_id"])
                was_superseded = cfid != prev_last_focal_fid
                if was_superseded or prev_followup_count < max_followup_repeats:
                    existing = next((p for p in peripheral_out if p["frame_id"] == cfid), None)
                    peripheral_out = [p for p in peripheral_out if p["frame_id"] != cfid]
                    peripheral_out.insert(
                        0,
                        {
                            "frame_id": cfid,
                            "episode_id": str(act_last_row["episode_id"]),
                            "seq_no": int(act_last_row["seq_no"]),
                            "event_time": str(act_last_row["event_time"]),
                            "recorded_at": _iso_utc(float(act_last_row["recorded_at"])),
                            "title": str(act_last_row["title"])[:80],
                            "preview": str(act_last_row["content"])[:120],
                            "match_score": existing["match_score"] if existing else 0.0,
                            "total_score": max(0.35, existing["total_score"]) if existing else 0.35,
                            "primed_hint": True,
                            "context_followup": True,
                        },
                    )
                    peripheral_out = peripheral_out[: self.config.fo_peripheral_max]
                    next_last_focal_fid = cfid
                    next_focal_age = 0
                    next_followup_count = 1 if was_superseded else (prev_followup_count + 1)
                    followup_matched = True
            except KeyError:
                next_last_focal_fid = None
                next_focal_age = 0
                next_followup_count = 0

        if focal_out is None and not followup_matched:
            next_focal_age = prev_focal_age + 1
            if next_focal_age > 1:
                next_last_focal_fid = None
                next_followup_count = 0

        qualifying_updates: list[tuple[int, dict[str, Any]]] = []
        total_qualifying_count = 0
        max_iid_now = prev_notified_int_id
        if self.config.stage >= 2 and has_existing_session_row:
            qualifying_updates, total_qualifying_count, max_iid_now = self.storage.list_qualifying_cross_window_updates(
                since_int_id=prev_notified_int_id,
                current_session_id=session_id,
                seen_cids=set(seen_cids),
                seen_fids=set(seen_fids),
                exclude_fid=focal_out["frame_id"] if focal_out else None,
            )
        recent_updates: list[dict[str, Any]] = [dict(item) for _iid, item in qualifying_updates[:2]]
        more_pending = max(0, total_qualifying_count - len(recent_updates))

        repeated_miss_concepts: list[str] = []
        created_gap: dict[str, Any] | None = None
        maybe_resolves: list[dict[str, Any]] = []

        if update_priming and not passive_hook:
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE;")
            try:
                if focal_eligible:
                    top_row = focal_eligible[0]["row"]
                    s_old = float(top_row["stability"])
                    s_new = min(
                        self.config.stability_max,
                        s_old + self.config.eta_stability * (self.config.stability_max - s_old),
                    )
                    cur.execute(
                        "UPDATE frames SET access_count = access_count + 1, stability = ? WHERE frame_id = ?",
                        (s_new, top_row["frame_id"]),
                    )
                    for cid in focal_eligible[0]["cids"]:
                        cur.execute(
                            "UPDATE concepts SET access_count = access_count + 1, miss_streak = 0, updated_at = ? WHERE concept_id = ?",
                            (ts, cid),
                        )
                    if self.config.stage >= 3:
                        maybe_resolves = self.storage._find_matching_open_gaps_in_tx(
                            cur,
                            focal_eligible[0]["cids"],
                            set(standalone_pins.keys()),
                            frame_text=str(top_row["content"]),
                        )
                elif matched_cids:
                    for cid in matched_cids:
                        cur.execute(
                            "UPDATE concepts SET miss_streak = miss_streak + 1, updated_at = ? WHERE concept_id = ?",
                            (ts, cid),
                        )
                        mrow = cur.execute(
                            "SELECT canonical_name, miss_streak FROM concepts WHERE concept_id = ?", (cid,)
                        ).fetchone()
                        if mrow and int(mrow["miss_streak"]) >= self.config.repeated_miss_threshold:
                            repeated_miss_concepts.append(str(mrow["canonical_name"]))
                cur.execute("COMMIT;")
            except Exception:
                cur.execute("ROLLBACK;")
                raise

        if self.config.stage >= 3 and unanswered_question and str(unanswered_question).strip():
            created_gap = self.storage.register_open_gap(
                question_text=str(unanswered_question).strip(),
                focus_concept_ids=sorted(matched_cids),
                focus_pins=sorted(standalone_pins.keys()),
                now=ts,
            )

        first_seen = is_first_turn or (not already_shown_in_db and session_id not in self._initialized_sessions)
        self._initialized_sessions.add(session_id)

        if self.config.stage >= 2 and update_priming:
            active_seed_cids = set(matched_cids)
            if focal_eligible:
                active_seed_cids.update(focal_eligible[0]["cids"])

            for cid in active_seed_cids:
                priming_c1[cid] = 1.0

            if len(priming_c1) > self.config.c1_capacity:
                priming_c1 = dict(
                    sorted(priming_c1.items(), key=lambda kv: (-kv[1], kv[0]))[: self.config.c1_capacity]
                )

            if priming_c1:
                ph = ",".join("?" for _ in priming_c1)
                c1_keys = list(priming_c1.keys())
                lrows = conn.execute(
                    f"""
                    SELECT src_id, dst_id, explicit_flag, explicit_weight, co_count
                    FROM concept_links
                    WHERE active = 1 AND (src_id IN ({ph}) OR dst_id IN ({ph}))
                    """,
                    (*c1_keys, *c1_keys),
                ).fetchall()
                for lr in lrows:
                    w = self.storage.compute_link_weight(lr["explicit_flag"], lr["explicit_weight"], lr["co_count"])
                    s_id, d_id = str(lr["src_id"]), str(lr["dst_id"])
                    if s_id in priming_c1 and d_id not in priming_c1:
                        priming_c2[d_id] = max(priming_c2.get(d_id, 0.0), min(1.0, priming_c1[s_id] * w))
                    elif d_id in priming_c1 and s_id not in priming_c1:
                        priming_c2[s_id] = max(priming_c2.get(s_id, 0.0), min(1.0, priming_c1[d_id] * w))

            if len(priming_c2) > self.config.c2_capacity:
                priming_c2 = dict(
                    sorted(priming_c2.items(), key=lambda kv: (-kv[1], kv[0]))[: self.config.c2_capacity]
                )

        relevant_curiosities: list[dict[str, Any]] = []
        if self.config.stage >= 3 and open_gaps_list:
            q_pin_set = set(standalone_pins.keys())
            for g in open_gaps_list:
                g_cids = set(g["concept_ids"])
                if alias_map and not g_cids:
                    g_cids = find_safe_aliases_in_text(str(g["question"]), alias_map)
                g_pins = set(g.get("focus_pins") or [])
                pin_match = bool(g_pins) and (len(g_pins & q_pin_set) / len(g_pins) >= 0.50)
                if first_seen or bool(g_cids & matched_cids) or pin_match:
                    relevant_curiosities.append({
                        "gap_id": g["gap_id"],
                        "question": g["question"],
                        "pressure": g["effective_pressure"],
                    })
                if len(relevant_curiosities) >= 3:
                    break

        shown_gap_ids = {c["gap_id"] for c in relevant_curiosities}
        compact_maybe_resolves: list[dict[str, Any]] = []
        for m in maybe_resolves:
            gid = str(m["gap_id"])
            if gid in shown_gap_ids:
                compact_maybe_resolves.append({"gap_id": gid})
            else:
                q_str = str(m.get("question") or "")
                compact_maybe_resolves.append({
                    "gap_id": gid,
                    "question": (q_str[:79] + "…") if len(q_str) > 80 else q_str,
                })

        primed_names: list[str] = []
        if priming_c2:
            c2_ids = list(priming_c2.keys())
            ph = ",".join("?" for _ in c2_ids)
            namemap = {
                str(r["concept_id"]): str(r["canonical_name"])
                for r in conn.execute(f"SELECT concept_id, canonical_name FROM concepts WHERE concept_id IN ({ph})", c2_ids).fetchall()
            }
            ranked_c2 = sorted(
                ((cid, namemap[cid]) for cid in c2_ids if cid in namemap),
                key=lambda item: (-round(priming_c2[item[0]], 6), item[1]),
            )[:5]
            primed_names = [nm for _cid, nm in ranked_c2]

        if passive_hook:
            signals: dict[str, Any] = {
                "status": "retrieved" if (focal_out or peripheral_out or recent_updates) else "unretrieved",
                "door_retention_factor": round(door_factor, 4),
            }
            if primed_names:
                signals["associative_prewarm"] = primed_names
            if relevant_curiosities:
                signals["active_curiosities"] = relevant_curiosities
        else:
            signals = {
                "status": "retrieved" if (focal_out or peripheral_out or recent_updates) else "unretrieved",
                "door_retention_factor": round(door_factor, 4),
                "associative_prewarm": primed_names,
                "active_curiosities": relevant_curiosities,
                "maybe_resolves": compact_maybe_resolves,
                "repeated_miss_concepts": repeated_miss_concepts,
                "registered_gap": created_gap,
            }
        if recent_updates:
            signals["recent_updates_since_last_turn"] = recent_updates
            signals["more_pending_updates"] = more_pending

        result: dict[str, Any] = {
            "server_signals": signals,
            "data": {
                "focal": focal_out,
                "peripheral": peripheral_out,
            },
        }
        result = self._enforce_char_budget(result, inner_budget)

        # Advance `last_notified_int_id` ONLY past updates that actually survived inside `result`!
        surviving_updates = result["server_signals"].get("recent_updates_since_last_turn")
        k_delivered = len(surviving_updates) if isinstance(surviving_updates, list) else 0
        if not has_existing_session_row:
            next_notified_int_id = prev_notified_int_id
        elif total_qualifying_count == 0:
            next_notified_int_id = max(prev_notified_int_id, max_iid_now)
        elif k_delivered == 0:
            next_notified_int_id = max(prev_notified_int_id, qualifying_updates[0][0] - 1)
            result["server_signals"].pop("recent_updates_since_last_turn", None)
            if "more_pending_updates" in result["server_signals"]:
                result["server_signals"]["more_pending_updates"] = total_qualifying_count
                result["server_signals"]["status"] = "retrieved"
            else:
                surv_focal = result["data"].get("focal")
                surv_periph = result["data"].get("peripheral") or []
                if not surv_focal and not surv_periph:
                    result["server_signals"]["status"] = "unretrieved"
        elif k_delivered < total_qualifying_count:
            next_notified_int_id = qualifying_updates[k_delivered - 1][0]
            result["server_signals"]["more_pending_updates"] = total_qualifying_count - k_delivered
        else:
            next_notified_int_id = max(qualifying_updates[-1][0], max_iid_now)
            result["server_signals"]["more_pending_updates"] = 0

        if self.config.stage >= 2 and update_priming:
            seen_c_set = list(dict.fromkeys([*sorted(matched_cids), *seen_cids]))[:64]
            new_seen_f: list[str] = []
            surv_f = result["data"].get("focal")
            if isinstance(surv_f, dict) and surv_f.get("frame_id"):
                new_seen_f.append(str(surv_f["frame_id"]))
            for p_it in (result["data"].get("peripheral") or []):
                if isinstance(p_it, dict) and p_it.get("frame_id"):
                    new_seen_f.append(str(p_it["frame_id"]))
            seen_f_set = list(dict.fromkeys([*new_seen_f, *seen_fids]))[:64]

            curiosities_actually_shown = already_shown_in_db or (
                not open_gaps_list
                or bool(result["server_signals"].get("active_curiosities"))
            )

            self.storage.save_session_priming(
                session_id,
                {
                    "c1": priming_c1,
                    "c2": priming_c2,
                    "ctx": next_ctx,
                    "last_focal_fid": next_last_focal_fid,
                    "focal_age": next_focal_age,
                    "followup_count": next_followup_count,
                    "seen_cids": seen_c_set,
                    "seen_fids": seen_f_set,
                    "last_notified_int_id": next_notified_int_id,
                    "curiosities_shown": curiosities_actually_shown,
                    "is_hook": bool(is_hook_session),
                },
                now=ts,
            )

        return result

    def _bm25_unit(self, tf_w: float, doc_len: int, avg_dl: float) -> float:
        k0 = self.config.bm25_k0
        b = self.config.bm25_b
        dl_norm = 1.0 - b + b * (max(1, doc_len) / max(4.0, avg_dl))
        return min(1.10, (tf_w * (1.0 + k0)) / (tf_w + k0 * dl_norm))

    def _compute_door_step(
        self, prev_ctx: dict[str, float], curr_vec: dict[str, float]
    ) -> tuple[float, dict[str, float]]:
        if not curr_vec:
            return 1.0, prev_ctx
        c_norm = math.sqrt(sum(v * v for v in curr_vec.values())) or 1.0
        if not prev_ctx:
            return 1.0, {k: round(v / c_norm, 5) for k, v in curr_vec.items()}

        p_norm = math.sqrt(sum(v * v for v in prev_ctx.values())) or 1.0
        dot = sum((curr_vec[k] / c_norm) * (prev_ctx[k] / p_norm) for k in curr_vec if k in prev_ctx)
        cos_sim = max(0.0, min(1.0, dot))
        door = self.config.door_floor + (1.0 - self.config.door_floor) * cos_sim

        merged: dict[str, float] = {}
        for k, v in prev_ctx.items():
            if v * 0.65 >= 0.03:
                merged[k] = round(v * 0.65, 5)
        for k, v in curr_vec.items():
            merged[k] = round(merged.get(k, 0.0) + 0.35 * (v / c_norm), 5)
        return door, merged

    @staticmethod
    def _enforce_char_budget(payload: dict[str, Any], max_chars: int) -> dict[str, Any]:
        """Body-Floor + Body-First character budget enforcer with JSON-escaped floor measurement & binary-search refill."""
        def _jlen() -> int:
            return len(json.dumps(payload, ensure_ascii=False, allow_nan=False))

        if _jlen() <= max_chars:
            return payload

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        focal = data.get("focal") if isinstance(data, dict) and isinstance(data.get("focal"), dict) else None
        signals = payload.get("server_signals") if isinstance(payload.get("server_signals"), dict) else {}

        orig_body = ""
        orig_was_truncated = False
        if focal is not None and isinstance(focal.get("content"), str):
            raw_c = focal["content"]
            full_len = int(focal.get("full_char_length", len(raw_c)))
            if focal.get("truncated") and raw_c.endswith("…"):
                orig_body = raw_c[:-1]
                orig_was_truncated = len(orig_body) < full_len
            else:
                orig_body = raw_c
                orig_was_truncated = bool(focal.get("truncated")) and len(orig_body) < full_len

        orig_questions: dict[str, str] = {}
        if isinstance(signals.get("active_curiosities"), list):
            for c_it in signals["active_curiosities"]:
                if isinstance(c_it, dict) and isinstance(c_it.get("gap_id"), str) and isinstance(c_it.get("question"), str):
                    orig_questions[c_it["gap_id"]] = c_it["question"]

        # Step 1. Progressively drop `focal["concept_dictionary"]` edge by edge (popping key at 0)
        if focal is not None and "concept_dictionary" in focal:
            cdict = focal.get("concept_dictionary")
            if isinstance(cdict, list):
                while cdict and _jlen() > max_chars:
                    cdict.pop()
            if not focal.get("concept_dictionary") and _jlen() > max_chars:
                focal.pop("concept_dictionary", None)
            if _jlen() <= max_chars:
                return payload

        # Step 2. Drop auxiliary metadata on `focal` (`roles` preserved) & cap long titles to 80 chars
        if focal is not None:
            for aux_key in ("concept_ids", "concept_domains", "timeline_neighbors", "forwarded_from"):
                if aux_key in focal:
                    focal.pop(aux_key, None)
                    if _jlen() <= max_chars:
                        return payload
            if isinstance(focal.get("title"), str) and len(focal["title"]) > 80:
                focal["title"] = focal["title"][:79] + "…"
                if _jlen() <= max_chars:
                    return payload

        # Step 3. Compact `maybe_resolves`, drop empty optional signals, trim `associative_prewarm`
        if isinstance(signals.get("maybe_resolves"), list):
            mr_list = signals["maybe_resolves"]
            for m_it in mr_list:
                if isinstance(m_it, dict) and "question" in m_it and _jlen() > max_chars:
                    m_it.pop("question", None)
            if _jlen() <= max_chars:
                return payload
            while mr_list and _jlen() > max_chars:
                mr_list.pop()
            if not mr_list and _jlen() > max_chars:
                signals.pop("maybe_resolves", None)
            if _jlen() <= max_chars:
                return payload

        for sig_key in ("registered_gap", "repeated_miss_concepts", "maybe_resolves"):
            if sig_key in signals and not signals[sig_key]:
                signals.pop(sig_key, None)
                if _jlen() <= max_chars:
                    return payload

        if isinstance(signals.get("associative_prewarm"), list):
            prew = signals["associative_prewarm"]
            while prew and _jlen() > max_chars:
                prew.pop()
            if not prew and _jlen() > max_chars:
                signals.pop("associative_prewarm", None)
            if _jlen() <= max_chars:
                return payload

        # Step 4. Trim `peripheral` from the tail (preserve top-1 peripheral if `focal` is None)
        periph = data.get("peripheral") if isinstance(data, dict) else None
        if isinstance(periph, list):
            min_periph = 0 if focal is not None else 1
            while len(periph) > min_periph and _jlen() > max_chars:
                periph.pop()
            if _jlen() <= max_chars:
                return payload

        # Step 5. Reserve JSON-escaped `body_floor` on `focal["content"]` while trimming `active_curiosities` & `recent_updates`!
        body_floor_k = 0
        if focal is not None and orig_body:
            if max_chars >= 360:
                target_json_floor = max(80, max_chars // 3)
            elif max_chars >= 220:
                target_json_floor = max(36, max_chars // 4)
            else:
                target_json_floor = 0
            body_floor_k = _prefix_len_for_json_budget(orig_body, target_json_floor)
            if body_floor_k < len(orig_body) or orig_was_truncated:
                focal["content"] = (orig_body[:body_floor_k] + "…") if body_floor_k > 0 else "…"
                focal["truncated"] = True
            else:
                focal["content"] = orig_body
                focal["truncated"] = False

        if _jlen() > max_chars:
            # 5a. Trim `active_curiosities` (`question[:60]` -> `3 -> 1` -> `question[:32]` -> `0` items)
            if isinstance(signals.get("active_curiosities"), list) and signals["active_curiosities"]:
                ac = signals["active_curiosities"]
                for c_it in ac:
                    if isinstance(c_it, dict) and isinstance(c_it.get("question"), str) and len(c_it["question"]) > 60:
                        c_it["question"] = c_it["question"][:59] + "…"
                while len(ac) > 1 and _jlen() > max_chars:
                    ac.pop()
                if ac and _jlen() > max_chars and isinstance(ac[0], dict) and isinstance(ac[0].get("question"), str) and len(ac[0]["question"]) > 32:
                    ac[0]["question"] = ac[0]["question"][:31] + "…"
                if ac and _jlen() > max_chars:
                    ac.pop()

            # 5b. Compact `recent_updates_since_last_turn` (strip timestamps -> drop 2nd update -> shorten title)
            if _jlen() > max_chars and isinstance(signals.get("recent_updates_since_last_turn"), list) and signals["recent_updates_since_last_turn"]:
                ru = signals["recent_updates_since_last_turn"]
                for u_it in ru:
                    if isinstance(u_it, dict):
                        for uk in ("recorded_at", "event_time"):
                            if uk in u_it and _jlen() > max_chars:
                                u_it.pop(uk, None)
                while len(ru) > 1 and _jlen() > max_chars:
                    ru.pop()
                    signals["more_pending_updates"] = int(signals.get("more_pending_updates", 0)) + 1
                if ru and _jlen() > max_chars and isinstance(ru[0], dict):
                    if isinstance(ru[0].get("title"), str) and len(ru[0]["title"]) > 32:
                        ru[0]["title"] = ru[0]["title"][:31] + "…"
                    if _jlen() > max_chars and ru[0].get("supersedes_previous_id") is None:
                        ru[0].pop("supersedes_previous_id", None)

        # Step 6. Compact fixed skeleton metadata on small budgets (`max_chars < 650`)
        if _jlen() > max_chars:
            if "door_retention_factor" in signals:
                signals.pop("door_retention_factor", None)
            if _jlen() > max_chars and "active_curiosities" in signals and not signals["active_curiosities"]:
                signals.pop("active_curiosities", None)
            if _jlen() > max_chars and "associative_prewarm" in signals and not signals["associative_prewarm"]:
                signals.pop("associative_prewarm", None)
            if _jlen() > max_chars and "peripheral" in data and not data["peripheral"]:
                data.pop("peripheral", None)

            if focal is not None and _jlen() > max_chars:
                if isinstance(focal.get("roles"), dict) and focal["roles"]:
                    first_rk = next(iter(focal["roles"]))
                    focal["roles"] = {first_rk: focal["roles"][first_rk][:1]}
                    if _jlen() > max_chars:
                        focal.pop("roles", None)
                if _jlen() > max_chars and isinstance(focal.get("title"), str) and len(focal["title"]) > 24:
                    focal["title"] = focal["title"][:23] + "…"
                for opt_fk in (
                    "priming", "total_score", "match_score", "full_char_length",
                    "recorded_at", "event_time", "seq_no", "episode_id", "supersedes_previous_id",
                ):
                    if _jlen() <= max_chars:
                        break
                    focal.pop(opt_fk, None)

            if focal is not None and _jlen() > max_chars and "content" in focal:
                focal["content"] = "…"
                focal["truncated"] = True

            # Defer remaining update item under small caps while keeping `more_pending_updates` count visible!
            if _jlen() > max_chars and isinstance(signals.get("recent_updates_since_last_turn"), list):
                ru = signals["recent_updates_since_last_turn"]
                if ru and isinstance(ru[0], dict):
                    ru[0].pop("source_kind", None)
                    if isinstance(ru[0].get("title"), str) and len(ru[0]["title"]) > 14:
                        ru[0]["title"] = ru[0]["title"][:13] + "…"
                while ru and _jlen() > max_chars:
                    ru.pop()
                    signals["more_pending_updates"] = int(signals.get("more_pending_updates", 0)) + 1
                if not ru:
                    signals.pop("recent_updates_since_last_turn", None)

            if _jlen() > max_chars and isinstance(periph, list) and periph:
                for p_item in periph:
                    if isinstance(p_item, dict):
                        for pk in ("preview", "recorded_at", "event_time", "episode_id", "seq_no", "primed_hint", "total_score", "match_score"):
                            if pk in p_item and _jlen() > max_chars:
                                p_item.pop(pk, None)
                        if isinstance(p_item.get("title"), str) and len(p_item["title"]) > 14 and _jlen() > max_chars:
                            p_item["title"] = p_item["title"][:13] + "…"
                while periph and _jlen() > max_chars:
                    periph.pop()
                if not periph and "peripheral" in data and _jlen() > max_chars:
                    data.pop("peripheral", None)

            if focal is not None and _jlen() > max_chars:
                for last_fk in ("title", "source_kind", "truncated"):
                    if _jlen() <= max_chars:
                        break
                    focal.pop(last_fk, None)

            if _jlen() > max_chars and "more_pending_updates" in signals and "recent_updates_since_last_turn" not in signals:
                signals.pop("more_pending_updates", None)

        # Step 7. Universal Binary-Search Refill Pass for `focal["content"]` + Surviving `active_curiosities` Questions
        if focal is not None and orig_body:
            focal["content"] = (orig_body + "…") if orig_was_truncated else orig_body
            if "truncated" in focal or not orig_was_truncated:
                focal["truncated"] = orig_was_truncated
            if _jlen() > max_chars:
                focal["content"] = "…"
                if "truncated" in focal or max_chars >= 140:
                    focal["truncated"] = True
                if _jlen() <= max_chars:
                    lo, hi = 0, len(orig_body)
                    best = 0
                    while lo <= hi:
                        mid = (lo + hi) // 2
                        focal["content"] = orig_body[:mid] + "…"
                        if _jlen() <= max_chars:
                            best = mid
                            lo = mid + 1
                        else:
                            hi = mid - 1
                    focal["content"] = orig_body[:best] + "…"
                else:
                    focal.pop("content", None)
                    focal.pop("truncated", None)

        # Step 7c. Refill any shortened `active_curiosities` question text into remaining spare budget
        if orig_questions and isinstance(signals.get("active_curiosities"), list) and _jlen() < max_chars:
            for c_it in signals["active_curiosities"]:
                if not isinstance(c_it, dict):
                    continue
                gid = c_it.get("gap_id")
                cur_q = c_it.get("question")
                if not isinstance(gid, str) or gid not in orig_questions or not isinstance(cur_q, str):
                    continue
                full_q = orig_questions[gid]
                if cur_q == full_q:
                    continue
                c_it["question"] = full_q
                if _jlen() <= max_chars:
                    continue
                min_k = max(0, len(cur_q) - (1 if cur_q.endswith("…") else 0))
                lo, hi, best_q = min_k, len(full_q), min_k
                while lo <= hi:
                    mid = (lo + hi) // 2
                    c_it["question"] = (full_q[:mid] + "…") if mid < len(full_q) else full_q
                    if _jlen() <= max_chars:
                        best_q = mid
                        lo = mid + 1
                    else:
                        hi = mid - 1
                c_it["question"] = (full_q[:best_q] + "…") if best_q < len(full_q) else full_q

        return payload
