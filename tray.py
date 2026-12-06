"""tray.py - Claude / Gemini / ChatGPT Codex 사용량 트레이 앱 (macOS)

/usage 와 동일한 소스(Anthropic OAuth usage 엔드포인트)에서 계정 전체의
실제 5시간/주간 사용률을 가져와 트레이(Windows) / 메뉴바(macOS)에 표시한다.
macOS는 pystray가 pyobjc(AppKit)를 통해 NSStatusItem을 그린다.

실행:  python tray.py
빌드:  Windows - pyinstaller --onefile --noconsole --name LLMUsage tray.py
      macOS   - pyinstaller --windowed --name LLMUsage tray.py
"""
from __future__ import annotations

import contextlib
import functools
import math
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

import pystray
from PIL import Image, ImageDraw, ImageFont

import config
import codex_api
import desktop_cache
import gemini_api
import gemini_cache
import settings_window
import usage_api as api

SERVICES = ("claude", "gemini", "codex")
SERVICE_NAMES = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex"}
_fetch_guard = threading.Lock()
_fetch_context = threading.local()

_state: dict = {"status": None}   # usage_api.Status | gemini_api.Status
_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()

# 서비스별 최신 상태 및 샘플 시각 독립 보관 (모델 전환 시 과거 캐시로 되돌아가는 현상 방지)
_service_status: dict[str, any] = {service: None for service in SERVICES}
_service_sample_ts: dict[str, float] = {service: 0.0 for service in SERVICES}

# 데스크톱 캐시 우선, 오래됐을 때만 API 폴백(taskbar.py 와 동일한 정책).
# 폴백 주기 제한과 429 쿨다운은 모듈 전역으로 공유해 워커/수동 새로고침이
# 동시에 API 를 두들기지 않게 한다.
_last_fallback = 0.0
_retry_until = 0.0
_claude_error: str | None = None
_claude_error_ts = 0.0
# Gemini 연결 실패 시 점진적 백오프 및 자동 조회 간격 관리
_last_gemini_fetch = 0.0
_gemini_retry_until = 0.0
_gemini_backoff = 10.0
_gemini_error: str | None = None
_gemini_error_ts = 0.0
_last_sample_ts = 0.0
_STATUS_TYPES = {"claude": api.Status, "gemini": gemini_api.Status, "codex": codex_api.Status}

# ---- 메뉴바 필(pill) 아이콘 렌더링 ----
# 레티나에서 흐릿하지 않도록 실제 포인트 크기의 배수로 그린 뒤 NSImage 에
# setSize_ 로 포인트 크기를 되돌려 알려준다(WideIcon._assert_image 참고). 대부분의
# Retina Mac 내장 디스플레이는 backingScaleFactor 가 2이므로 2로 맞춘다 - 3배로
# 오버샘플링하면 실제 화면에 그릴 때 2배로 다운샘플되며 미세하게 리샘플링돼
# 가는 숫자 획이 더 흐릿/두껍게 보이는 원인이 될 수 있다.
SCALE = 2
PILL_H_PT = 16
PILL_H = PILL_H_PT * SCALE
PAD_X = 0
GLYPH_D = 14 * SCALE
GAP = 6 * SCALE
COL_GAP = 5 * SCALE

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
            font.set_variation_by_name("Regular")
        except Exception:
            pass  # 가변 폰트가 아니면(Helvetica 등) 그냥 넘어간다
        return font
    return ImageFont.load_default()


def _objc_pool():
    """백그라운드 스레드에서 AppKit/Core Graphics 를 쓰는 작업을 감싸는 autorelease pool.

    파이썬 threading 스레드에는 런루프가 없어 autorelease 된 Cocoa 객체가
    스레드가 끝날 때까지 해제되지 않는다. 앱 내내 도는 _worker 스레드에서는
    20초마다 그리는 아이콘 비트맵(CG Image)과 메뉴 객체가 그대로 쌓여
    하루 수백 MB씩 메모리가 늘었다. 한 번 갱신할 때마다 pool 을 비워 준다."""
    if sys.platform == "darwin":
        import objc
        return objc.autorelease_pool()
    return contextlib.nullcontext()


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


def _theme_mode() -> str:
    """설정(config['theme']): 'auto' | 'light' | 'dark'."""
    theme = config.load().get("theme", "auto")
    return theme if theme in ("light", "dark") else "auto"


