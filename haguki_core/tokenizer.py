"""Deterministic EN/JP Content-Word & Short-Pin Tokenizer + Safe Query Alias Expansion.

Capabilities:
- Extracts 1-character Kanji (`板`, `門`, `器`, `軸`, `声`, including `々`), 1-character uppercase
  Latin & Greek symbols (`W`, `E`, `θ`, `π`), and compound identifiers (`θ_recall`, `v1.0`, `D-252`).
- Strips conversational Japanese question/chatter suffixes (such as "の件、覚えてる？", "の話をしたい",
  "が気になるんだけど", "、あれどうなった", "の話"), grammatical particles, and post-Kanji okurigana
  verb inflections (`見[えない]`, `与[えない]`, `作[らない]`) while preserving standalone Hiragana
  proper nouns (`さくら`, `つばめ`).
- Query-time alias expansion matches aliases of length >= 2 sitting on safe character-class boundaries,
  masking matched alias spans and length-normalizing sub-word bigrams.
"""

from __future__ import annotations

import re
import sys
import unicodedata

sys.dont_write_bytecode = True

_IDENT_RE = re.compile(r"[A-Za-z0-9\u0370-\u03ff\u0391-\u03c9_][A-Za-z0-9\u0370-\u03ff\u0391-\u03c9_\-\.\/]{1,63}")
_SINGLE_SYM_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z\u0370-\u03ff\u0391-\u03c9])(?![A-Za-z0-9_])")
_KANJI_RUN_RE = re.compile(r"[\u4e00-\u9fff々]+")
_KATAKANA_RUN_RE = re.compile(r"[\u30a0-\u30ffー]{2,}")
_SINGLE_KATAKANA_RE = re.compile(r"(?<![\u30a0-\u30ffー])[\u30a0-\u30ff](?![\u30a0-\u30ffー])")
# Standalone Hiragana runs NOT immediately following a Kanji stem (excludes okurigana like 見[えない], 作[らない])
_STANDALONE_HIRA_RE = re.compile(r"(?<![\u4e00-\u9fff々])[\u3040-\u309f]{3,}")

_CHATTER_TAIL_RE = re.compile(
    r"(?:"
    r"の件(?:は|って|だけど)?[、,\s]*(?:覚えて(?:い)?る(?:かな|か|の)?|どうなった|どうだった|教えて|何だっけ|なんだっけ)?"
    r"|の話を(?:したい(?:んだけど|んだ|な)?|聞かせて|教えて)"
    r"|の話(?:って(?:何だっけ|なんだっけ|どうなった|どう動く)?|は|だけど)?"
    r"|(?:が|は|って)?気になる(?:んだけど|んだよね|んだが|な|ね)?"
    r"|[、,\s]+あれ(?:って)?(?:どうなった|何だっけ|なんだっけ|どうだったっけ)"
    r"|(?:って|とは|について|に関して)?(?:どうなって(?:い)?たっけ|どうだったっけ|どうなってますか|どう動く(?:\?|？|の|か)?"
    r"|どうなった|なんだっけ|何だっけ|なに|教えて(?:ください)?|思い出して|知りたい|覚えて(?:い)?る|だっけ|かしら"
    r"|ですか|ますか|でしょうか|んだけど|んだっけ|かな|よね|ね)"
    r")[\s\?？!！。、]*$"
)

_HIRA_GRAMMAR_STOP = frozenset({
    "そして", "しかし", "ただし", "または", "および", "について", "に関して", "として",
    "による", "により", "において", "に対して", "にとって", "からには", "けれども",
    "ところで", "ちなみに", "たとえば", "つまり", "なおさら", "なぜなら", "どうして",
    "どうやって", "どのよう", "どれくらい", "いくつ", "いつごろ", "どこから", "だれが",
    "ました", "ません", "でした", "でしょう", "ください", "いたします", "おります",
    "ている", "ていた", "ておく", "てある", "てくる", "ていく", "てみる", "てしまう",
    "られる", "させる", "なければ", "なかった", "ではない", "じゃない", "だった",
    "なって", "たっけ", "だっけ", "かしら", "けれど", "ながら", "ばかり", "くらい",
    "ぐらい", "そのまま", "それぞれ", "いろいろ", "さまざま", "たくさん", "ほとんど",
    "あの子", "二人目", "なるべく", "あげない", "ないで", "らない", "えない", "しない",
    "だけど", "けれど", "んだけど", "んだっけ", "覚えてる", "おぼえてる",
})

