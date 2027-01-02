"""win_theme.py - Windows 시스템/작업표시줄 라이트·다크 테마 감지 및 컬러 팔레트.

레지스트리 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize 의
SystemUsesLightTheme 값을 읽어 2초 TTL로 캐싱한다.
"""
from __future__ import annotations

import sys
import time
from typing import Any

_PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
_CACHE_TTL = 2.0
_cached_theme: str = "dark"
_cached_at: float = 0.0

PALETTES: dict[str, dict[str, Any]] = {
    "dark": {
        # Pillow RGBA (작업표시줄 투명 오버레이)
        "fg": (243, 244, 247, 255),
        "muted": (156, 163, 175, 255),
        "pill_bg": (255, 255, 255, 14),
        "pill_border": (255, 255, 255, 24),
        "track": (255, 255, 255, 58),
        "green": (75, 195, 112, 255),
        "orange": (240, 165, 50, 255),
        "red": (235, 82, 82, 255),
        # Tkinter Hex (플라이아웃 팝업 / 툴팁 / 설정 창)
        "ui_bg": "#202124",
        "ui_card": "#2b2d31",
        "ui_card_hover": "#35383e",
        "ui_border": "#3c3f46",
        "ui_fg": "#f1f3f5",
        "ui_muted": "#a3a8b3",
        "ui_accent": "#4f8cff",
        "ui_accent_fg": "#ffffff",
        "ui_danger": "#eb5252",
        "ui_input_bg": "#1a1b1e",
        "ui_seg_bg": "#24262a",
        "ui_seg_active": "#3a3f4b",
    },
    "light": {
        # Pillow RGBA (작업표시줄 투명 오버레이)
        "fg": (24, 26, 30, 255),
        "muted": (102, 108, 120, 255),
        "pill_bg": (0, 0, 0, 11),
        "pill_border": (0, 0, 0, 20),
        "track": (0, 0, 0, 42),
        "green": (34, 152, 74, 255),
        "orange": (206, 122, 18, 255),
        "red": (210, 48, 48, 255),
        # Tkinter Hex (플라이아웃 팝업 / 툴팁 / 설정 창)
        "ui_bg": "#f3f4f6",
        "ui_card": "#ffffff",
        "ui_card_hover": "#eef1f6",
        "ui_border": "#d6dae2",
        "ui_fg": "#181a1e",
        "ui_muted": "#5f6673",
        "ui_accent": "#2563eb",
        "ui_accent_fg": "#ffffff",
        "ui_danger": "#d23030",
        "ui_input_bg": "#ffffff",
        "ui_seg_bg": "#e7eaf0",
        "ui_seg_active": "#ffffff",
    },
}


def _read_system_light_theme() -> str:
    if sys.platform != "win32":
        return "dark"
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY) as key:
            val, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
            return "light" if int(val) == 1 else "dark"
    except Exception:
        return "dark"


def detect_system_theme(force: bool = False) -> str:
    """Windows 작업표시줄 테마('dark' | 'light') 감지 (2초 TTL 캐시)."""
    global _cached_theme, _cached_at
    now = time.monotonic()
    if not force and _cached_at > 0.0 and (now - _cached_at) < _CACHE_TTL:
        return _cached_theme
    _cached_theme = _read_system_light_theme()
    _cached_at = now
    return _cached_theme


def resolve_theme(mode: str | None) -> str:
    """'auto' | 'light' | 'dark' 설정값을 실제 'light' 또는 'dark'로 결정."""
    if mode in ("light", "dark"):
        return mode
    return detect_system_theme()


def get_palette(mode: str | None) -> dict[str, Any]:
    return PALETTES[resolve_theme(mode)]
