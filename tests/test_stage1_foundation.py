#!/usr/bin/env python3
"""Gate 1 Verification Suite: Stage 1 Foundation, Alias Expansion, Role Binding, Supersede Chains & Transport Security."""

from __future__ import annotations

import itertools
import json
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
MCP_ROOT = Path(__file__).resolve().parent.parent
if str(MCP_ROOT) not in sys.path:
    sys.path.insert(0, str(MCP_ROOT))

from haguki_core.config import HagukiConfig
from haguki_core.engine import HagukiEngine
from haguki_core.mcp_protocol import McpDispatcher, create_http_server
from haguki_core.tokenizer import find_safe_aliases_in_text


def g1_01_profile_and_input_guards() -> dict:
    with tempfile.TemporaryDirectory(prefix="hgk_g1_01_") as tmp:
        for bad_prof in (None, "", "Claude", "CON", "nul", "aux.txt", "../evil", "a/b"):
            failed = False
            try:
                HagukiConfig.create(profile=bad_prof, memory_dir=tmp, stage=1)
            except ValueError:
                failed = True
            assert failed, f"Should reject bad profile {bad_prof}"

        cfg_a = HagukiConfig.create(profile="claude", memory_dir=tmp, stage=1)
        eng_a = HagukiEngine(cfg_a)
        disp = McpDispatcher(eng_a)

        r_bad_arg, _ = disp.handle_payload({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "haguki_attend", "arguments": {"focus": "板", "caller_agent": "user"}},
        })
        assert r_bad_arg["result"]["isError"] is True

        r_bad_bool, _ = disp.handle_payload({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "haguki_query_dictionary", "arguments": {"concept": "板", "include_inactive": "false"}},
        })
        assert r_bad_bool["result"]["isError"] is True

        r_no_cpt, _ = disp.handle_payload({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "haguki_record_episode", "arguments": {"content": "素材指定なしの記録"}},
        })
        assert r_no_cpt["result"]["isError"] is True

        rec_u = eng_a.record_episode(
            content="配信は毎週土曜21時に固定する",
            concepts=["配信開始時刻"],
            source_kind="user_stated",
        )
        blocked_overwrite = False
        try:
            eng_a.record_episode(
                content="たぶん日曜かもしれない",
                concepts=["配信開始時刻"],
                source_kind="agent_inferred",
                supersedes_id=rec_u["frame_id"],
            )
        except PermissionError:
            blocked_overwrite = True
        assert blocked_overwrite
        eng_a.close()
    return {"passed": True}


