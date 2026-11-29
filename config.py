"""config.py - 트레이 앱 설정 로드/저장.

설정 위치: Windows %APPDATA%/claude-usage-tray/config.json
         macOS   ~/Library/Application Support/claude-usage-tray/config.json
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DEFAULTS = {
    "service": "claude",        # 사용 서비스/모델: claude | gemini | codex
    # --- 데이터 소스 (taskbar.py) ---
    # 1순위: Claude 데스크톱 앱의 로컬 usage 캐시(API 호출 0회).
    # 실행 중에도 캐시 갱신이 멈출 수 있으므로 10분 뒤 /usage 조회로 폴백.
    "desktop_cache_check": 20,  # 데스크톱 캐시 파일 확인 주기(초). 파일 읽기만 함, 공짜
    "poll_seconds": 900,        # 폴백(엔드포인트) 조회 주기(초)=15분. 최소 600 권장
    "gemini_poll_seconds": 300, # Gemini(agy CLI) 자동 조회 주기(초)=5분
    "primary": "session",     # (트레이용) 아이콘에 표시할 값: session | weekly | max
    "crit_pct": 95,           # 이 % 이상이면 severity 무관 빨강
    "theme": "auto",          # 메뉴바 필 아이콘 색상: auto(시스템 따름) | light | dark
    # 위젯(widget.py) 전용
    "widget_x": 80,           # 위젯 창 위치 x
    "widget_y": 80,           # 위젯 창 위치 y
    "always_on_top": True,    # 항상 위
    "opacity": 0.92,          # 창 불투명도 0~1
    # 작업표시줄(taskbar.py) 전용
    "monitor": "all",         # 표시할 작업표시줄: all(모든 모니터) | primary | secondary
    "taskbar_x_offset": 0,    # +면 오른쪽, -면 왼쪽으로 이동
    "taskbar_y_offset": 0,    # +면 아래, -면 위로 이동
}


def save(cfg: dict) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def config_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "claude-usage-tray"
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "claude-usage-tray"


def config_path() -> Path:
    return config_dir() / "config.json"


def load() -> dict:
    p = config_path()
    cfg = dict(DEFAULTS)
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return cfg


def ensure_file() -> Path:
    p = config_path()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(DEFAULTS, indent=2, ensure_ascii=False),
                     encoding="utf-8")
    return p


def cache_path() -> Path:
    return config_dir() / "last_usage.json"


def save_cache(data: dict) -> None:
    try:
        p = cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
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
