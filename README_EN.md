# HAGUKI MCP (`v1.0.0`)

[日本語版 README はこちら (README.md)](README.md)

**HAGUKI MCP** is a zero-dependency, per-agent external cognitive memory MCP server for stateless LLMs. Without adding artificial persona or emotion layers, it equips an LLM with a closed cognitive loop:

- **Concept Board (14 LLM-Aligned Domains)**: Canonical concept registry with retrospective alias expansion, homonym separation (`homonym_candidates`), and up to 2 domain tags per concept.
- **Semantic Graph & Co-occurrence Growth**: Explicit relational edges plus bounded 3-tier (`12` Core + `14` Active + `6` Nursery) automatic co-occurrence turnover.
- **Episodic Timeline & Supersede Chains**: Role-indexed frames (`agent`, `patient`, `action`, `where`, `topic`), dual timeline playback (`seq_no` and historical `event_time`), tip-only linear `supersedes_id` corrections, and `user_stated` overwrite protection.
- **FO (`1` Focal + `3` Peripheral) Spotlight & Body-Floor Budgets**: Fixed `0.40` focal gate (`0.12` primed peripheral gate) with strict outer `max_chars` enforcement, JSON-escaped Body-Floor reservation, and binary-search spare-budget refill.
- **Per-Turn Spontaneous Recall Hook & Lossless Cross-Window Sync**: CLI hook (`hooks/haguki_hook.py` / `haguki-hook`) that stays completely silent (`{}`) on unrelated turns, catches natural subject-less follow-ups (`context_followup`), and delivers cursor-paginated `user_stated` cross-window updates (`recent_updates_since_last_turn` + `more_pending_updates`) without dropping items.
- **Open Curiosities (`open_gaps`)**: Tracks up to 32 decaying unanswered questions and surfaces relevant curiosities without false auto-closing on non-answers.

Built purely on the **Python 3.10+ standard library** (requires **SQLite 3.34+** with `FTS5 trigram`).

## 1. Directory Layout (1 Agent = 1 Isolated SQLite DB)

Each AI assistant runs against its own `--profile <lowercase_id>` inside `--memory-dir`:

```text
parent_workspace/
├── haguki-mcp/                 # Code, CLI hook, examples & 21-suite verification gates
│   ├── haguki_server.py        # MCP server (stdio / Streamable HTTP)
│   ├── haguki_admin.py         # Local admin CLI (inspect / purge / snapshot / clean-dist)
│   ├── hooks/haguki_hook.py    # Per-turn spontaneous recall & delta sync CLI hook
│   ├── haguki_core/
│   ├── tests/run_all_gates.py  # 4-stage gated verification runner (21 suites)
│   ├── examples/               # Claude Code / Gemini CLI / Codex CLI sample configs
│   └── SKILL.md                # Agent operational guidelines
└── haguki-memory/              # Isolated per-profile SQLite databases (excluded from Git)
    ├── claude/haguki.sqlite3
    ├── gemini/haguki.sqlite3
    └── codex/haguki.sqlite3
```

## 2. Quick Start & Verification

### Run direct from source (no installation required)
```bash
python3 -B tests/run_all_gates.py
```

Before registering `hooks/haguki_hook.py` in a CLI hook config, test the exact command once in your terminal to confirm it returns `{}` with exit code `0` (on Windows, use `python` or `py -3` if `python3` is not defined):

```powershell
"{}" | python -B "C:\haguki\haguki-mcp\hooks\haguki_hook.py" --profile claude --memory-dir "C:\haguki\haguki-memory"
```

### Optional `pip install` CLI commands
Installing via `pip install .` provides three console scripts without polluting top-level `site-packages` namespaces:
- `haguki-mcp` (MCP server)
- `haguki-hook` (per-turn CLI hook — use `"haguki-hook"` as the hook command when installed via `pip`)
- `haguki-admin` (human admin CLI)

## 3. Client Setup