def g1_02_1char_kanji_and_query_alias_expansion() -> dict:
    paraphrase_items = [
        ("配信は毎週土曜の21時に始める", "ライブのスタートは週末の夜九時", "weekly stream starts Saturday 9 pm", "配信", ["ライブ", "stream", "土曜", "週末", "Saturday"]),
        ("カメラの露光感度はISO400から800にする", "撮影センサーの明るさ設定は標準より高め", "camera exposure sensitivity is set between ISO 400 and 800", "露光感度", ["撮影センサーの明るさ設定", "exposure sensitivity", "ISO400"]),
        ("記憶フォルダはコードの隣に置く", "覚えた物の保管場所はプログラムと同じ階層の別ディレクトリ", "the memory directory sits next to the code folder", "記憶フォルダ", ["覚えた物の保管場所", "memory directory"]),
        ("一時キャッシュはディスクに残さずメモリ上で展開する", "中間ファイルは保存しないでRAMの中で処理する方式", "temporary cache is not stored on disk; it runs in memory", "一時キャッシュ方針", ["中間ファイルは保存しない", "temporary cache is not stored"]),
        ("通知機能の実装は最後に回す", "アラートを送る仕組みは一番あとで作る", "alert notification will be implemented last", "通知機能", ["アラートを送る仕組み", "alert notification"]),
        ("自動更新は軽量版クライアントには入れない", "バックグラウンド同期の機能は簡易ツール側に載せない", "background auto-update is not added to the lightweight client", "自動更新", ["バックグラウンド同期", "background auto-update"]),
        ("プレビュー画面は1秒に20枚で動かす", "画面プレビューの更新は毎秒二十フレーム、つまり20fps", "the preview view runs at 20 frames per second", "プレビュー更新", ["毎秒二十フレーム", "20fps", "20 frames per second"]),
        ("プロジェクト名はHarbor Lightに決めた", "開発チームの名前はハーバーライトで確定", "the project name is Harbor Light", "Harbor Light", ["ハーバーライト"]),
        ("Pythonのバージョンは3.12.8を使う", "実行環境のパイソンは3.12.8で固定", "Python runtime version 3.12.8 is used", "Python版数", ["パイソン", "Python runtime"]),
        ("死角になる非表示領域は作らない", "隠れて見えない領域は画面レイアウトに設けない", "the screen layout has no hidden region", "非表示領域", ["隠れて見えない領域", "hidden region"]),
        ("切断したら10秒後に自動で再接続する", "通信が切れたあとのリトライ待ちは既定で十秒", "automatic reconnect after 10 seconds", "再接続", ["リトライ待ち", "automatic reconnect"]),
        ("テキスト欄は隠して操作はショートカットで行う", "文字入力フォームは無しでキー操作に統一する", "no text box; control uses keyboard shortcuts", "テキスト欄非表示", ["文字入力フォームは無し", "no text box", "keyboard shortcuts"]),
        ("検証用サブサーバーの名前はオリオン", "二台目の検証機はオリオンと呼ぶ", "the secondary test server is named Orion", "オリオン", ["Orion", "二台目の検証機"]),
        ("描画処理には内蔵GPUを割り当てる", "プレビューのレンダリングには省電力側の映像チップを使う", "the integrated graphics chip is dedicated to preview rendering", "内蔵GPU", ["省電力側の映像チップ", "integrated graphics chip"]),
        ("外部公開はせず社内リポジトリで管理する", "一般配布はしないで内部サーバーに保管する", "no external release; keep it in the internal repository", "リポジトリ方針", ["一般配布はしない", "no external release", "internal repository"]),
        ("強制終了の緊急ボタンは画面に置かない", "誤操作防止のため即時停止スイッチは外す", "no emergency force-quit switch on the toolbar", "緊急ボタン", ["即時停止スイッチ", "emergency force-quit switch"]),
        ("ミキサーの調整スライダーは10系統にする", "音量フェーダーの本数はマスターを足して十", "the audio mixer has 10 fader channels", "調整スライダー", ["音量フェーダーの本数はマスターを足して十", "10 fader channels"]),
        ("録音入力は48kHzでサンプリングする", "音声収録の標本化周波数は四万八千ヘルツ", "audio capture uses 48 kHz sampling", "48kHz", ["四万八千ヘルツ", "48 kHz"]),
        ("監視画面のタイムラインは60秒表示にする", "メトリクス確認UIの時間幅は一分ぶん", "the monitoring timeline spans 60 seconds", "タイムライン", ["メトリクス確認UIの時間幅", "monitoring timeline"]),
        ("ヒント表示は極力出さない設計にする", "チュートリアルのポップアップはなるべく控える", "tutorial hints are shown as rarely as possible", "ヒント方針", ["チュートリアルのポップアップ", "tutorial hints"]),
    ]

    with tempfile.TemporaryDirectory(prefix="hgk_g1_02_") as tmp:
        eng = HagukiEngine(HagukiConfig.create(profile="gemini", memory_dir=tmp, stage=1))

        single_chars = [
            ("板", "板は分野別の素材認識パネルとして働く"),
            ("門", "通過の門は0.40に固定する"),
            ("軸", "軸は座標変換の基準線として固定する"),
            ("器", "記憶の器は用途ごとに分ける"),
            ("声", "声の録音レベルを入力メーターで確認する"),
            ("θ", "しきい値 θ をプライミングでは動かさない"),
        ]
        sc_ids = {}
        for ch, sent in single_chars:
            r = eng.record_episode(content=sent, concepts=[ch])
            sc_ids[ch] = r["frame_id"]

        for i in range(120):
            eng.record_episode(content=f"埋め草の作業記録 {i}: 部品 P{i:04d} の検品完了", concepts=[f"部品P{i:04d}"])

        for ch, expected_fid in sc_ids.items():
            att = eng.attend(focus=ch)
            assert att["data"]["focal"] is not None, f"Failed to retrieve 1-char '{ch}'!"
            assert att["data"]["focal"]["frame_id"] == expected_fid, f"Wrong top-1 for '{ch}'"

        amap = eng.storage.load_alias_map()
        assert len(find_safe_aliases_in_text("教室の黒板と店の看板を拭く", amap)) == 0

        saved_ids = []
        for orig_text, _para, _eng_q, cname, _als in paraphrase_items:
            r = eng.record_episode(content=orig_text, concepts=[cname])
            saved_ids.append(r["frame_id"])

        for _orig, _para, _eng_q, cname, als in paraphrase_items:
            eng.upsert_concept(canonical_name=cname, aliases=als, domain="conceptual")

        jp_hits = 0
        en_hits = 0
        for idx, (_orig, para_q, eng_q, _cname, _als) in enumerate(paraphrase_items):
            r_jp = eng.attend(focus=para_q, update_priming=False)
            if r_jp["data"]["focal"] and r_jp["data"]["focal"]["frame_id"] == saved_ids[idx]:
                jp_hits += 1
            r_en = eng.attend(focus=eng_q, update_priming=False)
            if r_en["data"]["focal"] and r_en["data"]["focal"]["frame_id"] == saved_ids[idx]:
                en_hits += 1

        eng.close()

    assert jp_hits == 20, f"Paraphrase recall via retrospective aliases under 0.40 gate: {jp_hits}/20"
    assert en_hits == 20, f"English recall via retrospective aliases under 0.40 gate: {en_hits}/20"
    return {"passed": True, "1char_kanji": "6/6", "paraphrase_recall": f"{jp_hits}/20", "english_recall": f"{en_hits}/20"}