_EN_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "can", "will", "into",
    "about", "than", "then", "them", "they", "their", "what", "when", "where",
    "which", "who", "whom", "how", "why", "all", "any", "both", "each", "more",
    "most", "other", "some", "such", "only", "own", "same", "too", "very", "just",
    "is", "in", "on", "at", "to", "of", "by", "as", "or", "an", "be", "it", "do",
    "does", "did", "doing", "been", "being", "would", "could", "should", "shall",
    "might", "must", "may", "there", "here",
})


def normalize_alias_key(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).strip().lower()


def _char_class(ch: str) -> str:
    if not ch:
        return "none"
    cp = ord(ch)
    if 0x4E00 <= cp <= 0x9FFF or ch == "々":
        return "kanji"
    if 0x30A0 <= cp <= 0x30FF or ch == "ー":
        return "kata"
    if 0x3040 <= cp <= 0x309F:
        return "hira"
    if ch.isalnum() or ch == "_":
        return "alnum"
    return "other"


def match_and_mask_safe_aliases(
    text: str,
    alias_map: dict[str, list[str]],
) -> tuple[set[str], str]:
    """Longest-first >=2-char boundary-safe alias scan returning `(matched_cids, residual_text)`."""
    if not text or not alias_map:
        return set(), text or ""

    norm = unicodedata.normalize("NFKC", text)
    low = norm.lower()
    n = len(low)
    occupied = [False] * n
    matched_cids: set[str] = set()
    spans: list[tuple[int, int]] = []

    sorted_aliases = sorted(
        ((al, cids) for al, cids in alias_map.items() if len(al) >= 2 and len(al) <= n),
        key=lambda x: len(x[0]),
        reverse=True,
    )

    for alias_norm, cids in sorted_aliases:
        m = len(alias_norm)
        first_cls = _char_class(alias_norm[0])
        last_cls = _char_class(alias_norm[-1])
        start = 0
        while True:
            idx = low.find(alias_norm, start)
            if idx == -1:
                break
            if any(occupied[idx : idx + m]):
                start = idx + 1
                continue

            prev_cls = _char_class(low[idx - 1]) if idx > 0 else "none"
            next_cls = _char_class(low[idx + m]) if (idx + m) < n else "none"

            ok_left = True
            ok_right = True
            if first_cls in ("alnum", "kata", "hira") and prev_cls == first_cls:
                ok_left = False
            if last_cls in ("alnum", "kata") and next_cls == last_cls:
                ok_right = False
            if first_cls == "kanji" and prev_cls == "kanji" and last_cls == "kanji" and next_cls == "kanji":
                ok_left = False

            if ok_left and ok_right:
                matched_cids.update(cids)
                for k in range(idx, idx + m):
                    occupied[k] = True
                spans.append((idx, idx + m))
                start = idx + m
            else:
                start = idx + 1

    if not spans:
        return matched_cids, norm

    chars = list(norm)
    for s, e in spans:
        for k in range(s, e):
            chars[k] = " "
    return matched_cids, "".join(chars)


def find_safe_aliases_in_text(text: str, alias_map: dict[str, list[str]]) -> set[str]:
    cids, _ = match_and_mask_safe_aliases(text, alias_map)
    return cids