def _current_service() -> str:
    """설정(config['service']): 'claude' | 'gemini' | 'codex'."""
    svc = config.load().get("service", "claude")
    return svc if svc in SERVICES else "claude"


def _display_mode() -> str:
    """설정(config['menubar_display']): 'both' | 'session' | 'weekly'."""
    dm = config.load().get("menubar_display", "both")
    return dm if dm in ("both", "session", "weekly") else "both"


# 서비스별 브랜드 아이콘 (Claude: sparkle_source.png, Gemini: gemini_source.png)
SPARKLE_CLAUDE = "sparkle_source.png"
SPARKLE_GEMINI = "gemini_source.png"
_mask_cache: dict[tuple[str, int], Image.Image] = {}


def _asset_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def _glyph_mask(asset_name: str, size: int) -> Image.Image:
    key = (asset_name, size)
    cached = _mask_cache.get(key)
    if cached is not None:
        return cached
    src = Image.open(_asset_path(asset_name)).convert("RGBA")
    mask = src.resize((size, size), Image.LANCZOS).getchannel("A")
    _mask_cache[key] = mask
    return mask


def _paste_sparkle(img: Image.Image, cx: float, cy: float, d: int, fill, asset_name: str = SPARKLE_CLAUDE) -> None:
    mask = _glyph_mask(asset_name, d)
    tint = Image.new("RGBA", (d, d), fill)
    tint.putalpha(mask)
    img.alpha_composite(tint, (round(cx - d / 2), round(cy - d / 2)))


def _fmt_pct(pct: int | None) -> str:
    return "--" if pct is None else (f"{pct}%" if pct < 100 else "MAX")


@functools.lru_cache(maxsize=None)
def _menubar_font(pt_size: float):
    """굵은 시스템 폰트 + 고정폭(tabular) 숫자. 크기별로 한 번만 만든다.

    매번 파이썬 dict/list 로 새 폰트 디스크립터를 만들면 Core Text 의 디스크립터
    캐시가 변환된 파이썬 객체를 계속 붙잡아 갱신할 때마다 메모리가 남는다."""
    import AppKit

    base_font = AppKit.NSFont.systemFontOfSize_weight_(pt_size, AppKit.NSFontWeightBold)
    # 배터리 잔량 등 다른 메뉴바 수치 표시는 고정폭(tabular) 숫자를 쓴다 - 자릿수가
    # 바뀌어도 숫자 폭이 들쭉날쭉하지 않고 세로로 가지런히 정렬된다.
    tabular_desc = base_font.fontDescriptor().fontDescriptorByAddingAttributes_({
        AppKit.NSFontFeatureSettingsAttribute: [
            {AppKit.NSFontFeatureTypeIdentifierKey: 6,     # kNumberSpacingType
             AppKit.NSFontFeatureSelectorIdentifierKey: 0},  # kMonospacedNumbersSelector
        ],
    })
    return AppKit.NSFont.fontWithDescriptor_size_(tabular_desc, pt_size) or base_font


def _render_text_native(txt: str, pt_size: float, rgba) -> Image.Image:
    """macOS 시스템 폰트 렌더러(Core Text/NSAttributedString)로 직접 그린다.
    PIL로 SFNS.ttf를 흉내내는 대신, 배터리·시계와 완전히 같은 렌더링
    파이프라인을 그대로 쓰므로 두께·자간·힌팅이 정확히 일치한다."""
    import AppKit
    import Foundation

    r, g, b, a = (c / 255 for c in rgba)
    color = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, a)
    font = _menubar_font(pt_size)
    attrs = {AppKit.NSFontAttributeName: font, AppKit.NSForegroundColorAttributeName: color}
    s = Foundation.NSMutableAttributedString.alloc().initWithString_attributes_(txt, attrs)
    # 숫자끼리만 자간을 살짝 좁힌다("%" 앞뒤 간격은 그대로 둔다).
    for i in range(len(txt) - 1):
        if txt[i].isdigit() and txt[i + 1].isdigit():
            s.addAttribute_value_range_(AppKit.NSKernAttributeName, -0.6, Foundation.NSMakeRange(i, 1))
    size = s.size()
    w, h = max(1, math.ceil(size.width)), max(1, math.ceil(size.height))
    pw, ph = w * SCALE, h * SCALE
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, pw, ph, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 32)
    rep.setSize_((w, h))
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)
    s.drawAtPoint_((0, 0))
    AppKit.NSGraphicsContext.setCurrentContext_(None)
    stride = rep.bytesPerRow()
    buf = bytes(rep.bitmapData())
    rows = [buf[y * stride: y * stride + pw * 4] for y in range(ph)]
    return Image.frombuffer("RGBA", (pw, ph), b"".join(rows), "raw", "RGBA", 0, 1)