def g1_03_merge_concepts_and_dictionary_deactivate() -> dict:
    with tempfile.TemporaryDirectory(prefix="hgk_g1_03_") as tmp:
        eng = HagukiEngine(HagukiConfig.create(profile="claude", memory_dir=tmp, stage=1))
        f1 = eng.record_episode(content="サクラが設計図を承認した", roles={"agent": "サクラ", "action": "承認"})
        eng.upsert_concept(canonical_name="さくら", domain="entity")
        eng.link_concepts(src_concept="サクラ", dst_concept="HAGUKI", relation="designs", weight=0.9)

        m_res = eng.merge_concepts(keep_concept="さくら", merge_concept="サクラ")
        assert m_res["status"] == "merged"

        att = eng.attend(focus="設計図 承認", role_filter={"agent": "さくら"})
        assert att["data"]["focal"]["frame_id"] == f1["frame_id"]

        eng.link_concepts(src_concept="配信", dst_concept="土曜21時", relation="開始時刻", action="upsert")
        eng.link_concepts(src_concept="配信", dst_concept="土曜21時", relation="開始時刻", action="deactivate")
        eng.link_concepts(src_concept="配信", dst_concept="日曜20時", relation="開始時刻", action="upsert")
        d2 = eng.query_dictionary(concept_ref="配信")
        active_dsts = [e["dst_name"] for e in d2["edges"]]
        assert "日曜20時" in active_dsts and "土曜21時" not in active_dsts
        eng.close()
    return {"passed": True}


