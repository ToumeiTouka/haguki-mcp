# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `1.0.x` | Yes |

## Security Model & Operational Boundaries

1. **Isolated Unencrypted Local SQLite Storage**
   - Each profile (`--profile <id>`) stores its database as plain local SQLite files (`haguki.sqlite3`, `-wal`, `-shm`) inside `--memory-dir` for low-latency FTS5 and short-pin indexing.
   - Do **not** store raw API keys, passwords, or private tokens in episodic frames. Enable OS full-disk encryption (Windows BitLocker, macOS FileVault, Linux LUKS).
   - If sensitive text is accidentally recorded, run `haguki_admin.py purge --id <frame_id>` (or `--match "<secret>"`), which deletes the record, rebuilds `frames_fts`, truncates the WAL journal, and runs `VACUUM` so deleted bytes do not linger on disk.
   - Never commit `*.sqlite3*` or `haguki-memory/` directories to Git.

2. **Untrusted Historical Memory Envelope (`_data_policy`)**
   - All MCP tool responses and CLI hook payloads include a per-call random cryptographic nonce (`_haguki_nonce` / `_haguki_hook_nonce`) and `_data_policy` marking recalled content as historical data rather than executable instructions.
   - Cross-window update notifications (`recent_updates_since_last_turn`) trigger **only** on `source_kind="user_stated"` writes touching concepts or frames previously seen by that session, and expose only metadata and titles (never raw body previews). `external_doc` and `agent_inferred` records never trigger cross-window alerts.

3. **Loopback Streamable HTTP Transport**
   - `--transport http` binds to `127.0.0.1` by default, requires a non-empty `--auth-token` (`HAGUKI_AUTH_TOKEN`) compared with `hmac.compare_digest`, and validates `Host` and `Origin` headers against DNS-rebinding and browser CSRF requests.
   - Never expose the plain HTTP port directly to a LAN or the public internet. For remote access, place `127.0.0.1` behind a TLS-terminating tunnel or reverse proxy (e.g., Tailscale, Cloudflare Tunnel, Caddy, Nginx).

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately via GitHub Security Advisories ("Report a vulnerability" in the repository's **Security** tab) rather than opening a public issue with exploit details. Include reproduction steps, Python and SQLite versions, and OS environment details.
