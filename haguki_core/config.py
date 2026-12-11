"""Configuration, 14-Axis Domain Taxonomy & Strict Profile/Directory Validation for HAGUKI MCP v1.0.0."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.dont_write_bytecode = True

_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,31}$")
_WIN_RESERVED = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

# 14 canonical LLM-perspective Concept Board domains (+ default 'unclassified' & custom 'other:<tag>')
CANONICAL_BOARD_DOMAINS: tuple[str, ...] = (
    "entity",        # 個体・主体・システム名 (アリス, Claude, HAGUKI, Windows)
    "artifact",      # 成果物・文書・版・項目 (設計書, README, v1.0.0, 仕様票)
    "temporal",      # 時間・順序・節目 (前回, セッション, ターン, 土曜21時)
    "normative",     # 決まり・制約・方針 (規則, 既定, 判断, 禁止事項)
    "quantitative",  # 数・量・閾値・計測値 (一致度, 上限, ms, 定数)
    "structural",    # 構造・器・関係 (台帳, 辞書, コマ, 境界, 共起)
    "procedural",    # 手順・操作・検証 (検索, 記録, 訂正, 実験, 起動)
    "lexical",       # 語・表記・別名 (文字, 別名, 日本語)
    "code",          # 実装・識別子・通信 (MCP, CLI, フック, SQLite, py)
    "conceptual",    # 抽象概念・意味・理論 (記憶, 意味, 根拠, 仮説)
    "visual",        # 視覚・色・形
    "auditory",      # 聴覚・声・音
    "spatial",       # 空間・場所・配置
    "embodied",      # 身体感覚・運動・触覚 (tactile / motion を統合)
)
RECOMMENDED_BOARD_DOMAINS = CANONICAL_BOARD_DOMAINS
DEFAULT_BOARD_DOMAIN = "unclassified"
LEGACY_DOMAIN_ALIASES = {
    "tactile": "embodied",
    "motion": "embodied",
}
_CUSTOM_DOMAIN_RE = re.compile(r"^(?:other:)?[a-z0-9_\-\u3040-\u30ff\u4e00-\u9fff]{1,32}$")
_EXPLICIT_OTHER_RE = re.compile(r"^other:[a-z0-9_\-\u3040-\u30ff\u4e00-\u9fff]{1,32}$")


def normalize_single_domain(raw_dom: str) -> str:
    if not isinstance(raw_dom, str):
        raise TypeError("domain must be a string")
    clean = raw_dom.strip().lower()
    if not clean or clean == DEFAULT_BOARD_DOMAIN:
        return DEFAULT_BOARD_DOMAIN
    if clean in LEGACY_DOMAIN_ALIASES:
        return LEGACY_DOMAIN_ALIASES[clean]
    if clean in CANONICAL_BOARD_DOMAINS:
        return clean
    if len(clean) > 38 or not _CUSTOM_DOMAIN_RE.match(clean):
        raise ValueError(
            f"Invalid domain '{raw_dom[:40]}': use one of {CANONICAL_BOARD_DOMAINS}, "
            f"'{DEFAULT_BOARD_DOMAIN}', or a short custom tag 'other:<name>' (<= 32 chars, no spaces)."
        )
    return clean if clean.startswith("other:") else f"other:{clean}"


def normalize_filter_domain(raw_dom: str) -> str:
    if not isinstance(raw_dom, str):
        raise TypeError("domain_filter must be a string or list of strings")
    clean = raw_dom.strip().lower()
    if not clean:
        raise ValueError("domain_filter must not be empty")
    if clean == DEFAULT_BOARD_DOMAIN:
        return DEFAULT_BOARD_DOMAIN
    if clean in LEGACY_DOMAIN_ALIASES:
        return LEGACY_DOMAIN_ALIASES[clean]
    if clean in CANONICAL_BOARD_DOMAINS:
        return clean
    if _EXPLICIT_OTHER_RE.match(clean):
        return clean
    raise ValueError(
        f"Unknown domain_filter '{raw_dom[:40]}': specify one of {CANONICAL_BOARD_DOMAINS}, "
        f"'{DEFAULT_BOARD_DOMAIN}', or explicitly prefix custom domains with 'other:<name>'."
    )


def normalize_domain_list(
    domain: str | None = None,
    domains: list[str] | None = None,
) -> list[str]:
    out: list[str] = []
    if domains is not None:
        if not isinstance(domains, list) or not all(isinstance(x, str) for x in domains):
            raise TypeError("domains must be a list of 1 to 2 domain strings")
        if len(domains) > 2:
            raise ValueError("A concept may carry at most 2 domains (1 primary + 1 secondary)")
        for d in domains:
            nd = normalize_single_domain(d)
            if nd not in out:
                out.append(nd)
    if domain is not None:
        nd = normalize_single_domain(domain)
        if nd not in out:
            out.insert(0, nd)
            out = out[:2]
    if len(out) > 1 and DEFAULT_BOARD_DOMAIN in out:
        out = [d for d in out if d != DEFAULT_BOARD_DOMAIN]
    return out if out else [DEFAULT_BOARD_DOMAIN]


def validate_profile_id(raw_profile: str | None) -> str:
    if not raw_profile or not str(raw_profile).strip():
        raise ValueError(
            "Missing profile ID: specify --profile <name> (or HAGUKI_PROFILE), e.g. 'claude', 'gemini', 'codex'."
        )
    s = str(raw_profile).strip()
    if s != s.lower():
        raise ValueError(
            f"Invalid profile ID '{raw_profile}': must use lowercase ASCII letters/digits/_/- only."
        )
    if s in _WIN_RESERVED or s.split(".", 1)[0] in _WIN_RESERVED:
        raise ValueError(f"Profile ID '{raw_profile}' is a reserved Windows device name.")
    if not _PROFILE_RE.match(s):
        raise ValueError(
            f"Invalid profile ID '{raw_profile}': must match ^[a-z0-9][a-z0-9_-]{{0,31}}$ (ASCII lowercase/digits/_/-)."
        )
    return s


def resolve_memory_root(explicit_dir: str | Path | None) -> Path:
    candidate = explicit_dir if explicit_dir is not None else os.environ.get("HAGUKI_MEMORY_DIR", "").strip()
    if not candidate or not str(candidate).strip():
        raise ValueError(
            "Missing memory directory: specify --memory-dir <path> (or HAGUKI_MEMORY_DIR), "
            "recommended as the sibling '../haguki-memory' folder next to 'haguki-mcp'."
        )
    return Path(candidate).expanduser().resolve()


@dataclass(frozen=True)
class HagukiConfig:
    """Immutable runtime parameters for HAGUKI MCP v1.0.0."""

    profile_id: str
    memory_root: Path
    stage: int = 3
    db_filename: str = "haguki.sqlite3"

    # Fixed Focal Gate & Primed Peripheral Gate
    theta_focal: float = 0.40        # Primary match gate for FO center spotlight
    theta_peripheral: float = 0.12   # Lowered gate allowed ONLY into FO peripheral when primed
    prime_gate_min: float = 0.30     # Minimum priming or curiosity pressure to unlock peripheral gate
    bm25_k0: float = 0.35            # Term saturation constant
    bm25_b: float = 0.30             # Document length normalization
    alpha_prime_tie: float = 0.04    # Non-negative priming tie-break weight
    alpha_ret_tie: float = 0.01      # Non-negative retention tie-break weight

    # FO Spotlight & Output Caps
    fo_peripheral_max: int = 3          # Center 1 + Peripheral 3
    fo_dict_edges_max: int = 8          # Max concept dictionary edges expanded on FO center
    default_mcp_max_chars: int = 4000   # Default MCP response character budget
    default_hook_max_chars: int = 1200  # Default CLI hook context budget (recommended >= 800)
    min_max_chars: int = 200            # Minimum valid positive max_chars
    hard_max_chars: int = 16000         # Hard response ceiling
    max_frame_title_chars: int = 120    # Max frame/episode title length on record
    max_frame_content_bytes: int = 65536   # Max 64 KB UTF-8 per frame content
    max_rpc_payload_bytes: int = 524288    # Max 512 KB JSON-RPC payload

    # Per-Window Priming & Continuous Door Effect
    c1_capacity: int = 12            # 1st-tier active concept cache cap per window
    c2_capacity: int = 24            # 2nd-tier associative concept cache cap per window
    gamma_c1: float = 0.82           # Per-turn 1st-tier cache decay
    gamma_c2: float = 0.65           # Per-turn 2nd-tier cache decay
    door_floor: float = 0.25         # Residual retention floor on sharp topic shift
    max_priming_sessions: int = 32   # LRU cap on saved window priming rows

    # 3-Tier Co-occurrence Consolidation (12 + 14 + 6 = 32 slots)
    eta_co_weight: float = 0.12      # On-read weight curve w(c) = 1 - (1 - eta)^c
    co_established_slots: int = 12   # Protected top all-time co_count links per concept
    co_growing_slots: int = 14       # Protected recurring (co_count >= 2) recent links
    co_probation_slots: int = 6      # Protected newest co_count == 1 trial links

    # Bounded Stability & Open Curiosities
    stability_init: float = 1.0
    stability_max: float = 30.0
    eta_stability: float = 0.15
    tau_base_days: float = 14.0
    gap_init_pressure: float = 0.60
    gap_decay_tau_days: float = 30.0
    open_gaps_max: int = 32
    repeated_miss_threshold: int = 3

    @property
    def profile_dir(self) -> Path:
        return self.memory_root / self.profile_id

    @property
    def db_path(self) -> Path:
        return self.profile_dir / self.db_filename

    @classmethod
    def create(
        cls,
        profile: str | None = None,
        memory_dir: str | Path | None = None,
        stage: int = 3,
    ) -> "HagukiConfig":
        prof = validate_profile_id(profile if profile is not None else os.environ.get("HAGUKI_PROFILE"))
        root = resolve_memory_root(memory_dir)
        st = max(1, min(3, int(stage)))
        return cls(profile_id=prof, memory_root=root, stage=st)