def g1_04_role_binding_timeline_and_25hop_inplace_supersede() -> dict:
    names = ["あおい", "かえで", "さくら", "つばめ", "ひなた", "みなと"]
    verbs = [("に本を渡した", "から本を渡された", "渡す"), ("を呼んだ", "に呼ばれた", "呼ぶ")]
    pairs = list(itertools.combinations(names, 2))[:10]

    with tempfile.TemporaryDirectory(prefix="hgk_g1_04_") as tmp:
        eng = HagukiEngine(HagukiConfig.create(profile="claude", memory_dir=tmp, stage=1))

        cases = []
        for idx, (x, y) in enumerate(pairs):
            act, pas, v_canon = verbs[idx % len(verbs)]
            for a, b in ((x, y), (y, x)):
                r = eng.record_episode(
                    content=f"{a}が{b}{act}",
                    roles={"agent": a, "patient": b, "action": v_canon},
                )
                cases.append((a, b, pas, v_canon, r["frame_id"]))

        role_hits = 0
        for a, b, pas, v_canon, expected_fid in cases:
            att = eng.attend(
                focus=f"{b}は{a}{pas}",
                role_filter={"agent": a, "patient": b},
                update_priming=False,
            )
            if att["data"]["focal"] and att["data"]["focal"]["frame_id"] == expected_fid:
                role_hits += 1
        assert role_hits == 20

        epis = {
            "ep_tamago": ["卵を三つ割る", "砂糖と出汁を入れる", "箸でよく混ぜる", "四角い鍋を温める", "油を薄くひく", "卵液を三分の一流す", "奥から手前へ巻く", "残りを二回に分けて流す", "形を整えて火を止める", "まな板に移して切る"],
            "ep_stream": [f"配信準備手順{i}" for i in range(1, 11)],
        }
        step5_fid = ""
        for step in range(10):
            for ep_id, steps in epis.items():
                r = eng.record_episode(
                    content=steps[step],
                    episode_id=ep_id,
                    concepts=[ep_id],
                    event_time=1_700_000_000 + step * 60,
                )
                if ep_id == "ep_tamago" and step == 4:
                    step5_fid = r["frame_id"]

        first_v1_id = step5_fid
        latest_id = step5_fid
        for ver in range(2, 27):
            sr = eng.record_episode(
                content=f"オリーブオイルを薄くひく（改訂第{ver}版）",
                concepts=["ep_tamago"],
                supersedes_id=latest_id,
                supersede_reason=f"rev {ver}",
            )
            latest_id = sr["frame_id"]

        branch_blocked = False
        try:
            eng.record_episode(
                content="古い版からの枝分かれ試行",
                concepts=["ep_tamago"],
                supersedes_id=first_v1_id,
            )
        except ValueError as exc:
            branch_blocked = latest_id in str(exc)
        assert branch_blocked, "Failed to block branching supersede on historical frame!"

        tl = eng.step_timeline(episode_id="ep_tamago", direction="head", limit=15)
        seqs = [f["seq_no"] for f in tl["frames"]]
        assert seqs == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        assert tl["frames"][4]["frame_id"] == latest_id
        assert "改訂第26版" in tl["frames"][4]["title"]

        att_old = eng.attend(focus="油を薄くひく", update_priming=False)
        assert att_old["data"]["focal"]["frame_id"] == latest_id
        assert len(att_old["data"]["focal"]["forwarded_from"]) == 25

        r_day1 = eng.record_episode(content="定例テストを実施した", episode_id="ep_day1", concepts=["定例"])
        r_day2 = eng.record_episode(content="定例テストを実施した", episode_id="ep_day2", concepts=["定例"])
        assert r_day1["frame_id"] != r_day2["frame_id"] and r_day2["status"] == "recorded"

        eng.close()
    return {"passed": True, "role_reversal_accuracy": "20/20", "timeline_order": "10/10_exact", "supersede_hops": 25}


