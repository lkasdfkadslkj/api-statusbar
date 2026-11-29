"""config.py - 트레이 앱 설정 로드/저장 및 유효성 검증.

설정 위치: Windows %APPDATA%/claude-usage-tray/config.json
         macOS   ~/Library/Application Support/claude-usage-tray/config.json
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
from pathlib import Path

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
    "service": "claude",          # 사용 서비스/모델: claude | gemini | codex
    "menubar_display": "both",    # macOS 메뉴바 표시 항목: both(5h+주간) | session(5h만) | weekly(주간만)
    "desktop_cache_check": 20,    # 로컬 캐시 파일 확인 주기(초). 파일 읽기만 함, 공짜
    "poll_seconds": 900,          # Claude OAuth 폴백 조회 주기(초)=15분. 최소 600 보장
    "gemini_poll_seconds": 300,   # Gemini(agy CLI) 자동 조회 주기(초)=5분
    "primary": "session",         # (Windows 트레이 호환용) session | weekly | max
    "crit_pct": 95,               # (Windows 호환용) 위험 임계 퍼센트
    "theme": "auto",              # 메뉴바 필 아이콘 색상: auto(시스템 따름) | light | dark
    # 위젯(widget.py) 전용
    "widget_x": 80,
    "widget_y": 80,
    "always_on_top": True,
    "opacity": 0.92,
    # 작업표시줄(taskbar.py) 전용
    "monitor": "all",
    "taskbar_x_offset": 0,
    "taskbar_y_offset": 0,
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


def normalize(raw: dict | None) -> dict:
    """알 수 없는/타 플랫폼 키는 그대로 보존하면서 주요 설정값을 안전 범위로 정규화한다."""
    cfg = dict(DEFAULTS)
    if isinstance(raw, dict):
        cfg.update(raw)
    if cfg.get("service") not in SERVICES:
        cfg["service"] = DEFAULTS["service"]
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
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "claude-usage-tray"
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "claude-usage-tray"


def config_path() -> Path:
    return config_dir() / "config.json"


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cfg-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save(cfg: dict) -> None:
    normalized = normalize(cfg)
    _atomic_write_text(
        config_path(),
        json.dumps(normalized, indent=2, ensure_ascii=False),
    )


def load() -> dict:
    p = config_path()
    raw = {}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (json.JSONDecodeError, OSError):
            pass
    return normalize(raw)


def ensure_file() -> Path:
    p = config_path()
    if not p.exists():
        save(dict(DEFAULTS))
    return p


def cache_path() -> Path:
    return config_dir() / "last_usage.json"


def save_cache(data: dict) -> None:
    try:
        _atomic_write_text(cache_path(), json.dumps(data, ensure_ascii=False))
    except OSError:
        pass


def load_cache() -> dict | None:
    p = cache_path()
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
