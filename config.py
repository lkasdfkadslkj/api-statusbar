"""config.py - Windows 작업표시줄 앱 설정 로드/저장 및 유효성 검증.

설정 위치: %APPDATA%\\claude-usage-tray\\config.json
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import fileio

SERVICES = ("claude", "gemini", "codex")
THEMES = ("auto", "light", "dark")
DISPLAY_MODES = ("both", "session", "weekly")
BAR_STYLES = ("bar", "compact")
MONITORS = ("all", "primary", "secondary")

CACHE_CHECK_OPTIONS: tuple[tuple[int, str], ...] = (
    (10, "10초"),
    (20, "20초 (기본)"),
    (30, "30초"),
    (60, "1분"),
)
GEMINI_POLL_OPTIONS: tuple[tuple[int, str], ...] = (
    (60, "1분"),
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
    "service": "claude",            # 대표 서비스 (하위 호환): claude | gemini | codex
    "services": ["claude"],         # 동시 표시 서비스 목록 (고정 순서, 최소 1개)
    "display_mode": "both",         # 표시 항목: both(5h+주간) | session(5h만) | weekly(주간만)
    "bar_style": "bar",             # 위젯 스타일: bar(로고+막대+%) | compact(로고+%)
    "theme": "auto",                # 테마: auto(Windows 시스템 따름) | light | dark
    "monitor": "all",               # 작업표시줄 대상: all | primary | secondary
    "taskbar_x_offset": 0,          # 가로 미세 오프셋 (-4000 ~ +4000)
    "taskbar_y_offset": 0,          # 세로 미세 오프셋 (-4000 ~ +4000)
    "crit_pct": 95,                 # 위험(빨강) 임계 퍼센트 (50 ~ 100)
    "desktop_cache_check": 20,      # 로컬 캐시 확인 주기(초) (5 ~ 3600)
    "gemini_poll_seconds": 300,     # Gemini 자동 조회 주기(초) (60 ~ 7200)
    "poll_seconds": 900,            # Claude API 폴백 주기(초) (600 ~ 14400)
}

GUI_DEFAULTS = {
    "display_mode": DEFAULTS["display_mode"],
    "bar_style": DEFAULTS["bar_style"],
    "monitor": DEFAULTS["monitor"],
    "taskbar_x_offset": DEFAULTS["taskbar_x_offset"],
    "taskbar_y_offset": DEFAULTS["taskbar_y_offset"],
    "crit_pct": DEFAULTS["crit_pct"],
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
    has_display_mode = isinstance(raw, dict) and "display_mode" in raw
    if isinstance(raw, dict):
        cfg.update(raw)
        if not has_display_mode and "menubar_display" in raw:
            cfg["display_mode"] = raw.get("menubar_display")

    if cfg.get("service") not in SERVICES:
        cfg["service"] = DEFAULTS["service"]
    if has_services:
        cfg["services"] = normalize_services(cfg.get("services"), cfg["service"])
        if cfg["service"] not in cfg["services"]:
            cfg["service"] = cfg["services"][0]
    else:
        cfg["services"] = [cfg["service"]]

    if cfg.get("display_mode") not in DISPLAY_MODES:
        cfg["display_mode"] = DEFAULTS["display_mode"]
    if cfg.get("bar_style") not in BAR_STYLES:
        cfg["bar_style"] = DEFAULTS["bar_style"]
    if cfg.get("theme") not in THEMES:
        cfg["theme"] = DEFAULTS["theme"]
    if cfg.get("monitor") not in MONITORS:
        cfg["monitor"] = DEFAULTS["monitor"]

    cfg["taskbar_x_offset"] = _clamp_int(
        cfg.get("taskbar_x_offset"), DEFAULTS["taskbar_x_offset"], -4000, 4000
    )
    cfg["taskbar_y_offset"] = _clamp_int(
        cfg.get("taskbar_y_offset"), DEFAULTS["taskbar_y_offset"], -4000, 4000
    )
    cfg["crit_pct"] = _clamp_int(
        cfg.get("crit_pct"), DEFAULTS["crit_pct"], 50, 100
    )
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
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "claude-usage-tray"


def config_path() -> Path:
    return config_dir() / "config.json"


_last_good_cfg: tuple[str, dict] | None = None


def save(cfg: dict) -> None:
    global _last_good_cfg
    normalized = normalize(cfg)
    p = config_path()
    fileio.atomic_write(
        p,
        json.dumps(normalized, indent=2, ensure_ascii=False),
    )
    _last_good_cfg = (str(p), dict(normalized))


def load() -> dict:
    global _last_good_cfg
    p = config_path()
    try:
        loaded = fileio.read_json_cached(p)
        if isinstance(loaded, dict):
            normalized = normalize(loaded)
            _last_good_cfg = (str(p), dict(normalized))
            return normalized
    except FileNotFoundError:
        pass
    except (ValueError, OSError):
        # 일시적 잠금·편집 중 손상 시 기본값으로 초기화해 다음 저장 때 설정을 덮어쓰지 않도록
        # 같은 경로의 마지막 정상 설정을 유지한다.
        if _last_good_cfg is not None and _last_good_cfg[0] == str(p):
            return dict(_last_good_cfg[1])
    return normalize({})


def ensure_file() -> Path:
    p = config_path()
    if not p.exists():
        save(dict(DEFAULTS))
    return p


def cache_path() -> Path:
    return config_dir() / "last_usage.json"


def save_cache(data: dict) -> None:
    try:
        fileio.atomic_write(cache_path(), json.dumps(data, ensure_ascii=False))
    except OSError:
        pass


def load_cache() -> dict | None:
    p = cache_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError):
        return None
