# Changelog

All notable changes to **HAGUKI MCP** will be documented in this file.

## [1.0.0] - 2026-12-11

### Added
- **Closed-Loop Cognitive Memory Engine (`haguki_core`)**: Pure Python 3.10+ standard-library implementation backed by per-profile SQLite WAL (`SQLite 3.34+`), `FTS5 trigram`, and a compact `WITHOUT ROWID` short-pin inverted index (`0` external runtime dependencies).
- **14 LLM-Aligned Concept Board Domains**: Supports up to 2 domain tags per concept (`entity`, `artifact`, `temporal`, `normative`, `quantitative`, `structural`, `procedural`, `lexical`, `code`, `conceptual`, `visual`, `auditory`, `spatial`, `embodied`, plus `unclassified` and `other:<name>`), homonym disambiguation (`homonym_candidates`), and strict `domain_filter` validation.
- **Semantic Graph & Co-occurrence Growth**: Explicit typed links (`haguki_link_concepts`, `haguki_merge_concepts`, `haguki_query_dictionary`) combined with 3-tier (`12` Core + `14` Active + `6` Nursery) automatic co-occurrence turnover so long-horizon partner shifts never freeze out new recurring associations.
- **Episodic Timeline & In-Place Supersede Chains**: Role-bound episodic frames (`agent`, `patient`, `action`, `where`, `topic`), dual ordering (`seq_no` and historical `event_time`), linear tip-only `supersedes_id` correction chains with automatic active-frame forwarding, and `user_stated` overwrite protection against `agent_inferred` edits.
- **FO (`1` Focal + `3` Peripheral) Spotlight & Body-Floor Budget Enforcement**: Fixed `0.40` focal gate and `0.12` primed peripheral gate, strict outer `max_chars` enforcement with JSON-escaped Body-Floor reservation, and binary-search spare-budget refill across focal body and open curiosity questions.
- **Per-Turn Spontaneous Recall CLI Hook (`hooks/haguki_hook.py` / `haguki-hook`)**: Silent `{}` output on unrelated turns and small talk, linguistic subject-less follow-up recall (`context_followup`), and lossless cursor-paginated cross-window `user_stated` update invalidation (`recent_updates_since_last_turn` + `more_pending_updates`).
- **Open Curiosities (`open_gaps`) & Admin CLI (`haguki_admin.py` / `haguki-admin`)**: Bounded (`<= 32`) decaying open question tracking with explicit `haguki_resolve_gap` closure, plus `inspect`, physical secret erasure (`purge` with FTS5 rebuild + WAL truncate + `VACUUM`), online `snapshot`, and `clean-dist` packaging.
- **Hardened Transports & 21-Suite Gated Verification**: Binary-safe UTF-8 `stdio` transport and token-authenticated loopback Streamable HTTP transport (`Origin` / `Host` / constant-time Bearer checks), verified across 21 gated test suites including a 3,000-turn turnover simulation.
