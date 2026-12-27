"""config.py - 트레이 앱 설정 로드/저장 및 유효성 검증.

설정 위치: ~/Library/Application Support/claude-usage-tray/config.json
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import fileio

MENUBAR_DISPLAY_MODES = ("both", "session", "weekly")
SERVICES = ("claude", "gemini", "codex")
THEMES = ("auto", "light", "dark")

CACHE_CHECK_OPTIONS: tuple[tuple[int, str], ...] = (
    (10, "10초"),
    (20, "20초 (기본)"),
    (30, "30초"),
    (60, "1분"),
)
GEMINI_POLL_OPTIONS: tuple[tuple[int, str], ...] = (
    (120, "2분"),
    (300, "5분 (기본)"),
    (600, "10분"),
    (900, "15분"),
)
CLAUDE_POLL_OPTIONS: tuple[tuple[int, str], ...] = (
    (600, "10분"),
    (900, "15분 (권장·기본)"),
    (1800, "30분"),
    (3600, "1시간"),
)

DEFAULTS = {
    "service": "claude",          # 대표(하위 호환) 서비스: claude | gemini | codex
    "services": ["claude"],       # 메뉴바에 표시할 서비스 목록(고정 순서, 최소 1개)
    "menubar_display": "both",    # macOS 메뉴바 표시 항목: both(5h+주간) | session(5h만) | weekly(주간만)
    "desktop_cache_check": 20,    # 로컬 캐시 파일 확인 주기(초). 파일 읽기만 함, 공짜
    "poll_seconds": 900,          # Claude OAuth 폴백 조회 주기(초)=15분. 최소 600 보장
    "gemini_poll_seconds": 300,   # Gemini(agy CLI) 자동 조회 주기(초)=5분
    "theme": "auto",              # 메뉴바 필 아이콘 색상: auto(시스템 따름) | light | dark
}

# macOS 설정 창에서 관리하는 키의 기본값 (모델·테마는 트레이 메뉴에서 별도 관리하므로 제외)
GUI_DEFAULTS = {
    "menubar_display": DEFAULTS["menubar_display"],
    "desktop_cache_check": DEFAULTS["desktop_cache_check"],
    "gemini_poll_seconds": DEFAULTS["gemini_poll_seconds"],
    "poll_seconds": DEFAULTS["poll_seconds"],
}


def _clamp_int(val, default: int, low: int, high: int) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return default
    return max(low, min(high, int(round(val))))


def normalize_services(raw_services, fallback_service: str = DEFAULTS["service"]) -> list[str]:
    """선택된 서비스 목록을 고정 순서(Claude -> Gemini -> Codex)로 정규화하고 최소 1개를 보장한다."""
    fallback = fallback_service if fallback_service in SERVICES else DEFAULTS["service"]
    if isinstance(raw_services, (list, tuple)):
        picked = [s for s in SERVICES if s in raw_services]
        if picked:
            return picked
    return [fallback]


def normalize(raw: dict | None) -> dict:
    """알 수 없는/타 플랫폼 키는 그대로 보존하면서 주요 설정값을 안전 범위로 정규화한다."""
    cfg = dict(DEFAULTS)
    has_services = isinstance(raw, dict) and "services" in raw
    if isinstance(raw, dict):
        cfg.update(raw)
    if cfg.get("service") not in SERVICES:
        cfg["service"] = DEFAULTS["service"]
    if has_services:
        cfg["services"] = normalize_services(cfg.get("services"), cfg["service"])
        if cfg["service"] not in cfg["services"]:
            cfg["service"] = cfg["services"][0]
    else:
        cfg["services"] = [cfg["service"]]
    if cfg.get("theme") not in THEMES:
        cfg["theme"] = DEFAULTS["theme"]
    if cfg.get("menubar_display") not in MENUBAR_DISPLAY_MODES:
        cfg["menubar_display"] = DEFAULTS["menubar_display"]
    cfg["desktop_cache_check"] = _clamp_int(
        cfg.get("desktop_cache_check"), DEFAULTS["desktop_cache_check"], 5, 3600
    )
    cfg["gemini_poll_seconds"] = _clamp_int(
        cfg.get("gemini_poll_seconds"), DEFAULTS["gemini_poll_seconds"], 60, 7200
    )
    cfg["poll_seconds"] = _clamp_int(
        cfg.get("poll_seconds"), DEFAULTS["poll_seconds"], 600, 14400
    )
    return cfg


def config_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "claude-usage-tray"


def config_path() -> Path:
    return config_dir() / "config.json"


def save(cfg: dict) -> None:
    normalized = normalize(cfg)
    fileio.atomic_write(
        config_path(),
        json.dumps(normalized, indent=2, ensure_ascii=False),
    )


def load() -> dict:
    raw = {}
    try:
        loaded = fileio.read_json_cached(config_path())
        if isinstance(loaded, dict):
            raw = loaded
    except (ValueError, OSError):
        pass
    return normalize(raw)  # normalize 가 새 dict 를 만들므로 캐시된 값은 바뀌지 않는다


def ensure_file() -> Path:
    p = config_path()
    if not p.exists():
        save(dict(DEFAULTS))
    return p