def g1_05_two_process_sync_purge_stdio_cp932_and_http_origin() -> dict:
    server_py = MCP_ROOT / "haguki_server.py"
    admin_py = MCP_ROOT / "haguki_admin.py"

    with tempfile.TemporaryDirectory(prefix="hgk_g1_05_") as tmp:
        cfg = HagukiConfig.create(profile="claude", memory_dir=tmp, stage=1)
        eng1 = HagukiEngine(cfg)
        eng2 = HagukiEngine(cfg)

        r1 = eng1.record_episode(content="秘密トークン SECRET_XYZ_9999 を含む仮メモ", concepts=["秘密テスト"])
        assert eng2.attend(focus="SECRET_XYZ_9999")["data"]["focal"]["frame_id"] == r1["frame_id"]

        r2 = eng1.record_episode(
            content="安全な公開仕様メモに差し替え済み",
            concepts=["秘密テスト"],
            supersedes_id=r1["frame_id"],
        )
        assert eng2.attend(focus="安全 公開仕様メモ")["data"]["focal"]["frame_id"] == r2["frame_id"]

        p_res = subprocess.run(
            [sys.executable, str(admin_py), "--profile", "claude", "--memory-dir", tmp, "purge", "--id", r1["frame_id"]],
            capture_output=True, text=True, check=True,
        )
        assert json.loads(p_res.stdout)["purged_frames"] == 1
        assert eng2.attend(focus="SECRET_XYZ_9999")["data"]["focal"] is None
        eng1.close()
        eng2.close()

        raw_db_bytes = cfg.db_path.read_bytes()
        wal_path = cfg.db_path.with_name(cfg.db_path.name + "-wal")
        raw_wal_bytes = wal_path.read_bytes() if wal_path.exists() else b""
        assert b"SECRET_XYZ_9999" not in raw_db_bytes, "Purged secret lingered in SQLite main file!"
        assert b"SECRET_XYZ_9999" not in raw_wal_bytes, "Purged secret lingered in SQLite WAL file!"

        proc = subprocess.Popen(
            [sys.executable, str(server_py), "--profile", "claude", "--memory-dir", tmp],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert proc.stdin and proc.stdout

        proc.stdin.write("日本語テスト".encode("cp932") + b"\n")
        proc.stdin.flush()
        err_cp932 = json.loads(proc.stdout.readline().decode("utf-8"))
        assert err_cp932["error"]["code"] == -32700

        for bad_rpc in (
            {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": ["bad"]},
            {"jsonrpc": "2.0", "id": 11, "method": "initialize", "params": {"clientInfo": "not_a_dict"}},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": "not_a_dict"},
        ):
            proc.stdin.write(json.dumps(bad_rpc).encode("utf-8") + b"\n")
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode("utf-8"))
            assert "result" in resp or "error" in resp

        proc.stdin.close()
        proc.wait(timeout=5)
        assert proc.returncode == 0
        assert len(list(MCP_ROOT.rglob("*.pyc"))) == 0, ".pyc bytecode leaked!"

        eng_h = HagukiEngine(cfg)
        disp_h = McpDispatcher(eng_h)
        refused_no_tok = False
        try:
            create_http_server(disp_h, host="127.0.0.1", port=0, auth_token="   ")
        except ValueError:
            refused_no_tok = True
        assert refused_no_tok

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        tok_ascii = "haguki_strong_token_2026"
        httpd = create_http_server(disp_h, host="127.0.0.1", port=port, auth_token=tok_ascii)
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        url = f"http://127.0.0.1:{port}/mcp"
        try:
            req_evil = urllib.request.Request(
                url,
                data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                headers={
                    "Content-Type": "application/json",
                    "Origin": "https://evil.example",
                    "Authorization": f"bearer {tok_ascii}",
                },
                method="POST",
            )
            try:
                urllib.request.urlopen(req_evil, timeout=3)
                raise AssertionError("Evil Origin was not blocked!")
            except urllib.error.HTTPError as e:
                assert e.code == 403

            req_ok = urllib.request.Request(
                url,
                data=b'{"jsonrpc":"2.0","id":2,"method":"ping"}',
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"bearer {tok_ascii}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=3) as resp:
                assert resp.status == 200

            with socket.create_connection(("127.0.0.1", port), timeout=3) as raw_sock:
                body = b'{"jsonrpc":"2.0","id":3,"method":"ping"}'
                raw_http = (
                    f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                    f"Authorization: bearer 日本語トークン\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("utf-8") + body
                raw_sock.sendall(raw_http)
                reply = raw_sock.recv(4096).decode("utf-8", errors="replace")
                assert "403" in reply.splitlines()[0]
        finally:
            httpd.shutdown()
            httpd.server_close()
            eng_h.close()

    return {"passed": True, "physical_secret_erased": True, "http_origin_and_lowercase_bearer": True}


def run_gate1() -> None:
    tests = [
        ("G1_01_Profile_And_Input_Guards", g1_01_profile_and_input_guards),
        ("G1_02_1Char_Kanji_And_Alias_Expansion", g1_02_1char_kanji_and_query_alias_expansion),
        ("G1_03_Merge_Concepts_And_Dict_Edit", g1_03_merge_concepts_and_dictionary_deactivate),
        ("G1_04_Roles_Timeline_And_25Hop_Supersede", g1_04_role_binding_timeline_and_25hop_inplace_supersede),
        ("G1_05_MultiProc_Purge_Stdio_HTTP_Sec", g1_05_two_process_sync_purge_stdio_cp932_and_http_origin),
    ]
    for name, fn in tests:
        res = fn()
        print(f"[GATE-1 PASS] {name}: {json.dumps(res, ensure_ascii=False)}")


if __name__ == "__main__":
    run_gate1()