def _render_text(txt: str, rgba) -> Image.Image:
    if sys.platform == "darwin":
        return _render_text_native(txt, 11, rgba)
    font = _load_font(13 * SCALE)
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    tb = probe.textbbox((0, 0), txt, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    img = Image.new("RGBA", (max(1, tw), max(1, th)), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((-tb[0], -tb[1]), txt, font=font, fill=rgba)
    return img


def render_pill(
    session_pct: int | None,
    weekly_pct: int | None,
    mode: str,
    service: str = "claude",
    display_mode: str = "both",
) -> Image.Image:
    """스파클 글리프 + 선택된 항목(5h+7d / 5h만 / 7d만)을 보여주는 아이콘.

    mode 가 'auto'(기본)면 macOS 진짜 템플릿 이미지(NSImage.isTemplate)로
    그린다. 배터리·와이파이 같은 다른 메뉴바 아이콘과 똑같이 시스템이
    라이트/다크 전환은 물론 vibrancy(메뉴바 배경과 블렌딩되는 반투명 톤)까지
    알아서 처리해준다 - 우리가 직접 고정 색을 칠한 이미지와는 미묘하게
    "이질적"으로 보이던 문제가 여기서 왔다. mode 를 light/dark 로 수동
    고정한 경우엔 사용자가 시스템 설정과 다른 색을 명시적으로 강제한
    것이므로, 그 색을 직접 칠한 일반(non-template) 이미지를 쓴다(이 경우엔
    자동 vibrancy 가 적용되지 않는다)."""
    template = sys.platform == "darwin" and mode == "auto"
    if template:
        fg = (0, 0, 0, 255)   # 템플릿 이미지는 알파만 보고, RGB는 시스템이 무시한 채 자체 tint
    else:
        dark = (mode == "dark") if mode != "auto" else _is_dark_menu_bar()
        fg = (DARK if dark else LIGHT)["fg"]

    if display_mode == "session":
        texts = (_fmt_pct(session_pct),)
    elif display_mode == "weekly":
        texts = (_fmt_pct(weekly_pct),)
    else:
        texts = (_fmt_pct(session_pct), _fmt_pct(weekly_pct))
    glyphs = [_render_text(t, fg) for t in texts]

    # 각자 실제 텍스트 폭만큼만 차지하게 해 우측 끝을 값에 딱 붙인다.
    text_width = sum(g.width for g in glyphs) + COL_GAP * (len(glyphs) - 1)
    width = PAD_X * 2 + GLYPH_D + GAP + text_width
    img = Image.new("RGBA", (width, PILL_H), (0, 0, 0, 0))

    gcx, gcy = PAD_X + GLYPH_D / 2, PILL_H / 2
    glyph_asset = {"gemini": SPARKLE_GEMINI, "codex": "openai_source.png"}.get(service, SPARKLE_CLAUDE)
    _paste_sparkle(img, gcx, gcy, GLYPH_D, fg, glyph_asset)

    x = PAD_X + GLYPH_D + GAP
    for glyph in glyphs:
        img.alpha_composite(glyph, (round(x), round((PILL_H - glyph.height) / 2)))
        x += glyph.width + COL_GAP
    img.info["is_template"] = template
    return img


if sys.platform == "darwin":
    import io as _io

    import AppKit
    import Foundation
    import objc

    class WideIconDelegate(Foundation.NSObject):
        icon = objc.ivar()

        @objc.namedSelector(b"showMenuDelayed:")
        def showMenuDelayed_(self, sender):
            if self.icon is None:
                return
            # 메뉴는 여는 순간 최신 값으로 만든다(아래 WideIcon._update_menu 참고).
            self.icon._build_menu()
            if self.icon._nsmenu:
                self.icon._status_item.popUpStatusItemMenu_(self.icon._nsmenu)

        @objc.namedSelector(b"activateButton:")
        def activateButton_(self, sender):
            event = AppKit.NSApp.currentEvent()
            if not event:
                self.showMenuDelayed_(sender)
                return

            # 우클릭 또는 Control+클릭 시 딜레이 없이 즉시 메뉴 오픈
            if event.type() in (AppKit.NSEventTypeRightMouseDown, AppKit.NSEventTypeRightMouseUp) or (event.modifierFlags() & AppKit.NSEventModifierFlagControl):
                AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(
                    self, b"showMenuDelayed:", None)
                self.showMenuDelayed_(sender)
                return

            count = event.clickCount()
            if count == 2:
                # 더블클릭 발생: 대기 중인 메뉴 팝업 취소하고 모델 전환 실행
                AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(
                    self, b"showMenuDelayed:", None)
                if hasattr(self.icon, "on_double_click") and self.icon.on_double_click:
                    self.icon.on_double_click(self.icon)
            elif count == 1:
                # 1회 클릭: 더블클릭 입력 여부를 위해 0.25초 대기 후 메뉴 표시
                self.performSelector_withObject_afterDelay_(
                    b"showMenuDelayed:", None, 0.25)

        @objc.namedSelector(b"activateMenuItem:")
        def activateMenuItem_(self, sender):
            if hasattr(self.icon, "_menu_handle") and self.icon._menu_handle:
                nsmenu, callbacks = self.icon._menu_handle
                idx = sender.tag()
                if 0 <= idx < len(callbacks):
                    callbacks[idx](self.icon)

    class WideIcon(pystray.Icon):
        """pystray 의 macOS 백엔드는 아이콘을 메뉴바 두께에 맞춰 정사각형으로
        강제 리사이즈한다(_darwin.Icon._assert_image). 우리 필 아이콘은 가로가
        긴 형태라 그 로직을 우회해 원본 비율 그대로 표시하며, 더블클릭 모델 전환을 지원한다."""

        def __init__(self, *args, on_double_click=None, **kwargs):
            super(WideIcon, self).__init__(*args, **kwargs)
            self.on_double_click = on_double_click
            self._nsmenu = None

            self._custom_delegate = WideIconDelegate.alloc().init()
            self._custom_delegate.icon = self
            button = self._status_item.button()
            button.setTarget_(self._custom_delegate)
            button.setAction_(b"activateButton:")
            button.sendActionOn_(
                AppKit.NSEventMaskLeftMouseDown |
                AppKit.NSEventMaskRightMouseDown
            )

        def _update_menu(self):
            # 20초마다 오는 갱신에서 NSMenu 를 통째로 다시 만들면, PyObjC 가
            # Objective-C 객체를 만들 때마다 조금씩 남기는 메모리가 쌓인다.
            # 메뉴 문구(갱신 n분 전 등)는 열 때만 보이므로 여기선 만들지 않고,
            # 클릭해서 여는 순간 _build_menu() 로 만든다.
            # status_item 에 직접 setMenu_ 를 지정하면 AppKit 이 클릭 이벤트를 가로채므로
            # setMenu_(None)으로 두고 popUpStatusItemMenu_ 로 띄운다.
            self._status_item.setMenu_(None)

        def _build_menu(self):
            callbacks = []
            nsmenu = self._create_menu(self.menu, callbacks)
            self._nsmenu = nsmenu
            self._menu_handle = (nsmenu, callbacks) if nsmenu else None

        def _create_menu_item(self, descriptor, callbacks):
            item = super(WideIcon, self)._create_menu_item(descriptor, callbacks)
            if item:
                item.setTarget_(self._custom_delegate)
                item.setAction_(b"activateMenuItem:")
            return item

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
            image.setTemplate_(bool(self._icon.info.get("is_template", False)))
            self._icon_image = image
            self._last_pil_icon = self._icon
            # 워커 스레드에서 setImage_ 하면 AppKit 이 메뉴바 아이템 폭을 다시 계산하지
            # 않을 때가 있어, 값이 길어지면 그림이 옆 아이콘을 덮는다. 항상 메인 스레드에서.
            button = self._status_item.button()
            def _set_img():
                button.setImage_(image)
                button.setNeedsLayout_(True)
                button.setNeedsDisplay_(True)

            if Foundation.NSThread.isMainThread():
                _set_img()
            else:
                AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(_set_img)
else:
    WideIcon = pystray.Icon


def _accept(status, sample_ts: float | None, service=None):
    """sample_ts 가 현재 서비스의 마지막 샘플보다 새 것일 때만 통과시킨다."""
    if status is None or sample_ts is None:
        return None
    service = service or getattr(_fetch_context, "service", _current_service())
    last_ts = _service_sample_ts.get(service, 0.0)
    if sample_ts < last_ts:
        return None
    _service_sample_ts[service] = sample_ts
    if status.ok:
        with _lock:
            _service_status[service] = status
    return status


def _fetch_status():
    """선택된 서비스(Claude / Gemini / Codex)에 맞춰 사용량 상태 조회."""
    service = _current_service()
    if service == "codex":
        return _accept(codex_api.get_status(), time.time(), "codex")
    if service == "gemini":
        return _fetch_gemini()

    return _fetch_claude()


def _fetch_gemini(force=False):
    """수동/자동 Gemini 조회가 캐시, 오류, 백오프, 계정 전환을 함께 관리한다."""
    global _last_gemini_fetch, _gemini_retry_until, _gemini_backoff, _gemini_error, _gemini_error_ts
    now = time.time()
    cached = gemini_cache.load_cache()
    cached_ts = now - cached[1] if cached is not None else None
    with _lock:
        previous = _service_status.get("gemini")
    if cached is not None and (previous is None or cached_ts > _service_sample_ts.get("gemini", 0.0)):
        accepted = _accept(cached[0], cached_ts, "gemini")
        if accepted is not None and cached_ts > _gemini_error_ts:
            _gemini_error = None
        with _lock:
            previous = _service_status.get("gemini")

    poll = config.load().get("gemini_poll_seconds", 300)
    if not force:
        if now < _gemini_retry_until:
            if previous is not None:
                return previous
            if _gemini_error:
                return gemini_api.Status(
                    gemini_api._none_limit(), gemini_api._none_limit(),
                    ok=False, error=_gemini_error,
                )
            return None
        if previous is not None and now - _last_gemini_fetch < poll:
            return previous

    s = gemini_api.get_status()
    if s.ok:
        # 동일 계정에서 일시적으로 plan_tier만 늦게 온 경우 기존 플랜을 유지하되,
        # 계정이 바뀌었으면 이전 계정의 플랜을 절대 이어받지 않는다.
        if (
            s.plan is None
            and previous is not None
            and previous.plan
            and s.account
            and s.account == previous.account
        ):
            s.plan = previous.plan
        _last_gemini_fetch = now
        _gemini_error = None
        _gemini_retry_until = 0.0
        _gemini_backoff = 10.0  # 성공 시 백오프 초기화
        gemini_cache.save_cache(s)
        return _accept(s, now, "gemini")

    _gemini_error = s.error or "사용량 조회 실패"
    _gemini_error_ts = time.time()
    # 실패 시 점진적 백오프 (10s -> 20s -> 40s -> 80s -> 120s)
    _gemini_retry_until = _gemini_error_ts + _gemini_backoff
    _gemini_backoff = min(_gemini_backoff * 2, 120.0)
    # 마지막 성공값은 유지하되 오류와 데이터 시각을 별도로 표시한다.
    # 실패 시각으로 샘플 시각을 덮어쓰지 않아야 뒤늦게 도착한 캐시가 거부되지 않는다.
    return previous if previous is not None else s


def _fetch_claude(force=False):
    """수동/자동 조회가 캐시, 오류, 재시도 시각을 함께 관리한다."""
    global _last_fallback, _retry_until, _claude_error, _claude_error_ts
    now = time.time()
    cached = desktop_cache.read_latest()
    cached_ts = now - cached[1] if cached is not None else None
    accepted = _accept(cached[0], cached_ts, "claude") if cached else None
    if accepted is not None and cached_ts > _claude_error_ts:
        _claude_error = None
    with _lock:
        previous = _service_status.get("claude")

    fresh_after = MANUAL_FRESH_AFTER if force else desktop_cache.STALE_AFTER
    if cached is not None and cached[1] < fresh_after:
        return previous

    poll = config.load().get("poll_seconds", 900)
    if now < _retry_until or (not force and now - _last_fallback < poll):
        return previous

    _last_fallback = now
    s = api.get_status()
    if s.ok:
        _claude_error = None
        _retry_until = 0.0
        return _accept(s, now, "claude")
    _claude_error = s.error or "사용량 조회 실패"
    _claude_error_ts = time.time()
    if s.retry_after:
        _retry_until = _claude_error_ts + s.retry_after
    # 마지막 성공값은 유지하되 오류와 데이터 시각을 별도로 표시한다.
    # 실패 시각으로 샘플 시각을 덮어쓰면 뒤늦게 도착한 캐시가 거부된다.
    return previous if previous is not None else s


def _apply_status(icon: pystray.Icon | None, s) -> None:
    service = _current_service()
    if getattr(_fetch_context, "service", service) != service:
        return
    expected_type = _STATUS_TYPES.get(service)
    if s is not None and expected_type is not None and not isinstance(s, expected_type):
        return
    with _lock:
        prev_s = _service_status.get(service)
        # 실패(not s.ok) 시 이전의 유효한(ok) 상태가 이미 있다면 화면을 비우지 않고 수치 유지
        if (s is None or not s.ok) and (prev_s is not None and prev_s.ok):
            icon_status = prev_s
            _state["status"] = s if s is not None else prev_s
        else:
            icon_status = s
            _state["status"] = s
            if s and s.ok:
                _service_status[service] = s

    if icon is None:
        return
    mode = _theme_mode()
    disp = _display_mode()
    if icon_status and icon_status.ok:
        pcts = (icon_status.session.percent, icon_status.weekly.percent)
    else:
        pcts = (None, None)
    # 표시할 값이 그대로면 아이콘을 다시 그리지 않는다(20초마다 비트맵·NSImage 를
    # 새로 만들 이유가 없다). render_pill 은 이 인자들만으로 결과가 정해진다.
    pill_key = (*pcts, mode, service, disp)
    if getattr(icon, "_pill_key", None) != pill_key:
        icon.icon = render_pill(*pcts, mode, service, disp)
        icon._pill_key = pill_key
    icon.title = _tooltip()
    icon.update_menu()
    logging.info("%s | %s", SERVICE_NAMES[service], icon.title.replace("\n", " | "))


def refresh(icon: pystray.Icon | None = None):
    with _fetch_guard:
        service = _current_service()
        _fetch_context.service = service
        try:
            s = _fetch_status()
            if s is not None and service == _current_service():
                _apply_status(icon, s)
        finally:
            del _fetch_context.service


def _limit_reset_str(limit) -> str | None:
    resets_at = getattr(limit, "resets_at", None)
    if isinstance(limit, (gemini_api.Limit, api.Limit)) and resets_at is not None:
        return gemini_api.format_reset_delta(resets_at)
    return getattr(limit, "reset_str", None)


def _format_age(age: float) -> str:
    minutes = int(max(0, age) // 60)
    if minutes < 60:
        return f"{minutes}분 전"
    hours, rem_minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}시간 {rem_minutes}분 전" if rem_minutes else f"{hours}시간 전"
    days, rem_hours = divmod(hours, 24)
    return f"{days}일 {rem_hours}시간 전" if rem_hours else f"{days}일 전"


def _format_retry_wait(remaining: float) -> str:
    if remaining >= 60:
        return f"{math.ceil(remaining / 60)}분 후 재시도"
    return f"{math.ceil(remaining)}초 후 재시도"


def _tooltip() -> str:
    with _lock:
        s = _state["status"]
    service = _current_service()
    name = SERVICE_NAMES[service]
    if s is None:
        return f"{name} 사용량 (로딩중…)"
    if not s.ok:
        if service in ("claude", "gemini"):
            return f"{name} 사용량\n오류: {s.error}\n{_mi_update(None)}"
        return f"{name} 사용량\n오류: {s.error}"

    if service == "gemini":
        rs = _limit_reset_str(s.session)
        rw = _limit_reset_str(s.weekly)
        r5 = f" (리셋: {rs})" if rs else ""
        r7 = f" (리셋: {rw})" if rw else ""
        return (
            f"{name} 사용량\n"
            f"5시간:  {_fmt_pct(s.session.percent)}{r5}\n"
            f"주간:   {_fmt_pct(s.weekly.percent)}{r7}\n"
            f"Gemini 플랜: {s.plan or '확인 불가'}\n"
            f"{_mi_update(None)}"
        )

    if service == "codex":
        r5 = f" (리셋: {s.session.reset_str})" if getattr(s.session, "reset_str", None) else ""
        rw = f" (리셋: {s.weekly.reset_str})" if getattr(s.weekly, "reset_str", None) else ""
        return (
            f"{name} 사용량\n"
            f"5시간:  {_fmt_pct(s.session.percent)}{r5}\n"
            f"주간:   {_fmt_pct(s.weekly.percent)}{rw}"
        )

    rs = _limit_reset_str(s.session)
    rw = _limit_reset_str(s.weekly)
    r5 = f" (리셋: {rs})" if rs else ""
    r7 = f" (리셋: {rw})" if rw else ""
    return (
        "Claude 사용량\n"
        f"5시간:  {_fmt_pct(s.session.percent)}{r5}\n"
        f"주간:   {_fmt_pct(s.weekly.percent)}{r7}\n"
        f"Claude 플랜: {s.plan or '확인 불가'}\n"
        f"{_mi_update(None)}"
    )


# ---- 메뉴 (동적 텍스트) ----
def _mi_update(_):
    service = _current_service()
    if service == "gemini":
        ts = _service_sample_ts.get("gemini", 0.0)
        stale_after = gemini_cache.STALE_AFTER
        error = _gemini_error
        retry_until = _gemini_retry_until
    else:
        ts = _service_sample_ts.get("claude", 0.0)
        stale_after = desktop_cache.STALE_AFTER
        error = _claude_error
        retry_until = _retry_until
    now = time.time()
    if ts:
        age = max(0, now - ts)
        stamp = datetime.fromtimestamp(ts).astimezone().strftime("%m/%d %H:%M")
        text = f"마지막 갱신: {stamp} · {_format_age(age)}"
        if age >= stale_after:
            text += " · 오래된 값"
    else:
        text = "사용량 갱신 대기 중"
    if error:
        text += f" · 조회 실패: {error}"
    if now < retry_until:
        text += f" · {_format_retry_wait(retry_until - now)}"
    return text


def _mi_session(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "5시간: -"
    rs = _limit_reset_str(s.session)
    r = f" ({rs})" if rs else ""
    return f"5시간 제한: {_fmt_pct(s.session.percent)}{r}"


def _mi_weekly(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "주간: -"
    rw = _limit_reset_str(s.weekly)
    r = f" ({rw})" if rw else ""
    return f"주간·전체: {_fmt_pct(s.weekly.percent)}{r}"


def _mi_plan(_):
    with _lock:
        s = _state["status"]
    service = _current_service()
    if service == "codex":
        return f"ChatGPT 플랜: {s.plan.title() or '확인 불가'}" if s and s.ok else "Codex · 로그인 상태 확인"
    if service == "gemini":
        return f"Gemini 플랜: {s.plan or '확인 불가'}" if s and s.ok else "Gemini 플랜: 확인 불가"
    if not s or not s.ok:
        return "Claude 플랜: 확인 불가"
    return f"Claude 플랜: {s.plan or '확인 불가'}"


def _open_config(icon, item):
    p = config.ensure_file()
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
        return
    try:
        os.startfile(str(p))  # type: ignore[attr-defined]
    except Exception:
        subprocess.Popen(["notepad.exe", str(p)])


def _on_settings_saved(icon: pystray.Icon | None):
    with _lock:
        status = _state["status"]
    _apply_status(icon, status)
    _wake.set()


def _open_settings(icon, item):
    if sys.platform == "darwin":
        settings_window.show_settings(
            on_saved=lambda: _on_settings_saved(icon),
            on_open_json=lambda: _open_config(icon, None),
        )
        return
    _open_config(icon, item)


MANUAL_FRESH_AFTER = 120  # 수동 새로고침에서 "캐시가 신선하다"고 볼 기준(초)


def _refresh_now_impl(icon):
    """수동 새로고침."""
    service = _current_service()
    if service == "codex":
        s = codex_api.get_status(force=True)
        _accept(s, time.time(), "codex")
        if _current_service() == "codex":
            _apply_status(icon, s)
        return
    if service == "gemini":
        _apply_status(icon, _fetch_gemini(force=True))
        return

    _apply_status(icon, _fetch_claude(force=True))


def _refresh_now(icon):
    with _fetch_guard, _objc_pool():
        _fetch_context.service = _current_service()
        try:
            _refresh_now_impl(icon)
        finally:
            del _fetch_context.service


def _do_refresh(icon, item):
    threading.Thread(target=_refresh_now, args=(icon,), daemon=True).start()


def _set_service(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["service"] = name
        config.save(cfg)
        global _gemini_retry_until, _gemini_backoff
        _gemini_retry_until = 0.0
        _gemini_backoff = 10.0
        # 1순위: 메모리에 이미 보관 중인 해당 서비스의 최신 상태가 있으면 즉시 렌더링 (과거 캐시 점프 완전 방지)
        with _lock:
            mem_s = _service_status.get(name)
        if mem_s is not None and mem_s.ok:
            _apply_status(icon, mem_s)
        else:
            # 2순위: 최초 실행 등 메모리에 없으면 디스크 캐시 읽기
            _apply_status(icon, None)
            if name == "gemini":
                cached = gemini_cache.load_cache()
                if cached is not None:
                    _service_sample_ts["gemini"] = time.time() - cached[1]
                    with _lock:
                        _service_status["gemini"] = cached[0]
                    _apply_status(icon, cached[0])
            elif name == "claude":
                cached = desktop_cache.read_latest()
                if cached is not None:
                    _service_sample_ts["claude"] = time.time() - cached[1]
                    with _lock:
                        _service_status["claude"] = cached[0]
                    _apply_status(icon, cached[0])
        icon.update_menu()
        # 백그라운드 스레드에서 실시간 최신값 조회 (UI 프리징 완전 방지)
        threading.Thread(target=_refresh_now, args=(icon,), daemon=True).start()
    return handler


def _service_checked(name: str):
    def checked(item):
        return config.load().get("service", "claude") == name
    return checked


def _set_theme(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["theme"] = name
        config.save(cfg)
        with _lock:
            status = _state["status"]
        _apply_status(icon, status)  # 네트워크 조회 없이 테마 즉시 반영
        icon.update_menu()     # 체크 표시 즉시 반영
    return handler


def _theme_checked(name: str):
    def checked(item):
        return config.load().get("theme", "auto") == name
    return checked


def _quit(icon, item):
    _stop.set()
    _wake.set()
    icon.stop()


def _worker(icon: pystray.Icon):
    icon.visible = True
    # 앱을 막 켰을 때는 수동 새로고침과 동일한 기준으로 한 번 강제 확인한다.
    # passive 루프의 60분 기준(STALE_AFTER)을 그대로 쓰면, 직전에 수동
    # 새로고침으로 본 실시간 값(디스크에 저장 안 됨)은 재시작과 함께 사라지고
    # 데스크톱 캐시 파일의 예전 값이 다시 뜨는 것처럼 보인다.
    _refresh_now(icon)
    while not _stop.is_set():
        # 데스크톱 캐시 확인은 잦아도 공짜(파일 읽기)다. API 폴백 주기 제한은
        # _fetch_status() 안에서 poll_seconds 로 이미 따로 걸려 있다.
        check = config.load().get("desktop_cache_check", 20)
        _wake.wait(check)
        _wake.clear()
        if _stop.is_set():
            return
        with _objc_pool():
            refresh(icon)


def _toggle_service(icon):
    current = _current_service()
    next_svc = SERVICES[(SERVICES.index(current) + 1) % len(SERVICES)]
    _set_service(next_svc)(icon, None)


def main():
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description="AI 구독 사용량 메뉴바")
    parser.add_argument("--service", choices=SERVICES)
    args = parser.parse_args()
    config.ensure_file()
    if args.service:
        cfg = config.load()
        cfg["service"] = args.service
        config.save(cfg)
    model_menu = pystray.Menu(
        pystray.MenuItem("Claude", _set_service("claude"),
                         checked=_service_checked("claude"), radio=True),
        pystray.MenuItem("Gemini", _set_service("gemini"),
                         checked=_service_checked("gemini"), radio=True),
        pystray.MenuItem("Codex", _set_service("codex"),
                         checked=_service_checked("codex"), radio=True),
    )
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
        pystray.MenuItem(_mi_plan, None, enabled=True),
        pystray.MenuItem(_mi_update, None, enabled=True,
                         visible=lambda item: _current_service() in ("claude", "gemini")),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("모델 선택", model_menu),
        pystray.MenuItem("테마", theme_menu),
        pystray.MenuItem("지금 새로고침", _do_refresh),
        pystray.MenuItem("설정…", _open_settings),
        pystray.MenuItem("종료", _quit),
    )
    icon = WideIcon(
        "api_statusbar",
        icon=render_pill(None, None, _theme_mode(), _current_service(), _display_mode()),
        title=f"{SERVICE_NAMES[_current_service()]} 사용량 (로딩중…)",
        menu=menu,
        on_double_click=_toggle_service,
    )
    threading.Thread(target=_worker, args=(icon,), daemon=True).start()
    icon.run()


if __name__ == "__main__":
    main()
