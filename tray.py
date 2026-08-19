"""tray.py - Claude 사용량 트레이 앱 (Windows / macOS)

/usage 와 동일한 소스(Anthropic OAuth usage 엔드포인트)에서 계정 전체의
실제 5시간/주간 사용률을 가져와 트레이(Windows) / 메뉴바(macOS)에 표시한다.
macOS는 pystray가 pyobjc(AppKit)를 통해 NSStatusItem을 그린다.

실행:  python tray.py
빌드:  Windows - pyinstaller --onefile --noconsole --name ClaudeUsage tray.py
      macOS   - pyinstaller --windowed --name ClaudeUsage tray.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime, timezone

import pystray
from PIL import Image, ImageDraw, ImageFont

import config
import usage_api as api

ICON_SIZE = 128

_state: dict = {"status": None}   # usage_api.Status
_lock = threading.Lock()
_stop = threading.Event()

GREEN = (60, 150, 90)
ORANGE = (210, 140, 40)
RED = (200, 60, 60)
GREY = (90, 96, 110)


FONT_CANDIDATES = (
    ("segoeui.ttf", "arial.ttf")
    if sys.platform != "darwin"
    else ("/System/Library/Fonts/SFNSText.ttf", "/System/Library/Fonts/Helvetica.ttc")
) + ("DejaVuSans.ttf",)


def _load_font(size: int):
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _color(pct: int | None, severity: str, crit: int) -> tuple[int, int, int]:
    if pct is None:
        return GREY
    if pct >= crit or severity in ("severe", "critical", "exceeded"):
        return RED
    if severity == "warning" or pct >= 75:
        return ORANGE
    return GREEN


def render_icon(pct: int | None, color: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([4, 4, ICON_SIZE - 4, ICON_SIZE - 4], radius=24, fill=color)
    if pct is None:
        label, fsize = "…", 60
    elif pct >= 100:
        label, fsize = "MAX", 46
    else:
        label, fsize = str(pct), 68
    font = _load_font(fsize)
    box = d.textbbox((0, 0), label, font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((ICON_SIZE - w) / 2 - box[0], (ICON_SIZE - h) / 2 - box[1]),
           label, font=font, fill=(255, 255, 255, 255))
    return img


def _fmt_reset(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    now = datetime.now(timezone.utc)
    delta = dt - now
    mins = int(delta.total_seconds() // 60)
    if mins < 0:
        return "곧"
    h, m = divmod(mins, 60)
    when = dt.astimezone().strftime("%H:%M")
    return f"{h}h{m:02d}m 후 ({when})" if h else f"{m}m 후 ({when})"


def _primary_pct(s) -> tuple[int | None, str]:
    """아이콘에 표시할 (percent, severity)."""
    cfg = config.load()
    mode = cfg.get("primary", "session")
    if mode == "weekly":
        return s.weekly.percent, s.weekly.severity
    if mode == "max":
        sp = s.session.percent or 0
        wp = s.weekly.percent or 0
        return (s.session if sp >= wp else s.weekly).percent, \
               (s.session if sp >= wp else s.weekly).severity
    return s.session.percent, s.session.severity


def refresh(icon: pystray.Icon | None = None):
    s = api.get_status()
    with _lock:
        _state["status"] = s
    if icon is not None:
        cfg = config.load()
        if s.ok:
            pct, sev = _primary_pct(s)
            icon.icon = render_icon(pct, _color(pct, sev, cfg["crit_pct"]))
        else:
            icon.icon = render_icon(None, GREY)
        icon.title = _tooltip()
        icon.update_menu()


def _tooltip() -> str:
    with _lock:
        s = _state["status"]
    if s is None:
        return "Claude 사용량 (로딩중…)"
    if not s.ok:
        return f"Claude 사용량\n오류: {s.error}"
    return (
        "Claude 사용량 (Pro)\n"
        f"5시간:  {s.session.percent}%   리셋 {_fmt_reset(s.session.resets_at)}\n"
        f"주간:   {s.weekly.percent}%   리셋 {_fmt_reset(s.weekly.resets_at)}\n"
        f"크레딧: ${s.credit_used:.2f} / ${s.credit_limit:.0f}"
    )


# ---- 메뉴 (동적 텍스트) ----
def _mi_session(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "5시간: -"
    return f"5시간 제한: {s.session.percent}%   {_fmt_reset(s.session.resets_at)}"


def _mi_weekly(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "주간: -"
    return f"주간·전체: {s.weekly.percent}%   {_fmt_reset(s.weekly.resets_at)}"


def _mi_credit(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "크레딧: -"
    return f"크레딧: ${s.credit_used:.2f} / ${s.credit_limit:.0f}"


def _open_config(icon, item):
    p = config.ensure_file()
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
        return
    try:
        os.startfile(str(p))  # type: ignore[attr-defined]
    except Exception:
        subprocess.Popen(["notepad.exe", str(p)])


def _do_refresh(icon, item):
    threading.Thread(target=refresh, args=(icon,), daemon=True).start()


def _quit(icon, item):
    _stop.set()
    icon.stop()


def _worker(icon: pystray.Icon):
    icon.visible = True
    while not _stop.is_set():
        refresh(icon)
        _stop.wait(config.load()["poll_seconds"])


def main():
    config.ensure_file()
    menu = pystray.Menu(
        pystray.MenuItem(_mi_session, None, enabled=False),
        pystray.MenuItem(_mi_weekly, None, enabled=False),
        pystray.MenuItem(_mi_credit, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("지금 새로고침", _do_refresh),
        pystray.MenuItem("설정 파일 열기", _open_config),
        pystray.MenuItem("종료", _quit),
    )
    icon = pystray.Icon(
        "claude_usage",
        icon=render_icon(None, GREY),
        title="Claude 사용량 (로딩중…)",
        menu=menu,
    )
    threading.Thread(target=_worker, args=(icon,), daemon=True).start()
    icon.run()


if __name__ == "__main__":
    main()
