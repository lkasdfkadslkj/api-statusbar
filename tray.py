"""tray.py - Claude 사용량 트레이 앱 (Windows / macOS)

/usage 와 동일한 소스(Anthropic OAuth usage 엔드포인트)에서 계정 전체의
실제 5시간/주간 사용률을 가져와 트레이(Windows) / 메뉴바(macOS)에 표시한다.
macOS는 pystray가 pyobjc(AppKit)를 통해 NSStatusItem을 그린다.

실행:  python tray.py
빌드:  Windows - pyinstaller --onefile --noconsole --name ClaudeUsage tray.py
      macOS   - pyinstaller --windowed --name ClaudeUsage tray.py
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
import time

import pystray
from PIL import Image, ImageDraw, ImageFont

import config
import desktop_cache
import usage_api as api

_state: dict = {"status": None}   # usage_api.Status
_lock = threading.Lock()
_stop = threading.Event()

# 데스크톱 캐시 우선, 오래됐을 때만 API 폴백(taskbar.py 와 동일한 정책).
# 폴백 주기 제한과 429 쿨다운은 모듈 전역으로 공유해 워커/수동 새로고침이
# 동시에 API 를 두들기지 않게 한다.
_last_fallback = 0.0
_retry_until = 0.0

# ---- 메뉴바 필(pill) 아이콘 렌더링 ----
# 레티나에서 흐릿하지 않도록 실제 포인트 크기의 3배로 그린 뒤 NSImage 에
# setSize_ 로 포인트 크기를 되돌려 알려준다(WideIcon._assert_image 참고).
SCALE = 3
PILL_H_PT = 16
PILL_H = PILL_H_PT * SCALE
PAD_X = 0
GLYPH_D = 14 * SCALE
GAP = 1 * SCALE
COL_GAP = 2 * SCALE

LIGHT = {"fg": (28, 28, 30, 255)}
DARK = {"fg": (245, 245, 247, 255)}


FONT_CANDIDATES = (
    ("segoeui.ttf", "arial.ttf")
    if sys.platform != "darwin"
    # SFNS.ttf = 현재 macOS 메뉴바(시계 등)가 실제로 쓰는 San Francisco 가변 폰트.
    # 구버전 macOS 대비 SFNSText.ttf(과거 파일명)도 후보에 남겨둔다.
    else ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/SFNSText.ttf",
          "/System/Library/Fonts/Helvetica.ttc")
) + ("DejaVuSans.ttf",)


def _load_font(size: int):
    for name in FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(name, size)
        except OSError:
            continue
        try:
            font.set_variation_by_name("Bold")
        except Exception:
            pass  # 가변 폰트가 아니면(Helvetica 등) 그냥 넘어간다
        return font
    return ImageFont.load_default()


def _is_dark_menu_bar() -> bool:
    """현재 macOS 메뉴바가 다크 모드인지. macOS는 Mojave 이후 메뉴바만 따로
    테마를 두지 않고 시스템 전역 외관을 그대로 쓰므로, 전역 설정값 하나만
    보면 충분하다. 조회 실패 시(비-macOS, 명령 없음 등) 라이트로 간주."""
    if sys.platform != "darwin":
        return False
    try:
        out = subprocess.run(
            ["defaults", "read", "-g", "AppleInterfaceStyle"],
            capture_output=True, text=True, timeout=2)
        return out.stdout.strip() == "Dark"
    except Exception:
        return False


def _effective_dark() -> bool:
    """설정(config['theme'])이 light/dark 로 고정돼 있으면 그걸 따르고,
    auto 면 시스템 다크모드를 따른다."""
    theme = config.load().get("theme", "auto")
    if theme == "light":
        return False
    if theme == "dark":
        return True
    return _is_dark_menu_bar()


def _sparkle_points(cx, cy, r_out, r_in, spikes=8):
    pts = []
    for i in range(spikes * 2):
        angle = math.pi * i / spikes
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + r * math.sin(angle), cy - r * math.cos(angle)))
    return pts


def _fmt_pct(pct: int | None) -> str:
    return "--" if pct is None else (f"{pct}%" if pct < 100 else "MAX")


def render_pill(session_pct: int | None, weekly_pct: int | None, dark: bool) -> Image.Image:
    """스파클 글리프 + 5h/7d % 두 칸을 보여주는 아이콘. 배경은 없이(투명) 메뉴바
    바탕이 그대로 비치고, 글자/글리프 색만 라이트/다크에 맞춰 반전된다."""
    pal = DARK if dark else LIGHT
    font = _load_font(13 * SCALE)
    t1, t2 = _fmt_pct(session_pct), _fmt_pct(weekly_pct)

    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    col_w = max(probe.textbbox((0, 0), t1, font=font)[2],
                probe.textbbox((0, 0), t2, font=font)[2])

    width = PAD_X * 2 + GLYPH_D + GAP + col_w * 2 + COL_GAP
    img = Image.new("RGBA", (width, PILL_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    gcx, gcy = PAD_X + GLYPH_D / 2, PILL_H / 2
    d.polygon(_sparkle_points(gcx, gcy, GLYPH_D * 0.5, GLYPH_D * 0.22), fill=pal["fg"])

    x = PAD_X + GLYPH_D + GAP
    for txt in (t1, t2):
        tb = d.textbbox((0, 0), txt, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        d.text((x + (col_w - tw) / 2, (PILL_H - th) / 2 - tb[1]),
               txt, font=font, fill=pal["fg"])
        x += col_w + COL_GAP
    return img


if sys.platform == "darwin":
    import io as _io

    import AppKit
    import Foundation

    class WideIcon(pystray.Icon):
        """pystray 의 macOS 백엔드는 아이콘을 메뉴바 두께에 맞춰 정사각형으로
        강제 리사이즈한다(_darwin.Icon._assert_image). 우리 필 아이콘은 가로가
        긴 형태라 그 로직을 우회해 원본 비율 그대로 표시한다."""

        def _assert_image(self):
            if (getattr(self, "_last_pil_icon", None) is self._icon
                    and self._icon_image is not None):
                return
            b = _io.BytesIO()
            self._icon.save(b, "png")
            data = Foundation.NSData(b.getvalue())
            image = AppKit.NSImage.alloc().initWithData_(data)
            image.setSize_(AppKit.NSMakeSize(
                self._icon.width / SCALE, self._icon.height / SCALE))
            self._icon_image = image
            self._status_item.button().setImage_(image)
            self._last_pil_icon = self._icon
else:
    WideIcon = pystray.Icon


def _fetch_status():
    """데스크톱 캐시 우선, 없거나 오래됐을 때만 API 폴백.

    Claude 데스크톱 앱이 켜져 있으면 이미 남기고 있는 로컬 캐시를 읽기만
    하므로 API 호출이 0회다(taskbar.py 와 동일 정책). 캐시가 없거나 오래되면
    (앱 꺼짐) usage_api 로 폴백하되, 폴링 주기·429 Retry-After 를 지킨다.
    표시할 값이 전혀 없으면 None 을 반환해 refresh() 가 이전 상태를 유지하게 한다.
    """
    global _last_fallback, _retry_until
    cached = desktop_cache.read_latest()
    if cached is not None and cached[1] < desktop_cache.STALE_AFTER:
        return cached[0]

    now = time.time()
    poll = config.load()["poll_seconds"]
    if now - _last_fallback < poll or now < _retry_until:
        return cached[0] if cached is not None else None

    _last_fallback = now
    s = api.get_status()
    if s.ok:
        return s
    if s.retry_after:
        _retry_until = time.time() + s.retry_after
    # API 폴백도 실패했으면 오래된 캐시라도 있는 게 아무 값도 없는 것보다 낫다.
    return cached[0] if cached is not None else s


def _apply_status(icon: pystray.Icon | None, s) -> None:
    with _lock:
        _state["status"] = s
    if icon is None:
        return
    dark = _effective_dark()
    if s.ok:
        icon.icon = render_pill(s.session.percent, s.weekly.percent, dark)
    else:
        icon.icon = render_pill(None, None, dark)
    icon.title = _tooltip()
    icon.update_menu()


def refresh(icon: pystray.Icon | None = None):
    s = _fetch_status()
    if s is None:
        return
    _apply_status(icon, s)


def _tooltip() -> str:
    with _lock:
        s = _state["status"]
    if s is None:
        return "Claude 사용량 (로딩중…)"
    if not s.ok:
        return f"Claude 사용량\n오류: {s.error}"
    return (
        "Claude 사용량 (Pro)\n"
        f"5시간:  {s.session.percent}%\n"
        f"주간:   {s.weekly.percent}%\n"
        f"크레딧: ${s.credit_used:.2f} / ${s.credit_limit:.0f}"
    )


# ---- 메뉴 (동적 텍스트) ----
def _mi_session(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "5시간: -"
    return f"5시간 제한: {s.session.percent}%"


def _mi_weekly(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "주간: -"
    return f"주간·전체: {s.weekly.percent}%"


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


MANUAL_FRESH_AFTER = 120  # 수동 새로고침에서 "캐시가 신선하다"고 볼 기준(초)


def _refresh_now(icon):
    """수동 새로고침. 캐시가 아주 최근(2분 이내) 샘플이면 그걸 쓰고, 그보다
    오래됐으면(=데스크톱 앱이 아직 새 샘플을 안 남겼으면) 실시간 API 를
    바로 호출한다. 사용자가 명시적으로 누른 클릭이므로 poll_seconds 주기
    제한은 무시하고 429 쿨다운만 지킨다. 결과 알림(팝업)은 띄우지 않고
    아이콘·메뉴 값 갱신으로만 조용히 반영한다.

    passive 워커의 STALE_AFTER(60분)보다 훨씬 짧게 잡은 이유: "새로고침"을
    눌렀는데 캐시가 신선하다는 이유로 옛날 값을 그대로 보여주면(예: 실제
    사용량은 늘었는데 데스크톱 앱이 아직 파일에 안 썼을 때) 버튼이 무의미해
    보인다.
    """
    global _retry_until
    cached = desktop_cache.read_latest()
    if cached is not None and cached[1] < MANUAL_FRESH_AFTER:
        _apply_status(icon, cached[0])
        return

    if time.time() < _retry_until:
        return

    s = api.get_status()
    if s.ok:
        _apply_status(icon, s)
    elif s.retry_after:
        _retry_until = time.time() + s.retry_after


def _do_refresh(icon, item):
    threading.Thread(target=_refresh_now, args=(icon,), daemon=True).start()


def _set_theme(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["theme"] = name
        config.save(cfg)
        refresh(icon)          # 아이콘 색상 즉시 반영
        icon.update_menu()     # 체크 표시 즉시 반영
    return handler


def _theme_checked(name: str):
    def checked(item):
        return config.load().get("theme", "auto") == name
    return checked


def _quit(icon, item):
    _stop.set()
    icon.stop()


def _worker(icon: pystray.Icon):
    icon.visible = True
    while not _stop.is_set():
        refresh(icon)
        # 데스크톱 캐시 확인은 잦아도 공짜(파일 읽기)다. API 폴백 주기 제한은
        # _fetch_status() 안에서 poll_seconds 로 이미 따로 걸려 있다.
        check = config.load().get("desktop_cache_check", 20)
        _stop.wait(check)


def main():
    config.ensure_file()
    theme_menu = pystray.Menu(
        pystray.MenuItem("자동(시스템 설정 따름)", _set_theme("auto"),
                         checked=_theme_checked("auto"), radio=True),
        pystray.MenuItem("라이트", _set_theme("light"),
                         checked=_theme_checked("light"), radio=True),
        pystray.MenuItem("다크", _set_theme("dark"),
                         checked=_theme_checked("dark"), radio=True),
    )
    menu = pystray.Menu(
        # 순수 정보 표시용 줄이라 클릭 액션은 없지만(action=None → no-op),
        # enabled=False 로 두면 macOS 가 비활성(회색) 스타일로 그려서 일부러
        # enabled=True 로 흰 글씨를 유지한다.
        pystray.MenuItem(_mi_session, None, enabled=True),
        pystray.MenuItem(_mi_weekly, None, enabled=True),
        pystray.MenuItem(_mi_credit, None, enabled=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("테마", theme_menu),
        pystray.MenuItem("지금 새로고침", _do_refresh),
        pystray.MenuItem("설정 파일 열기", _open_config),
        pystray.MenuItem("종료", _quit),
    )
    icon = WideIcon(
        "claude_usage",
        icon=render_pill(None, None, _effective_dark()),
        title="Claude 사용량 (로딩중…)",
        menu=menu,
    )
    threading.Thread(target=_worker, args=(icon,), daemon=True).start()
    icon.run()


if __name__ == "__main__":
    main()