def extract_index_tokens(text: str, *, is_query: bool = False) -> tuple[dict[str, float], list[str]]:
    """Extract length-normalized `(short_pins_dict, fts_phrases_list)` without Hiragana chatter/okurigana noise."""
    if not text:
        return {}, []

    raw = unicodedata.normalize("NFKC", text).strip()
    if is_query:
        for _ in range(2):
            stripped = _CHATTER_TAIL_RE.sub("", raw).strip(" 、,。・\t\n")
            if stripped and stripped != raw:
                raw = stripped
            else:
                break

    weights: dict[str, float] = {}
    fts_set: set[str] = set()

    def _add(pin: str, delta: float) -> None:
        prev = weights.get(pin, 0.0)
        weights[pin] = prev + delta / (1.0 + 0.5 * prev)

    # 1. Single uppercase / Greek symbols (`W`, `E`, `θ`, `π`)
    for m in _SINGLE_SYM_RE.finditer(raw):
        sym = m.group(1).lower()
        _add(f"id:{sym}", 2.0)

    norm = raw.lower()

    # 2. Compound identifiers & ASCII words
    for m in _IDENT_RE.finditer(norm):
        tok = m.group(0).strip("._-/")
        if not tok or tok in _EN_STOPWORDS:
            continue
        _add(f"id:{tok}", 2.0)
        if len(tok) >= 3:
            fts_set.add(tok)
        if any(sep in tok for sep in ("_", "-", "/", ".")):
            subs = [s for s in re.split(r"[_\-\/\.]+", tok) if s and s not in _EN_STOPWORDS]
            if subs:
                sub_w = 0.60 / len(subs)
                for sub in subs:
                    _add(f"id:{sub}", sub_w)
                    if len(sub) >= 3:
                        fts_set.add(sub)

    # 3. Kanji runs (1-char standalone `板・門・器・軸・声` AND length-normalized compounds)
    for m in _KANJI_RUN_RE.finditer(norm):
        run = m.group(0)
        L = len(run)
        if L == 1:
            _add(f"kj1:{run}", 2.0)
        else:
            if L <= 10:
                _add(f"kj:{run}", 2.0)
            if L >= 3:
                fts_set.add(run)
            c1_w = 0.30 / L
            for ch in run:
                if ch != "々":
                    _add(f"kj1:{ch}", c1_w)
            c2_w = 0.55 / (L - 1)
            for i in range(L - 1):
                _add(f"kj2:{run[i:i+2]}", c2_w)

    # 4. Katakana runs
    for m in _KATAKANA_RUN_RE.finditer(norm):
        run = m.group(0)
        L = len(run)
        _add(f"kk:{run}", 2.0)
        if L >= 3:
            fts_set.add(run)
            k2_w = 0.35 / (L - 1)
            for i in range(L - 1):
                _add(f"kk2:{run[i:i+2]}", k2_w)

    for m in _SINGLE_KATAKANA_RE.finditer(norm):
        _add(f"kk1:{m.group(0)}", 1.2)

    # 5. Standalone Hiragana nouns/names (`さくら`, `つばめ`) — excludes post-Kanji okurigana (`見[えない]`)
    has_strong_content = bool(weights)
    for m in _STANDALONE_HIRA_RE.finditer(norm):
        hrun = m.group(0)
        cleaned = re.sub(r"(?:からは|までは|には|では|とは|への|から|まで|より|って|は|が|を|に|へ|と|で|の|も)$", "", hrun)
        if len(cleaned) < 2 or cleaned in _HIRA_GRAMMAR_STOP or _CHATTER_TAIL_RE.search(cleaned):
            continue
        if not is_query or not has_strong_content:
            _add(f"hr:{cleaned}", 1.5)
            if len(cleaned) >= 3:
                fts_set.add(cleaned)
        elif len(cleaned) in (3, 4) and cleaned not in _HIRA_GRAMMAR_STOP:
            _add(f"hr:{cleaned}", 0.45)
            fts_set.add(cleaned)

    if not weights:
        for hr2 in re.findall(r"[\u3040-\u309f]{2}", norm):
            _add(f"hr:{hr2}", 1.2)

    return weights, sorted(fts_set)
