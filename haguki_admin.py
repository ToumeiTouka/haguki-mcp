#!/usr/bin/env python3
"""Human-Only Local Administration CLI for HAGUKI MCP v1.0.0 (Not exposed over MCP).

Provides physical secret erasure, online backup snapshots, profile inspection, and clean packaging:
  - `PRAGMA secure_delete = ON` zero-wipes deleted B-tree cells in place.
  - Updates `episodes.title` if the purged frame's title had been copied to the episode header.
  - Runs `INSERT INTO frames_fts(frames_fts) VALUES ('rebuild')` so FTS5 inverted segments purge tombstones.
  - Runs `PRAGMA wal_checkpoint(TRUNCATE)` + `VACUUM`.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True

from haguki_core.config import HagukiConfig
from haguki_core.storage import VALID_ROLES, HagukiStorage


def cmd_inspect(cfg: HagukiConfig) -> int:
    st = HagukiStorage(cfg)
    conn = st._conn
    try:
        dom_rows = conn.execute(
            "SELECT domain, COUNT(*) AS cnt FROM concepts GROUP BY domain ORDER BY cnt DESC"
        ).fetchall()
        ver_row = conn.execute("SELECT value FROM meta_state WHERE key = 'schema_version'").fetchone()
        counts = {
            "profile_id": cfg.profile_id,
            "schema_version": str(ver_row["value"]) if ver_row else "1.0.0",
            "db_size_bytes": cfg.db_path.stat().st_size if cfg.db_path.exists() else 0,
            "concepts": conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0],
            "concepts_by_primary_domain": {str(r["domain"]): int(r["cnt"]) for r in dom_rows},
            "aliases": conn.execute("SELECT COUNT(*) FROM concept_aliases").fetchone()[0],
            "explicit_links": conn.execute("SELECT COUNT(*) FROM concept_links WHERE explicit_flag=1 AND active=1").fetchone()[0],
            "auto_co_links": conn.execute("SELECT COUNT(*) FROM concept_links WHERE explicit_flag=0 AND active=1").fetchone()[0],
            "episodes": conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0],
            "active_frames": conn.execute("SELECT COUNT(*) FROM frames WHERE superseded_by IS NULL").fetchone()[0],
            "superseded_frames": conn.execute("SELECT COUNT(*) FROM frames WHERE superseded_by IS NOT NULL").fetchone()[0],
            "open_gaps": len(st.list_open_gaps(limit=50)),
        }
        print(json.dumps(counts, ensure_ascii=False, indent=2))
        return 0
    finally:
        st.close()


def _purge_single_frame_in_tx(cur: sqlite3.Cursor, frame_id: str) -> bool:
    row = cur.execute("SELECT * FROM frames WHERE frame_id = ?", (frame_id,)).fetchone()
    if row is None:
        return False

    int_id = int(row["int_id"])
    ep_id = str(row["episode_id"])
    old_title = str(row["title"])
    nxt = row["superseded_by"]

    cur.execute("UPDATE frames SET superseded_by = ? WHERE superseded_by = ?", (nxt, frame_id))

    cids = sorted({
        str(r["concept_id"])
        for r in cur.execute("SELECT concept_id FROM frame_slots WHERE frame_id = ?", (frame_id,)).fetchall()
    })
    for i in range(len(cids)):
        for j in range(i + 1, len(cids)):
            a, b = cids[i], cids[j]
            cur.execute(
                """
                UPDATE concept_links
                SET co_count = MAX(0, co_count - 1)
                WHERE src_id = ? AND dst_id = ? AND relation = 'co_occurs' AND explicit_flag = 0
                """,
                (a, b),
            )
    cur.execute("DELETE FROM concept_links WHERE explicit_flag = 0 AND co_count <= 0")

    cur.execute("DELETE FROM frames_fts WHERE rowid = ?", (int_id,))
    cur.execute("DELETE FROM short_pins WHERE int_id = ?", (int_id,))
    cur.execute("DELETE FROM frame_slots WHERE frame_id = ?", (frame_id,))
    cur.execute("UPDATE open_gaps SET resolved_by_frame_id = NULL WHERE resolved_by_frame_id = ?", (frame_id,))
    cur.execute("DELETE FROM frames WHERE frame_id = ?", (frame_id,))

    rem_row = cur.execute(
        "SELECT title FROM frames WHERE episode_id = ? ORDER BY (superseded_by IS NULL) DESC, seq_no ASC LIMIT 1",
        (ep_id,),
    ).fetchone()
    if rem_row is None:
        cur.execute("DELETE FROM episodes WHERE episode_id = ?", (ep_id,))
    else:
        ep_row = cur.execute("SELECT title FROM episodes WHERE episode_id = ?", (ep_id,)).fetchone()
        if ep_row and str(ep_row["title"]) == old_title:
            cur.execute("UPDATE episodes SET title = ? WHERE episode_id = ?", (str(rem_row["title"]), ep_id))
    return True


def cmd_purge(cfg: HagukiConfig, target_id: str | None, match_substr: str | None) -> int:
    if not target_id and not match_substr:
        sys.stderr.write("Error: specify --id <frame_id|concept_id> or --match <substring>.\n")
        return 2

    st = HagukiStorage(cfg)
    conn = st._conn
    conn.execute("PRAGMA secure_delete = ON;")
    cur = conn.cursor()
    purged_frames = 0
    purged_concepts = 0
    try:
        cur.execute("BEGIN IMMEDIATE;")
        try:
            if target_id:
                tid = target_id.strip()
                if tid.startswith("cpt_") or cur.execute("SELECT 1 FROM concepts WHERE concept_id=?", (tid,)).fetchone():
                    cur.execute("DELETE FROM concept_aliases WHERE concept_id = ?", (tid,))
                    cur.execute("DELETE FROM concept_links WHERE src_id = ? OR dst_id = ?", (tid, tid))
                    cur.execute("DELETE FROM frame_slots WHERE concept_id = ?", (tid,))
                    cur.execute("DELETE FROM short_pins WHERE pin = ?", (f"cid:{tid}",))
                    for rk in VALID_ROLES:
                        cur.execute("DELETE FROM short_pins WHERE pin = ?", (f"role:{rk}:{tid}",))
                    purged_concepts += cur.execute("DELETE FROM concepts WHERE concept_id = ?", (tid,)).rowcount
                else:
                    if _purge_single_frame_in_tx(cur, tid):
                        purged_frames += 1

            if match_substr:
                kw = f"%{match_substr}%"
                fids = [
                    str(r["frame_id"])
                    for r in cur.execute(
                        "SELECT frame_id FROM frames WHERE content LIKE ? OR title LIKE ?",
                        (kw, kw),
                    ).fetchall()
                ]
                for fid in fids:
                    if _purge_single_frame_in_tx(cur, fid):
                        purged_frames += 1

            cur.execute("INSERT INTO frames_fts(frames_fts) VALUES ('rebuild');")
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise

        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("VACUUM;")
        print(json.dumps({"status": "purged", "purged_frames": purged_frames, "purged_concepts": purged_concepts}))
        return 0
    finally:
        st.close()


def cmd_snapshot(cfg: HagukiConfig, out_path: Path) -> int:
    st = HagukiStorage(cfg)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    dst = sqlite3.connect(str(out_path))
    try:
        st._conn.backup(dst)
        print(json.dumps({"status": "snapshot_created", "output": str(out_path), "bytes": out_path.stat().st_size}))
        return 0
    finally:
        dst.close()
        st.close()


_EXCLUDED_DIST_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "ENV", "build", "dist", ".eggs",
    ".vscode", ".idea", ".claude", ".gemini", ".codex", "haguki-memory",
})
_EXCLUDED_DIST_FILES = frozenset({".DS_Store", "Thumbs.db", ".mcp.json", ".coverage"})
_EXCLUDED_DIST_SUFFIXES = (".sqlite3", "-wal", "-shm", "-journal", ".pyc", ".pyo", ".pyd", ".zip")


def cmd_clean_dist(src_dir: Path, out_zip: Path) -> int:
    out_resolved = out_zip.resolve()
    for junk_dir in list(src_dir.rglob("__pycache__")) + list(src_dir.rglob("*.egg-info")) + [src_dir / "build", src_dir / "dist"]:
        if junk_dir.exists() and ".git" not in junk_dir.relative_to(src_dir).parts:
            shutil.rmtree(junk_dir)
    for pyc_file in list(src_dir.rglob("*.py[cod]")):
        if ".git" not in pyc_file.relative_to(src_dir).parts:
            pyc_file.unlink()
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src_dir.rglob("*")):
            if not p.is_file() or p.resolve() == out_resolved:
                continue
            rel = p.relative_to(src_dir)
            if any(part in _EXCLUDED_DIST_DIRS or part.endswith(".egg-info") for part in rel.parts[:-1]):
                continue
            if p.name in _EXCLUDED_DIST_FILES or p.name.startswith("in_use_") or p.name.endswith(_EXCLUDED_DIST_SUFFIXES):
                continue
            arc = Path("haguki-mcp") / rel
            zf.write(p, arcname=arc.as_posix())
    print(json.dumps({"status": "packaged", "zip": str(out_zip), "bytes": out_zip.stat().st_size}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HAGUKI MCP v1.0.0 Human-Only Admin CLI")
    parser.add_argument("--profile", default=None, help="Target profile ID")
    parser.add_argument("--memory-dir", default=None, help="Memory root folder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("inspect", help="Inspect profile statistics")

    p_purge = sub.add_parser("purge", help="Physically delete frame/concept and vacuum WAL")
    p_purge.add_argument("--id", default=None, help="frame_id or concept_id")
    p_purge.add_argument("--match", default=None, help="Substring match in frame content/title")

    p_snap = sub.add_parser("snapshot", help="Online safe SQLite backup")
    p_snap.add_argument("--out", required=True, help="Destination .sqlite3 backup path")

    p_dist = sub.add_parser("clean-dist", help="Strip bytecode and create distributable zip")
    p_dist.add_argument("--out", required=True, help="Output .zip path")

    args = parser.parse_args(argv)
    if args.cmd == "clean-dist":
        return cmd_clean_dist(Path(__file__).resolve().parent, Path(args.out).resolve())

    try:
        cfg = HagukiConfig.create(profile=args.profile, memory_dir=args.memory_dir)
        if args.cmd == "inspect":
            return cmd_inspect(cfg)
        if args.cmd == "purge":
            return cmd_purge(cfg, args.id, args.match)
        if args.cmd == "snapshot":
            return cmd_snapshot(cfg, Path(args.out).resolve())
    except (ValueError, RuntimeError) as exc:
        sys.stderr.write(f"[HAGUKI Admin Error] {exc}\n")
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
