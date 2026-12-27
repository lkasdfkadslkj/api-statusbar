"""pill.py - 메뉴바에 표시하는 필(pill) 모양 아이콘(서비스 글리프 + 사용률)을 그린다."""
from __future__ import annotations

import functools
import math
import os
import sys

import AppKit
import Foundation
from PIL import Image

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
ITEM_GAP = 11 * SCALE

LIGHT = {"fg": (28, 28, 30, 255)}
DARK = {"fg": (245, 245, 247, 255)}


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


def fmt_pct(pct: int | None) -> str:
    return "--" if pct is None else (f"{pct}%" if pct < 100 else "MAX")


@functools.lru_cache(maxsize=None)
def _menubar_font(pt_size: float):
    """굵은 시스템 폰트 + 고정폭(tabular) 숫자. 크기별로 한 번만 만든다.

    매번 파이썬 dict/list 로 새 폰트 디스크립터를 만들면 Core Text 의 디스크립터
    캐시가 변환된 파이썬 객체를 계속 붙잡아 갱신할 때마다 메모리가 남는다."""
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


def _render_text(txt: str, rgba, pt_size: float = 11) -> Image.Image:
    """macOS 시스템 폰트 렌더러(Core Text/NSAttributedString)로 직접 그린다.
    PIL로 SFNS.ttf를 흉내내는 대신, 배터리·시계와 완전히 같은 렌더링
    파이프라인을 그대로 쓰므로 두께·자간·힌팅이 정확히 일치한다."""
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
    AppKit.NSGraphicsContext.saveGraphicsState()
    try:
        AppKit.NSGraphicsContext.setCurrentContext_(ctx)
        s.drawAtPoint_((0, 0))
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    stride = rep.bytesPerRow()
    buf = bytes(rep.bitmapData())
    rows = [buf[y * stride: y * stride + pw * 4] for y in range(ph)]
    return Image.frombuffer("RGBA", (pw, ph), b"".join(rows), "raw", "RGBA", 0, 1)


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
    template = mode == "auto"
    if template:
        fg = (0, 0, 0, 255)   # 템플릿 이미지는 알파만 보고, RGB는 시스템이 무시한 채 자체 tint
    else:
        fg = (DARK if mode == "dark" else LIGHT)["fg"]

    if display_mode == "session":
        texts = (fmt_pct(session_pct),)
    elif display_mode == "weekly":
        texts = (fmt_pct(weekly_pct),)
    else:
        texts = (fmt_pct(session_pct), fmt_pct(weekly_pct))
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


def render_pills(
    items: list[tuple[str, int | None, int | None]] | tuple[tuple[str, int | None, int | None], ...],
    mode: str,
    display_mode: str = "both",
) -> Image.Image:
    """선택된 여러 서비스의 필 아이콘을 하나의 이미지로 가로 직렬 합성한다."""
    if not items:
        return render_pill(None, None, mode, "claude", display_mode)
    if len(items) == 1:
        service, session_pct, weekly_pct = items[0]
        return render_pill(session_pct, weekly_pct, mode, service, display_mode)

    segments = [
        render_pill(session_pct, weekly_pct, mode, service, display_mode)
        for service, session_pct, weekly_pct in items
    ]
    total_w = sum(seg.width for seg in segments) + ITEM_GAP * (len(segments) - 1)
    img = Image.new("RGBA", (total_w, PILL_H), (0, 0, 0, 0))
    x = 0
    for seg in segments:
        img.alpha_composite(seg, (x, 0))
        x += seg.width + ITEM_GAP
    img.info["is_template"] = (mode == "auto")
    return img
