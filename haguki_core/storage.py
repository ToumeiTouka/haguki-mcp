"""SQLite WAL + FTS5 Trigram + Compact WITHOUT-ROWID Short-Pins Storage Layer for HAGUKI MCP v1.0.0.

Storage Guarantees:
- Tracks `writer_session_id` on `frames`, restricts cross-window alerts strictly to `user_stated`
  updates/supersedes touching concepts/frames previously seen by that window (`seen_cids` / `seen_fids`),
  omits raw body `preview` (title/ID/timestamps only), and paginates via per-window `last_notified_int_id`
  cursor + exact `more_pending_updates` count.
- Deterministic alphabetical `canonical_name` tie-breaking on homonyms & dictionary edges.
- Excludes `cid:*` hub pins from `_find_similar_frames_fast_in_tx` for fast constant-time writes.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import sqlite3
import sys
import time
import uuid
from typing import Any

sys.dont_write_bytecode = True

from .config import (
    DEFAULT_BOARD_DOMAIN,
    HagukiConfig,
    normalize_domain_list,
    normalize_filter_domain,
)
from .tokenizer import (
    extract_index_tokens,
    find_safe_aliases_in_text,
    normalize_alias_key,
)

VALID_ROLES = frozenset({"agent", "patient", "action", "where", "topic"})
VALID_SOURCE_KINDS = frozenset({"user_stated", "agent_inferred", "external_doc"})


def _iso_utc(ts: float | None = None) -> str:
    t = time.time() if ts is None else float(ts)
    return dt.datetime.fromtimestamp(t, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_event_time(raw: str | float | int | None, fallback_ts: float) -> tuple[str, float]:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return _iso_utc(fallback_ts), fallback_ts
    if isinstance(raw, bool):
        raise TypeError("event_time must be an ISO-8601 string or UNIX timestamp")
    if isinstance(raw, (int, float)):
        f = float(raw)
        if not math.isfinite(f):
            raise ValueError("event_time must be finite")
        parsed = dt.datetime.fromtimestamp(f, tz=dt.timezone.utc)
        if not (1970 <= parsed.year <= 2100):
            raise ValueError(f"event_time year {parsed.year} out of supported range 1970..2100")
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ"), f
    if not isinstance(raw, str):
        raise TypeError("event_time must be an ISO-8601 string")
    s = raw.strip()
    try:
        s_norm = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        parsed = dt.datetime.fromisoformat(s_norm)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        parsed_utc = parsed.astimezone(dt.timezone.utc)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 event_time '{raw}': {exc}") from exc
    if not (1970 <= parsed_utc.year <= 2100):
        raise ValueError(f"event_time year {parsed_utc.year} out of supported range 1970..2100")
    return parsed_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), parsed_utc.timestamp()


def _parse_domains_row(row: sqlite3.Row) -> list[str]:
    try:
        raw_j = row["domains_json"]
        if raw_j:
            parsed = json.loads(raw_j)
            if isinstance(parsed, list) and parsed:
                return [str(x) for x in parsed]
    except Exception:
        pass
    dom = str(row["domain"] or DEFAULT_BOARD_DOMAIN)
    return [dom]


class HagukiStorage:
    """Direct SQLite FTS5 + Compact Short-Pin transactional backend (multi-process safe)."""

    @staticmethod
    def _verify_sqlite_fts5_trigram_support() -> None:
        if sqlite3.sqlite_version_info < (3, 34, 0):
            raise RuntimeError(
                f"HAGUKI requires SQLite 3.34.0+ for FTS5 trigram indexing (found SQLite {sqlite3.sqlite_version})."
            )
        probe = sqlite3.connect(":memory:")
        try:
            probe.execute("CREATE VIRTUAL TABLE _haguki_fts_probe USING fts5(x, tokenize='trigram');")
        except sqlite3.Error as exc:
            raise RuntimeError(
                f"HAGUKI requires SQLite 3.34.0+ compiled with FTS5 trigram support ({exc}; SQLite {sqlite3.sqlite_version})."
            ) from exc
        finally:
            probe.close()

    def __init__(self, config: HagukiConfig) -> None:
        self._verify_sqlite_fts5_trigram_support()
        self.config = config
        self.config.profile_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.config.db_path),
            timeout=15.0,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_and_verify()

    def close(self) -> None:
        self._conn.close()

    def _init_and_verify(self) -> None:
        cur = self._conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("PRAGMA busy_timeout=10000;")
        cur.execute("PRAGMA wal_autocheckpoint=400;")

        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS concepts (
                concept_id TEXT PRIMARY KEY,
                canonical_name TEXT UNIQUE NOT NULL,
                domain TEXT NOT NULL DEFAULT 'unclassified',
                domains_json TEXT NOT NULL DEFAULT '["unclassified"]',
                summary TEXT NOT NULL DEFAULT '',
                stability REAL NOT NULL DEFAULT 1.0,
                access_count INTEGER NOT NULL DEFAULT 0,
                miss_streak INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_concepts_domain ON concepts(domain);

            CREATE TABLE IF NOT EXISTS concept_aliases (
                alias_norm TEXT NOT NULL,
                concept_id TEXT NOT NULL,
                raw_alias TEXT NOT NULL,
                PRIMARY KEY (alias_norm, concept_id),
                FOREIGN KEY (concept_id) REFERENCES concepts(concept_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_aliases_cid ON concept_aliases(concept_id);

            CREATE TABLE IF NOT EXISTS concept_links (
                src_id TEXT NOT NULL,
                dst_id TEXT NOT NULL,
                relation TEXT NOT NULL,
                explicit_flag INTEGER NOT NULL DEFAULT 0,
                explicit_weight REAL NOT NULL DEFAULT 0.8,
                co_count INTEGER NOT NULL DEFAULT 0,
                last_co_at REAL NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (src_id, dst_id, relation)
            );
            CREATE INDEX IF NOT EXISTS idx_clinks_src ON concept_links(src_id, active);
            CREATE INDEX IF NOT EXISTS idx_clinks_dst ON concept_links(dst_id, active);

            CREATE TABLE IF NOT EXISTS episodes (
                episode_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                started_at REAL NOT NULL,
                started_iso TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_episodes_started ON episodes(started_at, episode_id);

            CREATE TABLE IF NOT EXISTS frames (
                int_id INTEGER PRIMARY KEY AUTOINCREMENT,
                frame_id TEXT UNIQUE NOT NULL,
                episode_id TEXT NOT NULL,
                seq_no INTEGER NOT NULL,
                event_time TEXT NOT NULL,
                event_epoch REAL NOT NULL,
                recorded_at REAL NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                doc_pin_len INTEGER NOT NULL DEFAULT 1,
                source_kind TEXT NOT NULL DEFAULT 'agent_inferred',
                importance REAL NOT NULL DEFAULT 0.5,
                stability REAL NOT NULL DEFAULT 1.0,
                access_count INTEGER NOT NULL DEFAULT 0,
                superseded_by TEXT DEFAULT NULL,
                supersede_reason TEXT NOT NULL DEFAULT '',
                writer_session_id TEXT NOT NULL DEFAULT '',
                writer_hook_sid TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_frames_ep_seq ON frames(episode_id, seq_no, recorded_at);
            CREATE INDEX IF NOT EXISTS idx_frames_ep_hash ON frames(episode_id, content_hash);
            CREATE INDEX IF NOT EXISTS idx_frames_hash_rec ON frames(content_hash, recorded_at);
            CREATE INDEX IF NOT EXISTS idx_frames_recorded ON frames(recorded_at, int_id);
            CREATE INDEX IF NOT EXISTS idx_frames_superseded ON frames(superseded_by);

            CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(
                title,
                content,
                tokenize='trigram'
            );

            CREATE TABLE IF NOT EXISTS short_pins (
                pin TEXT NOT NULL,
                int_id INTEGER NOT NULL,
                tf_q INTEGER NOT NULL,
                PRIMARY KEY (pin, int_id)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS idx_short_pins_iid ON short_pins(int_id);

            CREATE TABLE IF NOT EXISTS frame_slots (
                frame_id TEXT NOT NULL,
                role TEXT NOT NULL,
                concept_id TEXT NOT NULL,
                raw_fill TEXT NOT NULL,
                PRIMARY KEY (frame_id, role, concept_id)
            );
            CREATE INDEX IF NOT EXISTS idx_slots_role_cid ON frame_slots(role, concept_id);
            CREATE INDEX IF NOT EXISTS idx_slots_cid ON frame_slots(concept_id);

            CREATE TABLE IF NOT EXISTS priming_sessions (
                session_id TEXT PRIMARY KEY,
                state_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS open_gaps (
                gap_id TEXT PRIMARY KEY,
                question_text TEXT NOT NULL,
                focus_concepts_json TEXT NOT NULL DEFAULT '[]',
                focus_pins_json TEXT NOT NULL DEFAULT '[]',
                gap_pressure REAL NOT NULL DEFAULT 0.6,
                status TEXT NOT NULL DEFAULT 'open',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                resolved_by_frame_id TEXT DEFAULT NULL,
                resolution_note TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_gaps_status ON open_gaps(status, updated_at);
            """
        )

        self._migrate_if_older(cur)

        existing_prof = cur.execute(
            "SELECT value FROM meta_state WHERE key = 'profile_id'"
        ).fetchone()
        if existing_prof is not None and existing_prof["value"] != self.config.profile_id:
            raise RuntimeError(
                f"Profile mismatch: DB belongs to '{existing_prof['value']}', "
                f"but server launched with --profile '{self.config.profile_id}'."
            )

        defaults = {
            "engine": "HAGUKI MCP",
            "schema_version": "1.0.0",
            "profile_id": self.config.profile_id,
            "not_for_model_training": "1",
        }
        cur.execute("BEGIN IMMEDIATE;")
        try:
            for k, v in defaults.items():
                cur.execute("INSERT OR IGNORE INTO meta_state(key, value) VALUES (?, ?)", (k, v))
            cur.execute("UPDATE meta_state SET value = '1.0.0' WHERE key = 'schema_version'")
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise

        self._self_test_1char_kanji_and_fts()

    def _migrate_if_older(self, cur: sqlite3.Cursor) -> None:
        c_cols = {r["name"] for r in cur.execute("PRAGMA table_info(concepts)").fetchall()}
        if "domains_json" not in c_cols:
            cur.execute("BEGIN IMMEDIATE;")
            try:
                cur.execute("ALTER TABLE concepts ADD COLUMN domains_json TEXT NOT NULL DEFAULT '[\"unclassified\"]'")
                rows = cur.execute("SELECT concept_id, domain FROM concepts").fetchall()
                for r in rows:
                    d = str(r["domain"] or DEFAULT_BOARD_DOMAIN)
                    cur.execute(
                        "UPDATE concepts SET domains_json = ? WHERE concept_id = ?",
                        (json.dumps([d], ensure_ascii=False), r["concept_id"]),
                    )
                cur.execute("COMMIT;")
            except Exception:
                cur.execute("ROLLBACK;")
                raise

        f_cols = {r["name"] for r in cur.execute("PRAGMA table_info(frames)").fetchall()}
        if "writer_session_id" not in f_cols or "writer_hook_sid" not in f_cols:
            cur.execute("BEGIN IMMEDIATE;")
            try:
                if "writer_session_id" not in f_cols:
                    cur.execute("ALTER TABLE frames ADD COLUMN writer_session_id TEXT NOT NULL DEFAULT ''")
                if "writer_hook_sid" not in f_cols:
                    cur.execute("ALTER TABLE frames ADD COLUMN writer_hook_sid TEXT NOT NULL DEFAULT ''")
                cur.execute("COMMIT;")
            except Exception:
                cur.execute("ROLLBACK;")
                raise

        sp_cols = {r["name"] for r in cur.execute("PRAGMA table_info(short_pins)").fetchall()}
        if "frame_id" in sp_cols and "int_id" not in sp_cols:
            cur.execute("BEGIN IMMEDIATE;")
            try:
                cur.execute("ALTER TABLE short_pins RENAME TO short_pins_v020")
                cur.execute("DROP INDEX IF EXISTS idx_short_pins_fid")
                cur.execute(
                    """
                    CREATE TABLE short_pins (
                        pin TEXT NOT NULL,
                        int_id INTEGER NOT NULL,
                        tf_q INTEGER NOT NULL,
                        PRIMARY KEY (pin, int_id)
                    ) WITHOUT ROWID
                    """
                )
                cur.execute("CREATE INDEX idx_short_pins_iid ON short_pins(int_id)")
                cur.execute(
                    """
                    INSERT OR IGNORE INTO short_pins(pin, int_id, tf_q)
                    SELECT sp.pin, f.int_id, CAST(ROUND(sp.tf * 100.0) AS INTEGER)
                    FROM short_pins_v020 sp
                    JOIN frames f ON f.frame_id = sp.frame_id
                    """
                )
                cur.execute("DROP TABLE short_pins_v020")
                cur.execute("COMMIT;")
            except Exception:
                cur.execute("ROLLBACK;")
                raise

    def _self_test_1char_kanji_and_fts(self) -> None:
        pins, _ = extract_index_tokens("記憶板と門の器")
        if "kj1:板" not in pins or "kj1:門" not in pins or "kj1:器" not in pins:
            raise RuntimeError("Startup self-test failed: 1-char Kanji pins missing from tokenizer.")
        self._conn.execute("SELECT rowid FROM frames_fts WHERE frames_fts MATCH '\"___nonexistent___\"' LIMIT 1").fetchall()

    def current_max_int_id(self) -> int:
        row = self._conn.execute("SELECT COALESCE(MAX(int_id), 0) FROM frames").fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _compact_doc_pins(pins: dict[str, float]) -> dict[str, int]:
        out: dict[str, int] = {}
        for k, v in pins.items():
            if k.startswith("kj2:") and f"kj:{k[4:]}" in pins:
                continue
            if k.startswith("kk2:") and f"kk:{k[4:]}" in pins:
                continue
            q = max(1, int(round(float(v) * 100.0)))
            if q > out.get(k, 0):
                out[k] = q
        return out

    # ------------------------------------------------------------------
    # Concept Board (板: concepts & concept_aliases + 14 LLM Domains)
    # ------------------------------------------------------------------

    def resolve_matching_concepts(self, ref: str) -> list[sqlite3.Row]:
        """Return all concepts matching `ref` deterministically."""
        if not ref or not str(ref).strip():
            return []
        s = str(ref).strip()
        seen: set[str] = set()
        out: list[sqlite3.Row] = []

        direct = self._conn.execute(
            "SELECT * FROM concepts WHERE concept_id = ? OR canonical_name = ? ORDER BY (concept_id = ?) DESC, canonical_name ASC",
            (s, s, s),
        ).fetchall()
        for r in direct:
            cid = str(r["concept_id"])
            if cid not in seen:
                seen.add(cid)
                out.append(r)

        anorm = normalize_alias_key(s)
        arows = self._conn.execute(
            """
            SELECT c.*
            FROM concept_aliases a
            JOIN concepts c ON c.concept_id = a.concept_id
            WHERE a.alias_norm = ?
            ORDER BY c.access_count DESC, c.canonical_name ASC, c.concept_id ASC
            """,
            (anorm,),
        ).fetchall()
        for r in arows:
            cid = str(r["concept_id"])
            if cid not in seen:
                seen.add(cid)
                out.append(r)
        return out

    def resolve_concept_id(self, ref: str) -> str | None:
        if not ref or not str(ref).strip():
            return None
        s = str(ref).strip()
        row = self._conn.execute(
            "SELECT concept_id FROM concepts WHERE concept_id = ? OR canonical_name = ?",
            (s, s),
        ).fetchone()
        if row:
            return str(row["concept_id"])
        anorm = normalize_alias_key(s)
        arows = self._conn.execute(
            "SELECT concept_id FROM concept_aliases WHERE alias_norm = ? ORDER BY concept_id ASC",
            (anorm,),
        ).fetchall()
        if len(arows) == 1:
            return str(arows[0]["concept_id"])
        return None

    def _ensure_concept_in_tx(
        self,
        cur: sqlite3.Cursor,
        name_or_id: str,
        domain: str = DEFAULT_BOARD_DOMAIN,
        ts: float | None = None,
    ) -> tuple[str, str]:
        now = time.time() if ts is None else float(ts)
        clean = str(name_or_id).strip()
        if not clean:
            raise ValueError("Concept name must be non-empty")

        row = cur.execute(
            "SELECT concept_id, canonical_name FROM concepts WHERE concept_id = ? OR canonical_name = ?",
            (clean, clean),
        ).fetchone()
        if row:
            return str(row["concept_id"]), str(row["canonical_name"])

        anorm = normalize_alias_key(clean)
        arows = cur.execute(
            """
            SELECT c.concept_id, c.canonical_name
            FROM concept_aliases a
            JOIN concepts c ON c.concept_id = a.concept_id
            WHERE a.alias_norm = ?
            ORDER BY c.access_count DESC, c.canonical_name ASC, c.concept_id ASC
            """,
            (anorm,),
        ).fetchall()
        if len(arows) == 1:
            return str(arows[0]["concept_id"]), str(arows[0]["canonical_name"])

        cid = f"cpt_{uuid.uuid4().hex[:10]}"
        doms = normalize_domain_list(domain=domain)
        cur.execute(
            """
            INSERT INTO concepts(concept_id, canonical_name, domain, domains_json, summary, stability, access_count, miss_streak, created_at, updated_at)
            VALUES (?, ?, ?, ?, '', ?, 0, 0, ?, ?)
            """,
            (cid, clean, doms[0], json.dumps(doms, ensure_ascii=False), self.config.stability_init, now, now),
        )
        cur.execute(
            "INSERT OR IGNORE INTO concept_aliases(alias_norm, concept_id, raw_alias) VALUES (?, ?, ?)",
            (anorm, cid, clean),
        )
        return cid, clean

    def upsert_concept(
        self,
        *,
        canonical_name: str,
        aliases: list[str] | None = None,
        remove_aliases: list[str] | None = None,
        domain: str | None = None,
        domains: list[str] | None = None,
        summary: str | None = None,
        rename_to: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        clean_name = str(canonical_name or "").strip()
        if not clean_name:
            raise ValueError("canonical_name must be non-empty")
        if len(clean_name) > 128:
            raise ValueError("canonical_name exceeds 128 characters")
        if aliases is not None and (not isinstance(aliases, list) or not all(isinstance(x, str) for x in aliases)):
            raise TypeError("aliases must be a list of strings")
        if remove_aliases is not None and (not isinstance(remove_aliases, list) or not all(isinstance(x, str) for x in remove_aliases)):
            raise TypeError("remove_aliases must be a list of strings")

        validated_doms: list[str] | None = None
        if domain is not None or domains is not None:
            validated_doms = normalize_domain_list(domain=domain, domains=domains)

        ts = time.time() if now is None else float(now)
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            row = cur.execute(
                "SELECT * FROM concepts WHERE canonical_name = ? OR concept_id = ?",
                (clean_name, clean_name),
            ).fetchone()

            eff_rename = str(rename_to).strip() if (rename_to is not None and str(rename_to).strip()) else None
            if eff_rename and len(eff_rename) > 128:
                raise ValueError("rename_to exceeds 128 characters")

            if row is None:
                eff_name = eff_rename or clean_name
                clash = cur.execute(
                    "SELECT concept_id FROM concepts WHERE canonical_name = ?", (eff_name,)
                ).fetchone()
                if clash is not None:
                    raise ValueError(
                        f"Cannot create/rename to '{eff_name}': concept '{clash['concept_id']}' already uses that canonical_name. "
                        f"Use haguki_merge_concepts instead."
                    )
                cid = f"cpt_{uuid.uuid4().hex[:10]}"
                eff_doms = validated_doms or [DEFAULT_BOARD_DOMAIN]
                eff_sum = str(summary or "").strip()[:1000]
                cur.execute(
                    """
                    INSERT INTO concepts(concept_id, canonical_name, domain, domains_json, summary, stability, access_count, miss_streak, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                    """,
                    (
                        cid, eff_name, eff_doms[0], json.dumps(eff_doms, ensure_ascii=False),
                        eff_sum, self.config.stability_init, ts, ts,
                    ),
                )
            else:
                cid = str(row["concept_id"])
                eff_name = eff_rename or str(row["canonical_name"])
                if eff_name != str(row["canonical_name"]):
                    clash = cur.execute(
                        "SELECT concept_id FROM concepts WHERE canonical_name = ? AND concept_id != ?",
                        (eff_name, cid),
                    ).fetchone()
                    if clash is not None:
                        raise ValueError(
                            f"Cannot rename '{row['canonical_name']}' to '{eff_name}': another concept ('{clash['concept_id']}') "
                            f"already uses that canonical_name. Use haguki_merge_concepts instead."
                        )
                eff_doms = validated_doms if validated_doms is not None else _parse_domains_row(row)
                eff_sum = str(summary).strip()[:1000] if summary is not None else str(row["summary"])
                cur.execute(
                    """
                    UPDATE concepts
                    SET canonical_name = ?, domain = ?, domains_json = ?, summary = ?, updated_at = ?
                    WHERE concept_id = ?
                    """,
                    (eff_name, eff_doms[0], json.dumps(eff_doms, ensure_ascii=False), eff_sum, ts, cid),
                )

            cur.execute(
                "INSERT OR IGNORE INTO concept_aliases(alias_norm, concept_id, raw_alias) VALUES (?, ?, ?)",
                (normalize_alias_key(eff_name), cid, eff_name),
            )
            if aliases:
                for al in aliases:
                    al_s = al.strip()
                    if al_s:
                        if len(al_s) > 128:
                            raise ValueError("Alias exceeds 128 characters")
                        cur.execute(
                            "INSERT OR IGNORE INTO concept_aliases(alias_norm, concept_id, raw_alias) VALUES (?, ?, ?)",
                            (normalize_alias_key(al_s), cid, al_s),
                        )
            if remove_aliases:
                for ral in remove_aliases:
                    ral_norm = normalize_alias_key(ral)
                    if ral_norm and ral_norm != normalize_alias_key(eff_name):
                        cur.execute(
                            "DELETE FROM concept_aliases WHERE concept_id = ? AND alias_norm = ?",
                            (cid, ral_norm),
                        )

            all_al = [
                r["raw_alias"]
                for r in cur.execute(
                    "SELECT raw_alias FROM concept_aliases WHERE concept_id = ? ORDER BY raw_alias ASC",
                    (cid,),
                ).fetchall()
            ]
            cur.execute("COMMIT;")
            return {
                "status": "upserted",
                "concept_id": cid,
                "canonical_name": eff_name,
                "domain": eff_doms[0],
                "domains": eff_doms,
                "summary": eff_sum,
                "aliases": all_al,
            }
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    def merge_concepts(self, *, keep_concept: str, merge_concept: str, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        keep_id = self.resolve_concept_id(keep_concept)
        merge_id = self.resolve_concept_id(merge_concept)
        if not keep_id:
            raise KeyError(f"keep_concept '{keep_concept}' not found")
        if not merge_id:
            raise KeyError(f"merge_concept '{merge_concept}' not found")
        if keep_id == merge_id:
            raise ValueError("keep_concept and merge_concept refer to the same concept_id")

        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            k_row = cur.execute("SELECT * FROM concepts WHERE concept_id = ?", (keep_id,)).fetchone()
            m_row = cur.execute("SELECT * FROM concepts WHERE concept_id = ?", (merge_id,)).fetchone()
            if not k_row or not m_row:
                raise KeyError("Concept disappeared before merge")

            m_aliases = cur.execute(
                "SELECT alias_norm, raw_alias FROM concept_aliases WHERE concept_id = ?",
                (merge_id,),
            ).fetchall()
            for ar in m_aliases:
                cur.execute(
                    "INSERT OR IGNORE INTO concept_aliases(alias_norm, concept_id, raw_alias) VALUES (?, ?, ?)",
                    (ar["alias_norm"], keep_id, ar["raw_alias"]),
                )
            cur.execute(
                "INSERT OR IGNORE INTO concept_aliases(alias_norm, concept_id, raw_alias) VALUES (?, ?, ?)",
                (normalize_alias_key(m_row["canonical_name"]), keep_id, m_row["canonical_name"]),
            )

            slots = cur.execute(
                "SELECT frame_id, role, raw_fill FROM frame_slots WHERE concept_id = ?",
                (merge_id,),
            ).fetchall()
            for sl in slots:
                cur.execute(
                    "INSERT OR IGNORE INTO frame_slots(frame_id, role, concept_id, raw_fill) VALUES (?, ?, ?, ?)",
                    (sl["frame_id"], sl["role"], keep_id, sl["raw_fill"]),
                )
            cur.execute("DELETE FROM frame_slots WHERE concept_id = ?", (merge_id,))

            pin_pairs = [(f"cid:{merge_id}", f"cid:{keep_id}")] + [
                (f"role:{rk}:{merge_id}", f"role:{rk}:{keep_id}") for rk in VALID_ROLES
            ]
            for old_pin, new_pin in pin_pairs:
                sp_rows = cur.execute(
                    "SELECT int_id, tf_q FROM short_pins WHERE pin = ?",
                    (old_pin,),
                ).fetchall()
                for spr in sp_rows:
                    cur.execute(
                        """
                        INSERT INTO short_pins(pin, int_id, tf_q) VALUES (?, ?, ?)
                        ON CONFLICT(pin, int_id) DO UPDATE SET tf_q = MAX(short_pins.tf_q, excluded.tf_q)
                        """,
                        (new_pin, spr["int_id"], spr["tf_q"]),
                    )
                cur.execute("DELETE FROM short_pins WHERE pin = ?", (old_pin,))

            links = cur.execute(
                "SELECT * FROM concept_links WHERE src_id = ? OR dst_id = ?",
                (merge_id, merge_id),
            ).fetchall()
            cur.execute("DELETE FROM concept_links WHERE src_id = ? OR dst_id = ?", (merge_id, merge_id))
            for lk in links:
                ns = keep_id if lk["src_id"] == merge_id else lk["src_id"]
                nd = keep_id if lk["dst_id"] == merge_id else lk["dst_id"]
                if ns == nd:
                    continue
                if lk["explicit_flag"] == 0 and lk["relation"] == "co_occurs" and ns > nd:
                    ns, nd = nd, ns
                cur.execute(
                    """
                    INSERT INTO concept_links(src_id, dst_id, relation, explicit_flag, explicit_weight, co_count, last_co_at, active)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(src_id, dst_id, relation) DO UPDATE SET
                        explicit_flag = MAX(concept_links.explicit_flag, excluded.explicit_flag),
                        explicit_weight = MAX(concept_links.explicit_weight, excluded.explicit_weight),
                        co_count = concept_links.co_count + excluded.co_count,
                        last_co_at = MAX(concept_links.last_co_at, excluded.last_co_at),
                        active = MAX(concept_links.active, excluded.active)
                    """,
                    (
                        ns, nd, lk["relation"], lk["explicit_flag"],
                        lk["explicit_weight"], lk["co_count"], lk["last_co_at"], lk["active"],
                    ),
                )

            gaps = cur.execute("SELECT gap_id, focus_concepts_json FROM open_gaps").fetchall()
            for g in gaps:
                c_list = json.loads(g["focus_concepts_json"])
                if merge_id in c_list:
                    new_list = sorted(set(keep_id if x == merge_id else x for x in c_list))
                    cur.execute(
                        "UPDATE open_gaps SET focus_concepts_json = ? WHERE gap_id = ?",
                        (json.dumps(new_list), g["gap_id"]),
                    )

            combined_doms: list[str] = []
            for d in _parse_domains_row(k_row) + _parse_domains_row(m_row):
                if d != DEFAULT_BOARD_DOMAIN and d not in combined_doms:
                    combined_doms.append(d)
            eff_doms = combined_doms[:2] if combined_doms else [DEFAULT_BOARD_DOMAIN]

            new_acc = int(k_row["access_count"]) + int(m_row["access_count"])
            new_stab = min(self.config.stability_max, max(float(k_row["stability"]), float(m_row["stability"])))
            cur.execute(
                "UPDATE concepts SET domain = ?, domains_json = ?, access_count = ?, stability = ?, updated_at = ? WHERE concept_id = ?",
                (eff_doms[0], json.dumps(eff_doms, ensure_ascii=False), new_acc, new_stab, ts, keep_id),
            )
            cur.execute("DELETE FROM concepts WHERE concept_id = ?", (merge_id,))
            cur.execute("COMMIT;")
            return {
                "status": "merged",
                "kept_concept_id": keep_id,
                "kept_canonical_name": str(k_row["canonical_name"]),
                "domains": eff_doms,
                "merged_concept_id": merge_id,
                "repointed_slots": len(slots),
                "merged_links": len(links),
            }
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    def load_alias_map(self) -> dict[str, list[str]]:
        rows = self._conn.execute("SELECT alias_norm, concept_id FROM concept_aliases ORDER BY concept_id ASC").fetchall()
        amap: dict[str, list[str]] = {}
        for r in rows:
            amap.setdefault(str(r["alias_norm"]), []).append(str(r["concept_id"]))
        return amap

    # ------------------------------------------------------------------
    # Semantic Concept Graph (意味記憶: concept_links)
    # ------------------------------------------------------------------

    def compute_link_weight(self, explicit_flag: int, explicit_weight: float, co_count: int) -> float:
        if explicit_flag:
            return round(max(0.01, min(1.0, float(explicit_weight))), 4)
        c = max(0, int(co_count))
        if c == 0:
            return 0.0
        return round(1.0 - math.pow(1.0 - self.config.eta_co_weight, c), 4)

    def mutate_concept_link(
        self,
        *,
        src_concept: str,
        dst_concept: str,
        relation: str,
        action: str = "upsert",
        weight: float = 0.85,
        now: float | None = None,
    ) -> dict[str, Any]:
        if action not in ("upsert", "deactivate", "activate", "delete"):
            raise ValueError("action must be one of: 'upsert', 'deactivate', 'activate', 'delete'")
        rel = str(relation or "").strip()
        if not rel or rel == "co_occurs":
            raise ValueError("Explicit relation must be a non-empty string other than reserved 'co_occurs'")
        if len(rel) > 96:
            raise ValueError("relation exceeds 96 characters")

        src_clean = str(src_concept or "").strip()
        dst_clean = str(dst_concept or "").strip()
        if not src_clean or not dst_clean:
            raise ValueError("src_concept and dst_concept must be non-empty")

        w = float(weight)
        if not math.isfinite(w) or not (0.0 < w <= 1.0):
            raise ValueError("weight must be a finite number strictly in (0.0, 1.0]")

        if normalize_alias_key(src_clean) == normalize_alias_key(dst_clean):
            raise ValueError("Self-loop concept link is not permitted")
        pre_src = self.resolve_concept_id(src_clean)
        pre_dst = self.resolve_concept_id(dst_clean)
        if pre_src and pre_dst and pre_src == pre_dst:
            raise ValueError("Self-loop concept link is not permitted")

        ts = time.time() if now is None else float(now)
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            if action == "upsert":
                src_id, src_name = self._ensure_concept_in_tx(cur, src_clean, ts=ts)
                dst_id, dst_name = self._ensure_concept_in_tx(cur, dst_clean, ts=ts)
                if src_id == dst_id:
                    raise ValueError("Self-loop concept link is not permitted")
                cur.execute(
                    """
                    INSERT INTO concept_links(src_id, dst_id, relation, explicit_flag, explicit_weight, co_count, last_co_at, active)
                    VALUES (?, ?, ?, 1, ?, 0, ?, 1)
                    ON CONFLICT(src_id, dst_id, relation) DO UPDATE SET
                        explicit_flag = 1,
                        explicit_weight = excluded.explicit_weight,
                        last_co_at = excluded.last_co_at,
                        active = 1
                    """,
                    (src_id, dst_id, rel, w, ts),
                )
                cur.execute("COMMIT;")
                return {
                    "status": "linked",
                    "src_id": src_id,
                    "src_name": src_name,
                    "dst_id": dst_id,
                    "dst_name": dst_name,
                    "relation": rel,
                    "weight": round(w, 4),
                    "active": True,
                }

            if not pre_src or not pre_dst:
                raise KeyError("Both src_concept and dst_concept must exist for deactivate/activate/delete")

            if action == "delete":
                rc = cur.execute(
                    "DELETE FROM concept_links WHERE src_id = ? AND dst_id = ? AND relation = ?",
                    (pre_src, pre_dst, rel),
                ).rowcount
            else:
                act_val = 1 if action == "activate" else 0
                rc = cur.execute(
                    "UPDATE concept_links SET active = ?, last_co_at = ? WHERE src_id = ? AND dst_id = ? AND relation = ?",
                    (act_val, ts, pre_src, pre_dst, rel),
                ).rowcount
            if rc == 0:
                raise KeyError(f"Link ({src_clean} -[{rel}]-> {dst_clean}) not found")
            cur.execute("COMMIT;")
            return {
                "status": action + ("d" if action.endswith("e") else "ed"),
                "src_id": pre_src,
                "dst_id": pre_dst,
                "relation": rel,
            }
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    def query_dictionary(
        self,
        concept_ref: str,
        *,
        include_inactive: bool = False,
        include_co_occurs: bool = True,
        domain_filter: str | list[str] | None = None,
        limit: int = 24,
    ) -> dict[str, Any]:
        """Read-only semantic dictionary inspection with deterministic tie-break and homonym resolution."""
        if int(limit) < 1:
            raise ValueError("limit must be >= 1")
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

        matches = self.resolve_matching_concepts(concept_ref)
        if not matches:
            return {"status": "not_found", "query": concept_ref}

        c_row = matches[0]
        filter_edges_by_domain = req_domains is not None
        if req_domains and len(matches) > 1:
            dom_matched = [m for m in matches if set(_parse_domains_row(m)) & req_domains]
            if dom_matched:
                c_row = dom_matched[0]
                filter_edges_by_domain = False

        cid = str(c_row["concept_id"])
        c_doms = _parse_domains_row(c_row)
        aliases = [
            r["raw_alias"]
            for r in self._conn.execute(
                "SELECT raw_alias FROM concept_aliases WHERE concept_id = ? ORDER BY raw_alias ASC",
                (cid,),
            ).fetchall()
        ]

        act_clause = "" if include_inactive else "AND l.active = 1"
        co_clause = "" if include_co_occurs else "AND l.explicit_flag = 1"
        rows = self._conn.execute(
            f"""
            SELECT l.*,
                   cs.canonical_name AS src_name, cs.domain AS src_domain, cs.domains_json AS src_domains_json,
                   cd.canonical_name AS dst_name, cd.domain AS dst_domain, cd.domains_json AS dst_domains_json
            FROM concept_links l
            JOIN concepts cs ON cs.concept_id = l.src_id
            JOIN concepts cd ON cd.concept_id = l.dst_id
            WHERE (l.src_id = ? OR l.dst_id = ?) {act_clause} {co_clause}
            """,
            (cid, cid),
        ).fetchall()

        edges: list[dict[str, Any]] = []
        for r in rows:
            s_id, s_name = str(r["src_id"]), str(r["src_name"])
            d_id, d_name = str(r["dst_id"]), str(r["dst_name"])
            s_doms = json.loads(r["src_domains_json"]) if r["src_domains_json"] else [r["src_domain"]]
            d_doms = json.loads(r["dst_domains_json"]) if r["dst_domains_json"] else [r["dst_domain"]]
            if not r["explicit_flag"] and r["relation"] == "co_occurs" and d_id == cid and s_id != cid:
                s_id, d_id = d_id, s_id
                s_name, d_name = d_name, s_name
                s_doms, d_doms = d_doms, s_doms
            other_doms = set(d_doms if s_id == cid else s_doms)
            if filter_edges_by_domain and req_domains and not (other_doms & req_domains):
                continue
            w = self.compute_link_weight(r["explicit_flag"], r["explicit_weight"], r["co_count"])
            edges.append({
                "src_id": s_id,
                "src_name": s_name,
                "src_domains": s_doms,
                "relation": r["relation"],
                "dst_id": d_id,
                "dst_name": d_name,
                "dst_domains": d_doms,
                "weight": w,
                "co_count": int(r["co_count"]),
                "explicit": bool(r["explicit_flag"]),
                "active": bool(r["active"]),
            })
        # Deterministic alphabetical tie-breaking by relation & neighbor canonical_name
        edges.sort(
            key=lambda e: (
                -int(e["active"]),
                -int(e["explicit"]),
                -float(e["weight"]),
                -int(e["co_count"]),
                str(e["relation"]),
                str(e["dst_name"]),
                str(e["src_name"]),
            )
        )

        out: dict[str, Any] = {
            "status": "ok",
            "concept_id": cid,
            "canonical_name": c_row["canonical_name"],
            "domain": c_doms[0],
            "domains": c_doms,
            "summary": c_row["summary"],
            "aliases": aliases,
            "edges": edges[: min(200, int(limit))],
        }
        if len(matches) > 1:
            out["homonym_candidates"] = [
                {
                    "concept_id": str(m["concept_id"]),
                    "canonical_name": str(m["canonical_name"]),
                    "domains": _parse_domains_row(m),
                }
                for m in matches
            ]
        return out

    def _record_co_occurrences_in_tx(
        self, cur: sqlite3.Cursor, concept_ids: list[str], ts: float
    ) -> None:
        if self.config.stage < 3 or len(concept_ids) < 2:
            return
        uniq = sorted(set(concept_ids))
        if len(uniq) < 2:
            return
        touched: set[str] = set()
        for i in range(len(uniq)):
            for j in range(i + 1, len(uniq)):
                a, b = uniq[i], uniq[j]
                cur.execute(
                    """
                    INSERT INTO concept_links(src_id, dst_id, relation, explicit_flag, explicit_weight, co_count, last_co_at, active)
                    VALUES (?, ?, 'co_occurs', 0, 0.0, 1, ?, 1)
                    ON CONFLICT(src_id, dst_id, relation) DO UPDATE SET
                        co_count = concept_links.co_count + 1,
                        last_co_at = excluded.last_co_at,
                        active = 1
                    """,
                    (a, b, ts),
                )
                touched.add(a)
                touched.add(b)

        cap_est = self.config.co_established_slots
        cap_grow = self.config.co_growing_slots
        cap_prob = self.config.co_probation_slots
        total_cap = cap_est + cap_grow + cap_prob

        for cid in touched:
            auto_rows = cur.execute(
                """
                SELECT src_id, dst_id, co_count, last_co_at
                FROM concept_links
                WHERE (src_id = ? OR dst_id = ?) AND explicit_flag = 0 AND relation = 'co_occurs'
                """,
                (cid, cid),
            ).fetchall()
            if len(auto_rows) <= total_cap:
                continue

            by_strength = sorted(
                auto_rows,
                key=lambda r: (int(r["co_count"]), float(r["last_co_at"])),
                reverse=True,
            )
            established = {(r["src_id"], r["dst_id"]) for r in by_strength[:cap_est]}
            rem1 = [r for r in by_strength[cap_est:]]
            recurring_recent = sorted(
                [r for r in rem1 if int(r["co_count"]) >= 2],
                key=lambda r: (float(r["last_co_at"]), int(r["co_count"])),
                reverse=True,
            )[:cap_grow]
            growing = {(r["src_id"], r["dst_id"]) for r in recurring_recent}
            rem2 = [r for r in rem1 if (r["src_id"], r["dst_id"]) not in growing]
            rem2.sort(key=lambda r: float(r["last_co_at"]), reverse=True)
            probation_cap = max(cap_prob, total_cap - len(established) - len(growing))
            probation = {(r["src_id"], r["dst_id"]) for r in rem2[:probation_cap]}
            keep_pairs = established | growing | probation

            for r in auto_rows:
                pair = (r["src_id"], r["dst_id"])
                if pair not in keep_pairs:
                    cur.execute(
                        "DELETE FROM concept_links WHERE src_id = ? AND dst_id = ? AND relation = 'co_occurs' AND explicit_flag = 0",
                        pair,
                    )

    # ------------------------------------------------------------------
    # Episodic Timeline & Role Frames (エピソード記憶: episodes / frames / slots)
    # ------------------------------------------------------------------

    def resolve_active_frame_chain(self, frame_id: str) -> tuple[sqlite3.Row, list[str]]:
        visited: list[str] = []
        curr_id = frame_id
        curr_row: sqlite3.Row | None = None
        while True:
            row = self._conn.execute("SELECT * FROM frames WHERE frame_id = ?", (curr_id,)).fetchone()
            if row is None:
                break
            curr_row = row
            nxt = row["superseded_by"]
            if not nxt or nxt == curr_id or nxt in visited:
                break
            visited.append(curr_id)
            curr_id = str(nxt)
        if curr_row is None:
            raise KeyError(f"Frame '{frame_id}' not found")
        return curr_row, visited

    def list_qualifying_cross_window_updates(
        self,
        *,
        since_int_id: int,
        current_session_id: str,
        seen_cids: set[str],
        seen_fids: set[str],
        exclude_fid: str | None = None,
    ) -> tuple[list[tuple[int, dict[str, Any]]], int, int]:
        """Return `(qualifying_batch_up_to_128, exact_total_count, max_iid)` for cross-window `user_stated` updates."""
        max_iid = self.current_max_int_id()
        clean_seen_cids = sorted(c for c in seen_cids if c)
        clean_seen_fids = sorted(f for f in seen_fids if f)
        if max_iid <= since_int_id or (not clean_seen_cids and not clean_seen_fids):
            return [], 0, max_iid

        blocked_writers = [current_session_id] if current_session_id else []
        clauses: list[str] = [
            "f.int_id > ?",
            "f.superseded_by IS NULL",
            "f.source_kind = 'user_stated'",
        ]
        params: list[Any] = [int(since_int_id)]

        if exclude_fid:
            clauses.append("f.frame_id != ?")
            params.append(str(exclude_fid))

        if blocked_writers:
            bw_ph = ",".join("?" for _ in blocked_writers)
            clauses.append(f"f.writer_session_id NOT IN ({bw_ph})")
            params.extend(blocked_writers)
            clauses.append(f"f.writer_hook_sid NOT IN ({bw_ph})")
            params.extend(blocked_writers)

        touch_parts: list[str] = []
        if clean_seen_cids:
            sc_ph = ",".join("?" for _ in clean_seen_cids)
            touch_parts.append(
                f"EXISTS (SELECT 1 FROM frame_slots s WHERE s.frame_id = f.frame_id AND s.concept_id IN ({sc_ph}))"
            )
            params.extend(clean_seen_cids)
        if clean_seen_fids:
            sf_ph = ",".join("?" for _ in clean_seen_fids)
            touch_parts.append(
                f"EXISTS (SELECT 1 FROM frames prev WHERE prev.superseded_by = f.frame_id AND prev.frame_id IN ({sf_ph}))"
            )
            params.extend(clean_seen_fids)

        clauses.append("(" + " OR ".join(touch_parts) + ")")
        where_sql = " AND ".join(clauses)

        rows = self._conn.execute(
            f"""
            SELECT f.* FROM frames f
            WHERE {where_sql}
            ORDER BY f.int_id ASC
            LIMIT 128
            """,
            params,
        ).fetchall()
        if not rows:
            return [], 0, max_iid

        if len(rows) >= 128:
            total_count = int(
                self._conn.execute(f"SELECT COUNT(*) FROM frames f WHERE {where_sql}", params).fetchone()[0]
            )
        else:
            total_count = len(rows)

        qualifying: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            iid = int(r["int_id"])
            fid = str(r["frame_id"])
            prev_sup = self._conn.execute(
                "SELECT frame_id FROM frames WHERE superseded_by = ? LIMIT 1", (fid,)
            ).fetchone()
            prev_sup_id = str(prev_sup["frame_id"]) if prev_sup else None
            qualifying.append((
                iid,
                {
                    "frame_id": fid,
                    "title": str(r["title"])[:64],
                    "event_time": str(r["event_time"]),
                    "recorded_at": _iso_utc(float(r["recorded_at"])),
                    "source_kind": "user_stated",
                    "supersedes_previous_id": prev_sup_id,
                },
            ))
        return qualifying, total_count, max_iid

    def find_recent_cross_window_updates(
        self,
        *,
        since_int_id: int,
        current_session_id: str,
        seen_cids: set[str],
        seen_fids: set[str],
        exclude_fid: str | None = None,
        limit: int = 2,
    ) -> tuple[list[dict[str, Any]], int, int]:
        qualifying, total_count, max_iid = self.list_qualifying_cross_window_updates(
            since_int_id=since_int_id,
            current_session_id=current_session_id,
            seen_cids=seen_cids,
            seen_fids=seen_fids,
            exclude_fid=exclude_fid,
        )
        if not qualifying:
            return [], 0, max_iid
        lim = max(1, int(limit))
        batch = qualifying[:lim]
        remaining = max(0, total_count - len(batch))
        new_cursor = batch[-1][0] if remaining > 0 else max_iid
        return [item for _iid, item in batch], remaining, new_cursor

    def _merge_slots_into_existing_frame_in_tx(
        self,
        cur: sqlite3.Cursor,
        *,
        fid: str,
        int_id: int,
        clean_roles: dict[str, str],
        clean_concepts: list[str],
        ts: float,
    ) -> None:
        bound_cids: list[str] = []
        slot_entries: list[tuple[str, str, str]] = []
        for role_key, raw_val in clean_roles.items():
            cid, _ = self._ensure_concept_in_tx(cur, raw_val, ts=ts)
            bound_cids.append(cid)
            slot_entries.append((role_key, cid, raw_val))
        for c_val in clean_concepts:
            cid, _ = self._ensure_concept_in_tx(cur, c_val, ts=ts)
            bound_cids.append(cid)
            if not any(cid == scid for _rk, scid, _rv in slot_entries):
                slot_entries.append(("topic", cid, c_val))
        for rk, cid, rv in slot_entries:
            cur.execute(
                "INSERT OR IGNORE INTO frame_slots(frame_id, role, concept_id, raw_fill) VALUES (?, ?, ?, ?)",
                (fid, rk, cid, rv),
            )
            cur.execute(
                "INSERT OR REPLACE INTO short_pins(pin, int_id, tf_q) VALUES (?, ?, ?)",
                (f"role:{rk}:{cid}", int_id, 300),
            )
        for cid in set(bound_cids):
            cur.execute(
                """
                INSERT INTO short_pins(pin, int_id, tf_q) VALUES (?, ?, 250)
                ON CONFLICT(pin, int_id) DO UPDATE SET tf_q = MAX(short_pins.tf_q, 250)
                """,
                (f"cid:{cid}", int_id),
            )

    def record_episode(
        self,
        *,
        content: str,
        concepts: list[str] | None = None,
        roles: dict[str, str] | None = None,
        title: str = "",
        episode_id: str | None = None,
        episode_title: str = "",
        event_time: str | float | None = None,
        source_kind: str = "agent_inferred",
        importance: float = 0.5,
        supersedes_id: str | None = None,
        supersede_reason: str = "",
        resolves_gap_id: str | None = None,
        allow_duplicate: bool = False,
        writer_session_id: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be a non-empty string")
        clean_content = content.strip()
        if len(clean_content.encode("utf-8")) > self.config.max_frame_content_bytes:
            raise ValueError(f"content exceeds max limit of {self.config.max_frame_content_bytes} UTF-8 bytes")

        if concepts is not None and (not isinstance(concepts, list) or not all(isinstance(x, str) for x in concepts)):
            raise TypeError("concepts must be a list of strings")
        if roles is not None:
            if not isinstance(roles, dict):
                raise TypeError("roles must be a dict mapping role -> concept name string")
            bad_roles = set(roles.keys()) - VALID_ROLES
            if bad_roles:
                raise ValueError(f"Unsupported role keys {sorted(bad_roles)}; valid roles: {sorted(VALID_ROLES)}")
            for rk, rv in roles.items():
                if not isinstance(rv, str):
                    raise TypeError(f"Role value for '{rk}' must be a string, got {type(rv).__name__}")

        clean_concepts = [c.strip() for c in (concepts or []) if c.strip()]
        clean_roles = {k: v.strip() for k, v in (roles or {}).items() if v.strip()}
        if not clean_concepts and not clean_roles:
            raise ValueError(
                "At least 1 concept is required in 'concepts' or 'roles' so the memory connects to the Concept Board."
            )

        if source_kind not in VALID_SOURCE_KINDS:
            raise ValueError(f"Invalid source_kind '{source_kind}'; valid: {sorted(VALID_SOURCE_KINDS)}")

        imp_f = float(importance)
        if not math.isfinite(imp_f) or not (0.0 <= imp_f <= 1.0):
            raise ValueError("importance must be a finite number between 0.0 and 1.0")

        ts = time.time() if now is None else float(now)
        has_explicit_ev_time = event_time is not None and (not isinstance(event_time, str) or event_time.strip() != "")
        ev_iso, ev_epoch = _parse_event_time(event_time, ts)
        content_hash = hashlib.sha256(normalize_alias_key(clean_content).encode("utf-8")).hexdigest()[:24]
        t_cap = self.config.max_frame_title_chars
        raw_t = title.strip() if title and title.strip() else clean_content.splitlines()[0][:80]
        clean_title = ((raw_t[: t_cap - 1] + "…") if len(raw_t) > t_cap else raw_t).strip()
        clean_writer = str(writer_session_id or "").strip()[:64]

        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            tip_row: sqlite3.Row | None = None

            if supersedes_id:
                target_sid = str(supersedes_id).strip()
                direct_row = cur.execute("SELECT * FROM frames WHERE frame_id = ?", (target_sid,)).fetchone()
                if direct_row is None:
                    raise KeyError(f"Frame '{target_sid}' not found")
                if direct_row["superseded_by"] is not None:
                    active_tip, _ = self.resolve_active_frame_chain(target_sid)
                    raise ValueError(
                        f"Frame '{target_sid}' has already been superseded (active tip is '{active_tip['frame_id']}'). "
                        f"Pass supersedes_id='{active_tip['frame_id']}' instead."
                    )
                tip_row = direct_row
                if tip_row["source_kind"] == "user_stated" and source_kind != "user_stated":
                    raise PermissionError(
                        "Cannot supersede a 'user_stated' frame with non-user source_kind. "
                        "If the user requested this correction, pass source_kind='user_stated' explicitly."
                    )
                eff_ep_id = str(tip_row["episode_id"])
                eff_seq_no = int(tip_row["seq_no"])
                if not has_explicit_ev_time:
                    ev_iso = str(tip_row["event_time"])
                    ev_epoch = float(tip_row["event_epoch"])
            else:
                if episode_id and str(episode_id).strip():
                    eff_ep_id = str(episode_id).strip()
                else:
                    if not allow_duplicate:
                        recent_dup = cur.execute(
                            """
                            SELECT int_id, frame_id, episode_id, seq_no, event_epoch, stability FROM frames
                            WHERE content_hash = ? AND superseded_by IS NULL
                              AND (? - recorded_at) <= 60.0 AND ABS(? - event_epoch) <= 60.0
                            ORDER BY int_id DESC LIMIT 1
                            """,
                            (content_hash, ts, ev_epoch),
                        ).fetchone()
                        if recent_dup is not None:
                            fid_dup = str(recent_dup["frame_id"])
                            self._merge_slots_into_existing_frame_in_tx(
                                cur,
                                fid=fid_dup,
                                int_id=int(recent_dup["int_id"]),
                                clean_roles=clean_roles,
                                clean_concepts=clean_concepts,
                                ts=ts,
                            )
                            s_old = float(recent_dup["stability"])
                            s_new = min(self.config.stability_max, s_old + self.config.eta_stability * (self.config.stability_max - s_old))
                            cur.execute(
                                "UPDATE frames SET access_count = access_count + 1, stability = ? WHERE frame_id = ?",
                                (s_new, fid_dup),
                            )
                            cur.execute("COMMIT;")
                            return {
                                "status": "dedup_merged",
                                "frame_id": fid_dup,
                                "episode_id": str(recent_dup["episode_id"]),
                                "seq_no": int(recent_dup["seq_no"]),
                                "event_time": ev_iso,
                                "recorded_at": _iso_utc(ts),
                            }
                    eff_ep_id = f"ep_{uuid.uuid4().hex[:10]}"

                ep_row = cur.execute("SELECT * FROM episodes WHERE episode_id = ?", (eff_ep_id,)).fetchone()
                if ep_row is None:
                    cur.execute(
                        "INSERT INTO episodes(episode_id, title, started_at, started_iso, updated_at) VALUES (?, ?, ?, ?, ?)",
                        (
                            eff_ep_id,
                            (((episode_title.strip()[: t_cap - 1] + "…") if len(episode_title.strip()) > t_cap else episode_title.strip()) or clean_title),
                            ev_epoch,
                            ev_iso,
                            ts,
                        ),
                    )
                    eff_seq_no = 1
                else:
                    if not allow_duplicate:
                        ep_dup = cur.execute(
                            """
                            SELECT int_id, frame_id, seq_no, stability FROM frames
                            WHERE episode_id = ? AND content_hash = ? AND superseded_by IS NULL
                              AND ABS(? - event_epoch) <= 60.0
                            LIMIT 1
                            """,
                            (eff_ep_id, content_hash, ev_epoch),
                        ).fetchone()
                        if ep_dup is not None:
                            fid_dup = str(ep_dup["frame_id"])
                            self._merge_slots_into_existing_frame_in_tx(
                                cur,
                                fid=fid_dup,
                                int_id=int(ep_dup["int_id"]),
                                clean_roles=clean_roles,
                                clean_concepts=clean_concepts,
                                ts=ts,
                            )
                            s_old = float(ep_dup["stability"])
                            s_new = min(self.config.stability_max, s_old + self.config.eta_stability * (self.config.stability_max - s_old))
                            cur.execute(
                                "UPDATE frames SET access_count = access_count + 1, stability = ? WHERE frame_id = ?",
                                (s_new, fid_dup),
                            )
                            cur.execute("COMMIT;")
                            return {
                                "status": "dedup_merged",
                                "frame_id": fid_dup,
                                "episode_id": eff_ep_id,
                                "seq_no": int(ep_dup["seq_no"]),
                                "event_time": ev_iso,
                                "recorded_at": _iso_utc(ts),
                            }

                    max_seq = cur.execute(
                        "SELECT COALESCE(MAX(seq_no), 0) FROM frames WHERE episode_id = ?",
                        (eff_ep_id,),
                    ).fetchone()[0]
                    eff_seq_no = int(max_seq) + 1
                    cur.execute(
                        "UPDATE episodes SET updated_at = ?, started_at = MIN(started_at, ?) WHERE episode_id = ?",
                        (ts, ev_epoch, eff_ep_id),
                    )

            bound_cids: list[str] = []
            slot_entries: list[tuple[str, str, str]] = []
            for role_key, raw_val in clean_roles.items():
                cid, _cname = self._ensure_concept_in_tx(cur, raw_val, ts=ts)
                bound_cids.append(cid)
                slot_entries.append((role_key, cid, raw_val))

            for c_val in clean_concepts:
                cid, _cname = self._ensure_concept_in_tx(cur, c_val, ts=ts)
                bound_cids.append(cid)
                if not any(cid == scid for _rk, scid, _rv in slot_entries):
                    slot_entries.append(("topic", cid, c_val))

            for cid in set(bound_cids):
                cur.execute("UPDATE concepts SET miss_streak = 0, updated_at = ? WHERE concept_id = ?", (ts, cid))

            pins, _fts = extract_index_tokens(f"{clean_title}\n{clean_content}", is_query=False)
            for cid in set(bound_cids):
                pins[f"cid:{cid}"] = pins.get(f"cid:{cid}", 0.0) + 2.5
            for r_key, cid, _rv in slot_entries:
                pins[f"role:{r_key}:{cid}"] = 3.0

            compact_pins = self._compact_doc_pins(pins)

            clean_hook_writer = ""

            frame_id = f"frm_{uuid.uuid4().hex[:12]}"
            cur.execute(
                """
                INSERT INTO frames(
                    frame_id, episode_id, seq_no, event_time, event_epoch, recorded_at,
                    title, content, content_hash, doc_pin_len, source_kind,
                    importance, stability, access_count, superseded_by, supersede_reason,
                    writer_session_id, writer_hook_sid
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, '', ?, ?)
                """,
                (
                    frame_id, eff_ep_id, eff_seq_no, ev_iso, ev_epoch, ts,
                    clean_title, clean_content, content_hash, max(1, len(compact_pins)),
                    source_kind, imp_f, self.config.stability_init, clean_writer, clean_hook_writer,
                ),
            )
            int_id = int(cur.lastrowid)

            cur.execute(
                "INSERT INTO frames_fts(rowid, title, content) VALUES (?, ?, ?)",
                (int_id, clean_title, clean_content),
            )
            cur.executemany(
                "INSERT OR REPLACE INTO short_pins(pin, int_id, tf_q) VALUES (?, ?, ?)",
                [(p, int_id, q) for p, q in compact_pins.items()],
            )
            cur.executemany(
                "INSERT OR IGNORE INTO frame_slots(frame_id, role, concept_id, raw_fill) VALUES (?, ?, ?, ?)",
                [(frame_id, rk, cid, rv) for rk, cid, rv in slot_entries],
            )

            if tip_row is not None:
                cur.execute(
                    "UPDATE frames SET superseded_by = ?, supersede_reason = ? WHERE frame_id = ?",
                    (frame_id, supersede_reason.strip(), tip_row["frame_id"]),
                )

            self._record_co_occurrences_in_tx(cur, bound_cids, ts)

            closed_gap_id: str | None = None
            gap_warning: str | None = None
            if resolves_gap_id and str(resolves_gap_id).strip():
                gid = str(resolves_gap_id).strip()
                rc = cur.execute(
                    """
                    UPDATE open_gaps
                    SET status = 'resolved', resolved_by_frame_id = ?, updated_at = ?
                    WHERE gap_id = ? AND status = 'open'
                    """,
                    (frame_id, ts, gid),
                ).rowcount
                if rc > 0:
                    closed_gap_id = gid
                else:
                    gap_warning = f"resolves_gap_id '{gid}' was not found or is already closed."

            maybe_resolves = self._find_matching_open_gaps_in_tx(
                cur,
                set(bound_cids),
                set(compact_pins.keys()),
                frame_text=f"{clean_title}\n{clean_content}",
            )

            similar_existing = self._find_similar_frames_fast_in_tx(
                cur,
                exclude_int_id=int_id,
                compact_pins=compact_pins,
            )

            cur.execute("COMMIT;")
            out_res: dict[str, Any] = {
                "status": "superseded" if tip_row is not None else "recorded",
                "frame_id": frame_id,
                "episode_id": eff_ep_id,
                "seq_no": eff_seq_no,
                "event_time": ev_iso,
                "recorded_at": _iso_utc(ts),
                "title": clean_title,
                "source_kind": source_kind,
                "bound_concepts": sorted(set(bound_cids)),
                "superseded_previous_id": str(tip_row["frame_id"]) if tip_row is not None else None,
                "resolved_gap_id": closed_gap_id,
                "maybe_resolves": maybe_resolves,
                "similar_existing": similar_existing,
            }
            if gap_warning:
                out_res["warning"] = gap_warning
            return out_res
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    def _find_similar_frames_fast_in_tx(
        self,
        cur: sqlite3.Cursor,
        *,
        exclude_int_id: int,
        compact_pins: dict[str, int],
    ) -> list[dict[str, Any]]:
        """O(1) lexical probe excluding high-fanout `cid:*` hub pins."""
        lexical_pins = [
            (p, q)
            for p, q in compact_pins.items()
            if not p.startswith(("cid:", "role:", "kj1:")) and q >= 120
        ]
        lexical_pins.sort(key=lambda pq: (len(pq[0]), pq[1]), reverse=True)
        probe_pins = [p for p, _q in lexical_pins[:5]]
        if not probe_pins:
            return []

        ph = ",".join("?" for _ in probe_pins)
        cand_rows = cur.execute(
            f"""
            SELECT f.frame_id, f.title, f.event_time, f.recorded_at, f.source_kind, COUNT(*) AS shared_cnt
            FROM short_pins sp
            JOIN frames f ON f.int_id = sp.int_id
            WHERE sp.pin IN ({ph}) AND sp.int_id != ? AND f.superseded_by IS NULL
            GROUP BY sp.int_id
            HAVING shared_cnt >= ?
            ORDER BY shared_cnt DESC, sp.int_id DESC
            LIMIT 2
            """,
            (*probe_pins, exclude_int_id, min(2, len(probe_pins))),
        ).fetchall()

        denom = max(1, len(probe_pins))
        return [
            {
                "frame_id": str(r["frame_id"]),
                "title": str(r["title"]),
                "event_time": str(r["event_time"]),
                "recorded_at": _iso_utc(float(r["recorded_at"])),
                "source_kind": str(r["source_kind"]),
                "match_score": round(min(1.0, int(r["shared_cnt"]) / denom), 4),
            }
            for r in cand_rows
        ]

    def step_timeline(
        self,
        *,
        episode_id: str | None = None,
        frame_id: str | None = None,
        direction: str = "around",
        order_by: str = "seq_no",
        limit: int = 5,
        full_content: bool = False,
        include_superseded: bool = False,
    ) -> dict[str, Any]:
        if direction not in ("around", "next", "prev", "head", "tail"):
            raise ValueError("direction must be one of: 'around', 'next', 'prev', 'head', 'tail'")
        if order_by not in ("seq_no", "event_time"):
            raise ValueError("order_by must be 'seq_no' or 'event_time'")
        if int(limit) < 1:
            raise ValueError("limit must be >= 1")
        lim = min(50, int(limit))

        anchor_fid: str | None = None
        anchor_seq: int | None = None
        target_ep = (episode_id or "").strip()

        if frame_id and str(frame_id).strip():
            frow, _ = self.resolve_active_frame_chain(str(frame_id).strip())
            target_ep = str(frow["episode_id"])
            anchor_seq = int(frow["seq_no"])
            anchor_fid = str(frow["frame_id"])

        if not target_ep:
            raise ValueError("Specify either episode_id or frame_id")

        ep_row = self._conn.execute("SELECT * FROM episodes WHERE episode_id = ?", (target_ep,)).fetchone()
        if ep_row is None:
            raise KeyError(f"Episode '{target_ep}' not found")

        active_filter = "" if include_superseded else "AND superseded_by IS NULL"
        order_sql = (
            "seq_no ASC, recorded_at ASC, int_id ASC"
            if order_by == "seq_no"
            else "event_epoch ASC, seq_no ASC, int_id ASC"
        )
        all_frames = self._conn.execute(
            f"""
            SELECT * FROM frames
            WHERE episode_id = ? {active_filter}
            ORDER BY {order_sql}
            """,
            (target_ep,),
        ).fetchall()

        center_idx: int | None = None
        if anchor_fid is not None:
            for idx, r in enumerate(all_frames):
                if str(r["frame_id"]) == anchor_fid or (order_by == "seq_no" and int(r["seq_no"]) == anchor_seq):
                    center_idx = idx
                    break

        if direction == "head" or (center_idx is None and direction in ("around", "next")):
            selected = all_frames[:lim]
        elif direction == "tail" or (center_idx is None and direction == "prev"):
            selected = all_frames[-lim:]
        elif direction == "around":
            half = lim // 2
            start = max(0, int(center_idx) - half)
            selected = all_frames[start : start + lim]
        elif direction == "next":
            selected = all_frames[int(center_idx) + 1 : int(center_idx) + 1 + lim]
        else:
            start = max(0, int(center_idx) - lim)
            selected = all_frames[start : int(center_idx)]

        prev_ep = self._conn.execute(
            """
            SELECT episode_id FROM episodes
            WHERE (started_at < ?) OR (started_at = ? AND episode_id < ?)
            ORDER BY started_at DESC, episode_id DESC LIMIT 1
            """,
            (ep_row["started_at"], ep_row["started_at"], target_ep),
        ).fetchone()
        next_ep = self._conn.execute(
            """
            SELECT episode_id FROM episodes
            WHERE (started_at > ?) OR (started_at = ? AND episode_id > ?)
            ORDER BY started_at ASC, episode_id ASC LIMIT 1
            """,
            (ep_row["started_at"], ep_row["started_at"], target_ep),
        ).fetchone()

        frames_out = [self.format_frame_dict(r, full_content=full_content) for r in selected]
        return {
            "status": "ok",
            "episode_id": target_ep,
            "episode_title": ep_row["title"],
            "order_by": order_by,
            "total_active_frames": len(all_frames),
            "prev_episode_id": str(prev_ep["episode_id"]) if prev_ep else None,
            "next_episode_id": str(next_ep["episode_id"]) if next_ep else None,
            "frames": frames_out,
        }

    def format_frame_dict(self, row: sqlite3.Row, *, full_content: bool = False, preview_chars: int = 400) -> dict[str, Any]:
        fid = str(row["frame_id"])
        slots = self._conn.execute(
            """
            SELECT s.role, s.concept_id, c.canonical_name, c.domain, c.domains_json
            FROM frame_slots s
            LEFT JOIN concepts c ON c.concept_id = s.concept_id
            WHERE s.frame_id = ?
            ORDER BY s.role ASC, c.canonical_name ASC
            """,
            (fid,),
        ).fetchall()
        roles_map: dict[str, list[str]] = {}
        concept_domains: dict[str, list[str]] = {}
        cids: list[str] = []
        for sl in slots:
            rname = str(sl["role"])
            cname = str(sl["canonical_name"] or sl["concept_id"])
            roles_map.setdefault(rname, []).append(cname)
            cids.append(str(sl["concept_id"]))
            if sl["domains_json"]:
                try:
                    concept_domains[cname] = json.loads(sl["domains_json"])
                except Exception:
                    concept_domains[cname] = [str(sl["domain"] or DEFAULT_BOARD_DOMAIN)]
            elif sl["domain"]:
                concept_domains[cname] = [str(sl["domain"])]

        raw_text = str(row["content"])
        if full_content or len(raw_text) <= preview_chars:
            body = raw_text
            truncated = False
        else:
            body = raw_text[:preview_chars] + "…"
            truncated = True

        prev_sup = self._conn.execute(
            "SELECT frame_id FROM frames WHERE superseded_by = ? LIMIT 1", (fid,)
        ).fetchone()

        out: dict[str, Any] = {
            "frame_id": fid,
            "episode_id": str(row["episode_id"]),
            "seq_no": int(row["seq_no"]),
            "event_time": str(row["event_time"]),
            "recorded_at": _iso_utc(float(row["recorded_at"])),
            "title": str(row["title"]),
            "content": body,
            "truncated": truncated,
            "full_char_length": len(raw_text),
            "source_kind": str(row["source_kind"]),
            "roles": roles_map,
            "concept_domains": concept_domains,
            "concept_ids": sorted(set(cids)),
        }
        if prev_sup is not None:
            out["supersedes_previous_id"] = str(prev_sup["frame_id"])
        if row["superseded_by"]:
            out["superseded_by"] = str(row["superseded_by"])
        return out

    # ------------------------------------------------------------------
    # Open Curiosities (気になる: open_gaps) & Per-Window Priming
    # ------------------------------------------------------------------

    def _find_matching_open_gaps_in_tx(
        self,
        cur: sqlite3.Cursor,
        concept_ids: set[str],
        pin_keys: set[str],
        frame_text: str = "",
    ) -> list[dict[str, Any]]:
        if self.config.stage < 3:
            return []
        rows = cur.execute(
            "SELECT gap_id, question_text, focus_concepts_json, focus_pins_json FROM open_gaps WHERE status = 'open'"
        ).fetchall()
        if not rows:
            return []

        amap: dict[str, list[str]] = {}
        for ar in cur.execute("SELECT alias_norm, concept_id FROM concept_aliases").fetchall():
            amap.setdefault(str(ar["alias_norm"]), []).append(str(ar["concept_id"]))

        eff_cids = set(concept_ids)
        if frame_text and amap:
            eff_cids.update(find_safe_aliases_in_text(frame_text, amap))

        matches: list[dict[str, Any]] = []
        for r in rows:
            g_cids = set(json.loads(r["focus_concepts_json"]))
            if amap:
                g_cids.update(find_safe_aliases_in_text(str(r["question_text"]), amap))
            g_pins = set(json.loads(r["focus_pins_json"]))
            c_hit = (len(g_cids & eff_cids) / len(g_cids)) if g_cids else 0.0
            p_hit = (len(g_pins & pin_keys) / len(g_pins)) if g_pins else 0.0
            if c_hit >= 0.50 or p_hit >= 0.50:
                matches.append({
                    "gap_id": str(r["gap_id"]),
                    "question": str(r["question_text"]),
                })
        return matches[:3]

    def register_open_gap(
        self,
        *,
        question_text: str,
        focus_concept_ids: list[str],
        focus_pins: list[str],
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        q_clean = str(question_text).strip()[:400]
        if not q_clean:
            raise ValueError("question_text must be non-empty")

        cset = sorted(set(focus_concept_ids))
        pset = sorted(set(focus_pins))[:24]

        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            existing = cur.execute(
                "SELECT * FROM open_gaps WHERE status = 'open'"
            ).fetchall()
            for r in existing:
                same_q = normalize_alias_key(r["question_text"]) == normalize_alias_key(q_clean)
                rcids = json.loads(r["focus_concepts_json"])
                same_cids = bool(cset) and (rcids == cset) and same_q
                if same_q or same_cids:
                    p_new = min(1.0, float(r["gap_pressure"]) + 0.15)
                    cur.execute(
                        "UPDATE open_gaps SET gap_pressure = ?, updated_at = ? WHERE gap_id = ?",
                        (p_new, ts, r["gap_id"]),
                    )
                    cur.execute("COMMIT;")
                    return {"gap_id": str(r["gap_id"]), "question": str(r["question_text"]), "pressure": round(p_new, 3), "merged": True}

            gid = f"gap_{uuid.uuid4().hex[:10]}"
            cur.execute(
                """
                INSERT INTO open_gaps(gap_id, question_text, focus_concepts_json, focus_pins_json, gap_pressure, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (gid, q_clean, json.dumps(cset), json.dumps(pset), self.config.gap_init_pressure, ts, ts),
            )

            open_rows = cur.execute("SELECT * FROM open_gaps WHERE status = 'open'").fetchall()
            if len(open_rows) > self.config.open_gaps_max:
                scored = []
                for r in open_rows:
                    age_d = max(0.0, (ts - float(r["updated_at"])) / 86400.0)
                    g_eff = float(r["gap_pressure"]) * math.exp(-age_d / self.config.gap_decay_tau_days)
                    scored.append((g_eff, str(r["gap_id"])))
                scored.sort(key=lambda x: x[0])
                excess = len(open_rows) - self.config.open_gaps_max
                for _sc, drop_id in scored[:excess]:
                    cur.execute("UPDATE open_gaps SET status = 'dormant', updated_at = ? WHERE gap_id = ?", (ts, drop_id))

            cur.execute("COMMIT;")
            return {"gap_id": gid, "question": q_clean, "pressure": self.config.gap_init_pressure, "merged": False}
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    def resolve_gap(
        self, *, gap_id: str, action: str = "resolve", note: str = "", frame_id: str | None = None, now: float | None = None
    ) -> dict[str, Any]:
        if action not in ("resolve", "dismiss"):
            raise ValueError("action must be 'resolve' or 'dismiss'")
        ts = time.time() if now is None else float(now)
        new_status = "resolved" if action == "resolve" else "dismissed"
        rc = self._conn.execute(
            """
            UPDATE open_gaps
            SET status = ?, resolution_note = ?, resolved_by_frame_id = COALESCE(?, resolved_by_frame_id), updated_at = ?
            WHERE gap_id = ?
            """,
            (new_status, str(note).strip()[:400], frame_id, ts, str(gap_id).strip()),
        ).rowcount
        if rc == 0:
            raise KeyError(f"Gap '{gap_id}' not found")
        return {"status": new_status, "gap_id": gap_id}

    def list_open_gaps(self, *, now: float | None = None, limit: int = 5) -> list[dict[str, Any]]:
        ts = time.time() if now is None else float(now)
        rows = self._conn.execute("SELECT * FROM open_gaps WHERE status = 'open' ORDER BY gap_id ASC").fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            age_d = max(0.0, (ts - float(r["updated_at"])) / 86400.0)
            g_eff = float(r["gap_pressure"]) * math.exp(-age_d / self.config.gap_decay_tau_days)
            items.append({
                "gap_id": str(r["gap_id"]),
                "question": str(r["question_text"]),
                "effective_pressure": round(g_eff, 4),
                "concept_ids": json.loads(r["focus_concepts_json"]),
                "focus_pins": json.loads(r["focus_pins_json"]),
            })
        items.sort(key=lambda x: (-x["effective_pressure"], x["gap_id"]))
        return items[:limit]

    def load_session_priming(
        self,
        session_id: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        _ = now
        row = self._conn.execute(
            "SELECT state_json, updated_at FROM priming_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is not None:
            st = json.loads(row["state_json"])
            st["has_existing_row"] = True
            if "last_notified_int_id" not in st:
                seen_ts = float(st.get("last_seen_at", row["updated_at"]))
                old_iid = self._conn.execute(
                    "SELECT COALESCE(MAX(int_id), 0) FROM frames WHERE recorded_at <= ?",
                    (seen_ts + 1e-5,),
                ).fetchone()[0]
                st["last_notified_int_id"] = int(old_iid)
            return st

        return {
            "c1": {},
            "c2": {},
            "ctx": {},
            "last_focal_fid": None,
            "focal_age": 0,
            "followup_count": 0,
            "seen_cids": [],
            "seen_fids": [],
            "last_notified_int_id": self.current_max_int_id(),
            "curiosities_shown": False,
            "has_existing_row": False,
        }

    def save_session_priming(self, session_id: str, state: dict[str, Any], now: float | None = None) -> None:
        ts = time.time() if now is None else float(now)
        clean_state = {k: v for k, v in state.items() if k != "has_existing_row"}
        clean_state["last_seen_at"] = ts
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            cur.execute(
                """
                INSERT INTO priming_sessions(session_id, state_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (session_id, json.dumps(clean_state, ensure_ascii=False, allow_nan=False), ts),
            )
            rows = cur.execute("SELECT session_id FROM priming_sessions ORDER BY updated_at DESC").fetchall()
            if len(rows) > self.config.max_priming_sessions:
                for old_r in rows[self.config.max_priming_sessions :]:
                    cur.execute("DELETE FROM priming_sessions WHERE session_id = ?", (old_r["session_id"],))
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise
