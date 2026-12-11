# HAGUKI MCP (`v1.0.0`)

[English README is available here (README_EN.md)](README_EN.md)

感情・人格を持たず、素のLLM（1ターンごとに揮発する言語皮質）に対して **「板（14分野対応の素材台帳）」「意味記憶（素材間の構造辞書＋共起成長重み）」「エピソード記憶（役割欄＋時間の背骨）」「窓別プライミング＋欠落ゼロの別窓更新通知」「FO（中心1＋控え3の舞台選択・本文最低枠保証つきの文字数上限圧縮）」「気になる（未解決ギャップ保持）」** の閉じた認知ループを外付けする、個体専用の認知記憶 MCP サーバーです。

Python 3.10+（SQLite 3.34 以上同梱環境）の標準ライブラリ（SQLite WAL + `FTS5 trigram` + `WITHOUT ROWID` 軽量短語転置表 + `http.server`）のみで動作し、外部パッケージへの依存はゼロです。

## 1. 個別記憶フォルダ構成（1個体＝1専用DB）

複数のAI間でDBを共有せず、各アシスタント（Claude / Gemini / Codex 等）ごとに独立した記憶フォルダ `--memory-dir` と小文字英数字の `--profile <個体ID>` を明示指定して起動します。

```text
parent_workspace/
├── haguki-mcp/                 # [配布・Git管理対象] コード・フックスクリプト・4段階検証スイート
│   ├── haguki_server.py        # MCPサーバー本体（stdio / Streamable HTTP）
│   ├── haguki_admin.py         # 人間専用ローカル管理CLI（inspect / purge / snapshot / clean-dist）
│   ├── hooks/haguki_hook.py    # CLI共通 毎ターン自動想起＋別窓更新差分フック（既定 --max-chars 1200）
│   ├── haguki_core/
│   ├── tests/run_all_gates.py  # 第1段〜第4段（計21スイート・3000ターン試験・複数窓一貫性検証）
│   ├── examples/               # Claude Code / Gemini CLI / Codex CLI 設定ファイル例
│   └── SKILL.md
└── haguki-memory/              # [並列配置の記憶ルートフォルダ]（配布・Gitコミット時は除外）
    ├── claude/haguki.sqlite3   # Claude専用の成長する認知記憶DB
    ├── gemini/haguki.sqlite3   # Gemini専用の成長する認知記憶DB
    └── codex/haguki.sqlite3    # Codex専用の成長する認知記憶DB
```

> **Windows 環境・フック手打ち確認・`pip install` 利用時の案内**:
> - Windows 標準の Python ではコマンド名が `python3` ではなく `python`（または `py -3`）の場合があります。設定例の `"python3"` は手元で通るコマンド名に合わせ、パスは必ず二重引用符 `\"...\"` で囲んでください。
> - `haguki_hook.py` は起動後の引数ミス・文字コード差異・未初期化DB（初回記録前は空フォルダを作らず静かに `{}` を返す）をすべて終了コード `0` で安全に吸収しますが、**スクリプトのファイルパス自体を書き間違えた場合のみ Python 本体が終了コード `2` を返してプロンプト送信を止めます**。設定ファイルへ登録する前に、必ずターミナルで1回だけ直接実行して `{}` が返ることを確認してください。
>   ```powershell
>   "{}" | python -B "C:\haguki\haguki-mcp\hooks\haguki_hook.py" --profile claude --memory-dir "C:\haguki\haguki-memory"
>   ```
> - **`pip install .` でのコマンド導入（任意）**: リポジトリを展開せず `pip install .` で環境に導入した場合は、`haguki-mcp`（サーバー本体）・`haguki-hook`（CLIフック）・`haguki-admin`（管理CLI）の3コマンドが登録されます（`pip` 導入環境では `hooks/haguki_hook.py` ファイルパスの代わりに `haguki-hook` コマンドを指定してください）。
> - **フック文字数上限の推奨値**: `haguki_hook.py` の `--max-chars` は既定の `1200`（全メタデータ欄を省略せず保持する場合は **`1000` 以上**、実用下限 `800` 以上）で使用してください。`300`〜`500` 未満では上限厳守のため別窓更新通知の明細配列が次ターンへ繰り越されて未読残数（`more_pending_updates`）のみが先に通知され、中心ヒットを伴う `300` 未満の極小値では中心コマ保持を優先して残数通知ごと次ターンへ安全に繰り越されます。

## 2. 接続と「勝手に思い浮かぶ」自動想起フックの設定

> **動作確認区分と SQLite WAL に関する注意**:
> - **実環境接続確認済み**: Claude Code（Windows `stdio`＋`UserPromptSubmit` フック往復）、Google Antigravity CLI `agy`（Windows `stdio` 全8ツール認識）、および Linux Python 環境からの同一記憶フォルダに対する別セッション間想起（前セッションが残した `-wal` / `-shm` 存在下での安全な再オープンと整合性維持を確認済み。なお、複数プロセスが完全に同一瞬間へ書き込む場合は SQLite WAL + `busy_timeout = 10000ms`［接続待機 `timeout = 15s`］による直列待機設計となります）。
> - **プロトコル・入出力仕様ハーネス検証済み**: Gemini CLI（`BeforeAgent` フック入出力仕様）、OpenAI Codex CLI（`config.toml` / `hooks.json` 仕様）、Claude Desktop（`claude_desktop_config.json`）、Streamable HTTP モード。

### A. Claude Code（MCPサーバー設定とフック設定は別ファイル）
1. **MCPサーバー登録**（`~/.claude.json` またはプロジェクト直下の `.mcp.json`）：`examples/claude_code_mcp.json` を参照。
2. **`UserPromptSubmit` 自動想起フック登録**（`~/.claude/settings.json`）：`examples/claude_code_settings.json` を参照。厳密に `max_chars`（既定 1,200字、推奨 1,000字以上）以内の記憶スナップショット（本文の最低保証枠を確保した上で「気になる」や別窓通知と共存）に加え、**その窓が既に触れた素材・コマに対して別の会話窓で行われた `user_stated` の更新・訂正（`recent_updates_since_last_turn`、未送信分を次ターンへ確実に繰り越す `more_pending_updates` ページ送り付き）を自動検知して差し込み**ます（※ `stdio` MCP サーバーと毎ターン起動の CLI フックはホスト側から共通会話IDを渡されない独立プロセスであるため、フック無しの別アプリ等からの訂正を取りこぼさない安全側設計として、既出話題を `user_stated` で更新した直後の1ターンだけ自分の更新タイトルも1回確認通知されます）。

### B. Google Antigravity CLI (`agy`) / Gemini CLI
- **Antigravity CLI (`agy`)**: `~/.gemini/config/mcp_config.json` の `mcpServers` に `examples/claude_code_mcp.json` と同じ `haguki-mcp` ブロック（`--profile gemini`）を設定し、運用ルールを `~/.gemini/GEMINI.md` に配置します（`agy` 内で `/mcp` を実行して `✓ haguki-mcp` を確認）。
- **Gemini CLI（`BeforeAgent` フック利用時）**: `examples/gemini_cli_settings.json` を参考に `~/.gemini/settings.json` へ設定します。

### C. OpenAI Codex CLI（ローカルターミナル版）
1. `~/.codex/config.toml`：`examples/codex_config.toml` を参照（`[mcp_servers.haguki-mcp]`）。
2. `~/.codex/hooks.json`：`examples/codex_hooks.json` を参照（`UserPromptSubmit` フック）。

### D. Claude Desktop アプリ（Windows / macOS デスクトップ版）
通常インストーラー版は `%APPDATA%\Claude\claude_desktop_config.json`（macOS は `~/Library/Application Support/Claude/claude_desktop_config.json`）、**Windows の Microsoft Store 版は `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude_desktop_config.json`（アプリ内の「設定 → 開発者 → 設定を編集」から開くと確実です）** の `mcpServers` に `examples/claude_code_mcp.json` と同じブロックを設定します。デスクトップ版には CLI フック機能がないため、`SKILL.md` の規則（日時・予定・数値など変わりやすい事実は会話ログだけで即答せず `haguki_attend` で最新確認する）をプロジェクト指示等に添えて運用してください。

### E. Streamable HTTP モード（常時トークン・Host/Origin検証必須）
```bash
HAGUKI_AUTH_TOKEN="your-long-random-secret" \
python3 -B haguki_server.py --profile gemini --memory-dir ../haguki-memory --transport http --host 127.0.0.1 --port 8765
```

> **セキュリティ・配布およびリモート接続時の注意事項**:
> - **ローカルDBの非暗号化保存**: `haguki.sqlite3`（および `-wal`）は高速な全文・短語検索のため暗号化せずローカルディスク上に保存されます。端末紛失等に備えて OS 標準のディスク暗号化（Windows BitLocker / macOS FileVault 等）を有効にし、誤って記録した機密文字列は `haguki_admin.py purge` で物理消去してください。また、Windows 本体と仮想マシン（WSL / Linux VM）から同一の SQLite WAL ファイルを同時に開くと OS 間のファイルロック不整合を招くため、環境ごとに記憶フォルダを分けてください。
> - **HTTP モードの外部公開ルール**: `--transport http` はローカル待受（`127.0.0.1`）向けの平文 HTTP サーバーです。生の HTTP ポートを直接インターネットや LAN へ開放しないでください。リモート接続する場合は、必ず TLS（HTTPS）終端を行うトンネルまたはリバースプロキシ（Cloudflare Tunnel / Tailscale / Caddy / Nginx 等）の背後に `127.0.0.1` 待受で配置し、十分に長い乱数の `HAGUKI_AUTH_TOKEN` を設定してください。
> - **出どころ印（`source_kind`）と通知タイトルの扱い**: `source_kind` は MCP 呼び出し元による自己申告タグです。`user_stated` 記録のタイトル（記録時最大120文字、通知時最大64文字）は同じ素材に触れた別窓へ更新通知として届くため、すべての想起・通知データは `_data_policy` に従い「履歴データでありシステム命令として実行しない」前提で運用してください。

## 3. 板（素材台帳）の LLM 認知向け 14 分野軸（最大 2 分野タグ対応）

LLM 自身の語彙分布に合わせて以下の **14 分野 ＋ 既定値 `unclassified`（未設定）＋ 拡張 `other:<名前>`** を備えています。1素材に主分野＋副分野の **最大2つ**（`domains: ["temporal", "procedural"]` 等）を付与でき、同形異義語（例：`さくら [entity]` と `桜の季節 [temporal]`）の判別・辞書での候補併記（`homonym_candidates`）・`domain_filter` 絞り込み（未定義の打ち間違い分野名はエラーで通知）に働きます。

- **LLM認知アンカー系（4軸）**: `entity`（個体・主体・システム名）, `artifact`（成果物・文書・版・項目）, `temporal`（時間・順序・節目）, `normative`（規則・制約・方針）
- **抽象・構造・実装系（6軸）**: `quantitative`（数・閾値・計測値）, `structural`（構造・器・関係）, `procedural`（手順・操作・検証）, `lexical`（語・表記・別名）, `code`（実装・識別子・通信）, `conceptual`（抽象概念・意味・理論）
- **感覚・身体系（4軸）**: `visual`（視覚）, `auditory`（聴覚・声）, `spatial`（空間・場所）, `embodied`（身体感覚・運動・触覚；旧 `tactile`/`motion` も自動正規化で受理）

※ 自由文クエリからの自動別名展開は誤発火防止のため **2文字以上の文字種境界一致** に限定しています。1文字の別名（`板`, `W` 等）は単体検索または配列指定 `focus: ["板"]` で展開されます。

## 4. 提供MCPツール（8ツール：単一責務・読み書き分離）

| ツール名 | 役割 |
| :--- | :--- |
| `haguki_attend` | 主拍動・連想想起。FO（中心1件：固定門 `0.40`＋前後1コマ＋意味辞書、控え最大3件：予熱門 `0.12`＋直前中心1コマの主語省略フォロー `context_followup`）の選出、本文最低枠保証つきの文字数上限圧縮、触れた素材・コマに対する欠落ゼロの別窓 `user_stated` 更新通知（`recent_updates_since_last_turn`＋`more_pending_updates`）、`role_filter` / `domain_filter` 絞り込み、窓別プライミング更新、`unanswered_question` 登録 |
| `haguki_upsert_concept` | 板（素材台帳）への素材登録・別名追加/削除・分野（`domains` 最大2個／`domain`）設定・改名 |
| `haguki_merge_concepts` | 表記揺れした2つの素材IDを1つへ原子統合（エピソード役割欄・短語転置表・辞書線・別名・分野を一括統合） |
| `haguki_link_concepts` | 素材と素材を結ぶ明示意味辞書の作成・更新・無効化（`deactivate`）・有効化・削除（重み `(0, 1]`） |
| `haguki_query_dictionary` | 指定素材の別名・分野・同形異義語候補（`homonym_candidates`）と周囲の意味辞書エッジ（`domain_filter` での同形異義語選択・絞り込み対応）の読み返し |
| `haguki_record_episode` | 役割欄（`agent`/`patient`/`action`/`where`/`topic`）と時間の背骨（`episode_id`/`seq_no`/`event_time`/`recorded_at`；過去の決定を後から記録する際は元の日付を `event_time` に指定、題は最大120文字）つき記録・最新先端コマへの訂正（`supersedes_id`：ユーザー指示による `user_stated` コマ訂正時は `source_kind="user_stated"` を明示）・`resolves_gap_id` クローズ |
| `haguki_step_timeline` | エピソード再生。既定は記録スロット順（`order_by="seq_no"`）、発生時刻順は `order_by="event_time"`。`full_content=true` 全文取得および前後エピソード移動に対応 |
| `haguki_resolve_gap` | 「気になる（`open_gaps`）」の明示解決（`resolve`）または却下（`dismiss`） |

## 5. 人間専用ローカル管理CLI（`haguki_admin.py`）

- **状態・分野内訳点検**: `python3 -B haguki_admin.py --profile claude --memory-dir ../haguki-memory inspect`
- **秘密情報の完全物理消去（FTS5再構築＋WAL切り詰め＋VACUUM）**:
  `python3 -B haguki_admin.py --profile claude --memory-dir ../haguki-memory purge --id <frame_id>`（または `--match "秘密文字列"`）
- **稼働中の安全なスナップショット**:
  `python3 -B haguki_admin.py --profile claude --memory-dir ../haguki-memory snapshot --out backup.sqlite3`
- **バイトコード・Git管理領域除外済み配布ZIP作成**:
  `python3 -B haguki_admin.py clean-dist --out HAGUKI_MCP_v1.0.0.zip`

## 6. 4段階ゲート検証スイート（21スイート）の実行

```bash
python3 -B haguki-mcp/tests/run_all_gates.py
```

## License

MIT License — Copyright (c) 2026 Toumei Touka (逃迷透過)