- **Claude Code (`stdio` + `UserPromptSubmit` hook)**: Register `haguki_server.py` in `~/.claude.json` or `.mcp.json` (`examples/claude_code_mcp.json`), and `hooks/haguki_hook.py` in `~/.claude/settings.json` (`examples/claude_code_settings.json`). Keep `--max-chars` at the default `1200` (`1000+` recommended for full metadata; minimum practical floor `800`).Note: because `stdio` MCP servers and per-turn CLI hooks run as separate OS processes without a shared conversation ID from the host CLI, when a hook-enabled session records a `user_stated` update on an already-seen topic, the next turn confirms its title once so updates from separate hook-less apps (such as Claude Desktop) are guaranteed never to be suppressed.
- **Google Antigravity CLI (`agy`) / Gemini CLI**: Add the `haguki-mcp` block (`--profile gemini`) to `~/.gemini/config/mcp_config.json`, or configure `BeforeAgent` in `~/.gemini/settings.json` (`examples/gemini_cli_settings.json`).
- **OpenAI Codex CLI**: See `examples/codex_config.toml` and `examples/codex_hooks.json`.
- **Claude Desktop**: Add the `haguki-mcp` block to `claude_desktop_config.json` and include `SKILL.md` in project instructions.
- **Streamable HTTP Mode**:
  ```bash
  HAGUKI_AUTH_TOKEN="your-long-random-secret" \
  python3 -B haguki_server.py --profile gemini --memory-dir ../haguki-memory --transport http --host 127.0.0.1 --port 8765
  ```
  Keep HTTP bound to `127.0.0.1` (behind a TLS reverse proxy if accessed remotely). Concurrent multi-process access on the same OS uses SQLite WAL + `busy_timeout = 10000ms` (connection wait `15s`); do not open the same WAL database simultaneously across host Windows and a Linux VM/WSL filesystem mount.

## 4. Provided MCP Tools (8 Single-Responsibility Tools)

| Tool | Purpose |
| :--- | :--- |
| `haguki_attend` | Primary retrieval pulse: `1` Focal (`>= 0.40`) + `3` Peripheral (`>= 0.12` primed / `context_followup`), Body-Floor budget compression, per-window priming, `role_filter` / `domain_filter`, lossless cross-window `user_stated` delta notifications, and `unanswered_question` registration. |
| `haguki_upsert_concept` | Register or update concepts, aliases, and up to 2 of the 14 canonical Board domains. |
| `haguki_merge_concepts` | Atomically merge two synonymous concept IDs across slots, pins, aliases, domains, and graph links. |
| `haguki_link_concepts` | Create, update, deactivate, activate, or delete explicit semantic graph edges (`weight` in `(0, 1]`). |
| `haguki_query_dictionary` | Inspect concept aliases, domains, `homonym_candidates`, and semantic graph neighbors. |
| `haguki_record_episode` | Record episodic frames with roles, historical `event_time`, tip-only `supersedes_id` corrections, and `resolves_gap_id` closure. |
| `haguki_step_timeline` | Step through episodic sequences by `seq_no` or `event_time` (`full_content=true` supported). |
| `haguki_resolve_gap` | Explicitly `resolve` or `dismiss` an open curiosity gap. |

## 5. Local Admin CLI (`haguki_admin.py`)

- Inspect database stats: `python3 -B haguki_admin.py --profile claude --memory-dir ../haguki-memory inspect`
- Physically purge sensitive text (`FTS5` rebuild + WAL truncate + `VACUUM`): `python3 -B haguki_admin.py --profile claude --memory-dir ../haguki-memory purge --id <frame_id>`
- Online safe backup: `python3 -B haguki_admin.py --profile claude --memory-dir ../haguki-memory snapshot --out backup.sqlite3`
- Build clean source archive: `python3 -B haguki_admin.py clean-dist --out HAGUKI_MCP_v1.0.0.zip`

## License

MIT License — Copyright (c) 2026 Toumei Touka (逃迷透過)
