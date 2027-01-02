"""taskbar_render.py - Pillow 2x 슈퍼샘플링 작업표시줄 오버레이 렌더러.

막대바 모드(bar)와 컴팩트 모드(compact), 표시 항목(both/session/weekly),
다크/라이트 테마, Per-Monitor DPI 배율, 브랜드 알파 마스크 로고, 한글 폰트 폴백,
Premultiplied BGRA 변환을 담당한다.
"""
from __future__ import annotations

import functools
import os
import sys
from dataclasses import dataclass
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

import win_theme

LOGICAL_HEIGHT = 40
TILE_GAP = 6
PILL_RADIUS = 8

SERVICE_ASSETS: dict[str, str] = {
    "claude": "sparkle_source.png",
    "gemini": "gemini_source.png",
    "codex": "openai_source.png",
}


@dataclass(frozen=True)
class RenderItem:
    service: str
    session_pct: int | None
    weekly_pct: int | None
    session_severity: str = "normal"
    weekly_severity: str = "normal"
    dim: bool = False


def asset_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def fmt_pct(pct: int | None) -> str:
    if pct is None:
        return "--"
    if pct >= 100:
        return "MAX"
    return f"{max(0, int(pct))}%"


def _has_non_ascii(text: str) -> bool:
    return any(ord(ch) > 127 for ch in text)


def _font_candidates(hangul: bool) -> tuple[str, ...]:
    win_fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    if hangul:
        return (
            os.path.join(win_fonts, "malgunbd.ttf"),
            os.path.join(win_fonts, "malgun.ttf"),
            "malgunbd.ttf",
            "malgun.ttf",
            "/System/Library/Fonts/AppleSDGothicNeo.ttc",
            "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        )
    return (
        os.path.join(win_fonts, "seguisb.ttf"),
        os.path.join(win_fonts, "segoeuib.ttf"),
        os.path.join(win_fonts, "segoeui.ttf"),
        "seguisb.ttf",
        "segoeuib.ttf",
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )


@functools.lru_cache(maxsize=64)
def _load_font(px_size: int, hangul: bool = False) -> ImageFont.ImageFont:
    size = max(8, int(px_size))
    for path in _font_candidates(hangul):
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


@functools.lru_cache(maxsize=64)
def _glyph_mask(service: str, px_size: int) -> Image.Image | None:
    fname = SERVICE_ASSETS.get(service, SERVICE_ASSETS["claude"])
    path = asset_path(fname)
    if not os.path.isfile(path):
        return None
    try:
        src = Image.open(path).convert("RGBA")
        return src.resize((px_size, px_size), Image.Resampling.LANCZOS).getchannel("A")
    except OSError:
        return None


def _paste_logo(
    canvas: Image.Image, cx: float, cy: float, size: int, color: tuple[int, int, int, int], service: str
) -> None:
    mask = _glyph_mask(service, size)
    if mask is None:
        draw = ImageDraw.Draw(canvas)
        r = size / 2
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)
        return
    tint = Image.new("RGBA", (size, size), color)
    tint.putalpha(mask)
    canvas.alpha_composite(tint, (round(cx - size / 2), round(cy - size / 2)))


def _usage_color(
    pct: int | None,
    sev: str,
    crit_pct: int,
    palette: dict,
    *,
    dim: bool = False,
    for_text: bool = False,
) -> tuple[int, int, int, int]:
    if dim or pct is None:
        return palette["muted"]
    if pct >= crit_pct or sev in ("severe", "critical", "exceeded"):
        return palette["red"]
    if sev == "warning" or pct >= 75:
        return palette["orange"]
    return palette["fg"] if for_text else palette["green"]


def _draw_text(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    text: str,
    color: tuple[int, int, int, int],
    px_size: int,
    anchor: str = "lm",
) -> None:
    font = _load_font(px_size, hangul=_has_non_ascii(text))
    draw.text((x, y), text, fill=color, font=font, anchor=anchor)


def _normalize_items(
    items: Sequence[RenderItem | tuple],
) -> list[RenderItem]:
    result: list[RenderItem] = []
    for item in items:
        if isinstance(item, RenderItem):
            result.append(item)
        else:
            svc = item[0]
            sp = item[1] if len(item) > 1 else None
            wp = item[2] if len(item) > 2 else None
            result.append(RenderItem(svc, sp, wp))
    return result


def tile_width_dip(bar_style: str, display_mode: str) -> int:
    if bar_style == "compact":
        return 62
    return 114 if display_mode == "both" else 120


def _render_flash(
    flash_text: str,
    resolved_theme: str,
    dpi_scale: float,
) -> Image.Image:
    palette = win_theme.PALETTES["light" if resolved_theme == "light" else "dark"]
    scale = max(0.75, float(dpi_scale))
    ss = 2.0 * scale

    font = _load_font(round(11.5 * ss), hangul=_has_non_ascii(flash_text))
    bbox = font.getbbox(flash_text)
    text_w_dip = (bbox[2] - bbox[0]) / ss if bbox else len(flash_text) * 8.0
    w_dip = max(114, min(240, int(round(text_w_dip + 24))))
    w_px = max(1, round(w_dip * scale))
    h_px = max(1, round(LOGICAL_HEIGHT * scale))

    canvas = Image.new("RGBA", (w_px * 2, h_px * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    pad = round(2 * ss)
    draw.rounded_rectangle(
        (pad, pad, canvas.width - 1 - pad, canvas.height - 1 - pad),
        radius=round(PILL_RADIUS * ss),
        fill=palette["pill_bg"],
        outline=palette["pill_border"],
        width=max(1, round(1 * ss)),
    )
    _draw_text(
        draw,
        canvas.width / 2,
        canvas.height / 2,
        flash_text,
        palette["fg"],
        round(11.5 * ss),
        anchor="mm",
    )
    return canvas.resize((w_px, h_px), Image.Resampling.LANCZOS)


def render_taskbar(
    items: Sequence[RenderItem | tuple],
    *,
    bar_style: str = "bar",
    display_mode: str = "both",
    resolved_theme: str = "dark",
    dpi_scale: float = 1.0,
    crit_pct: int = 95,
    flash_text: str | None = None,
) -> Image.Image:
    """작업표시줄 오버레이용 RGBA 이미지를 2x 슈퍼샘플링으로 생성한다."""
    theme = "light" if resolved_theme == "light" else "dark"
    style = "compact" if bar_style == "compact" else "bar"
    mode = display_mode if display_mode in ("both", "session", "weekly") else "both"
    scale = max(0.75, float(dpi_scale))

    if flash_text:
        return _render_flash(flash_text, theme, scale)

    norm_items = _normalize_items(items) or [RenderItem("claude", None, None)]
    palette = win_theme.PALETTES[theme]

    tile_w = tile_width_dip(style, mode)
    total_w_dip = tile_w * len(norm_items) + TILE_GAP * (len(norm_items) - 1)
    w_px = max(1, round(total_w_dip * scale))
    h_px = max(1, round(LOGICAL_HEIGHT * scale))

    ss = 2.0 * scale
    canvas = Image.new("RGBA", (w_px * 2, h_px * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    logo_px = max(8, round(16 * ss))
    border_w = max(1, round(1 * ss))
    pill_rad = round(PILL_RADIUS * ss)
    pill_inset_y = round(2 * ss)

    for idx, item in enumerate(norm_items):
        ox_dip = idx * (tile_w + TILE_GAP)
        x0 = round(ox_dip * ss)
        x1 = min(canvas.width - 1, round((ox_dip + tile_w) * ss) - 1)
        y0 = pill_inset_y
        y1 = canvas.height - 1 - pill_inset_y

        # 은은한 반투명 라운드 필 배경 (Windows 11 Mica/블러 작업표시줄 투과)
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=pill_rad,
            fill=palette["pill_bg"],
            outline=palette["pill_border"],
            width=border_w,
        )

        txt_color = palette["muted"] if item.dim else palette["fg"]
        logo_cx = (ox_dip + 7 + 8) * ss
        logo_cy = (LOGICAL_HEIGHT / 2) * ss
        _paste_logo(canvas, logo_cx, logo_cy, logo_px, txt_color, item.service)

        if style == "bar":
            _draw_bar_tile(draw, ox_dip, tile_w, item, mode, crit_pct, palette, ss)
        else:
            _draw_compact_tile(draw, ox_dip, tile_w, item, mode, crit_pct, palette, ss)

    return canvas.resize((w_px, h_px), Image.Resampling.LANCZOS)


def _draw_bar_tile(
    draw: ImageDraw.ImageDraw,
    ox_dip: float,
    tile_w: int,
    item: RenderItem,
    mode: str,
    crit_pct: int,
    palette: dict,
    ss: float,
) -> None:
    txt_col = palette["muted"] if item.dim else palette["fg"]
    lbl_x = (ox_dip + 27.5) * ss
    pct_right_x = (ox_dip + tile_w - 6.5) * ss

    if mode == "both":
        rows = (
            (12.5, "5h", item.session_pct, item.session_severity),
            (27.5, "7d", item.weekly_pct, item.weekly_severity),
        )
        bar_x0 = (ox_dip + 44.0) * ss
        bar_w = 38.0 * ss
        bar_h = 6.0 * ss
        font_lbl = round(10.0 * ss)
        font_pct = round(10.5 * ss)
    else:
        if mode == "session":
            rows = ((20.0, "5h", item.session_pct, item.session_severity),)
        else:
            rows = ((20.0, "7d", item.weekly_pct, item.weekly_severity),)
        bar_x0 = (ox_dip + 45.0) * ss
        bar_w = 40.0 * ss
        bar_h = 7.0 * ss
        font_lbl = round(11.0 * ss)
        font_pct = round(11.5 * ss)

    bar_rad = bar_h / 2.0
    for cy_dip, label, pct, sev in rows:
        cy = cy_dip * ss
        _draw_text(draw, lbl_x, cy, label, txt_col, font_lbl, anchor="lm")

        by0 = cy - bar_h / 2.0
        by1 = cy + bar_h / 2.0
        draw.rounded_rectangle(
            (bar_x0, by0, bar_x0 + bar_w, by1),
            radius=bar_rad,
            fill=palette["track"],
        )
        if pct is not None and pct > 0:
            frac = max(0.0, min(100.0, float(pct))) / 100.0
            fill_w = max(bar_h, bar_w * frac)
            fill_w = min(bar_w, fill_w)
            fill_col = _usage_color(pct, sev, crit_pct, palette, dim=item.dim, for_text=False)
            draw.rounded_rectangle(
                (bar_x0, by0, bar_x0 + fill_w, by1),
                radius=bar_rad,
                fill=fill_col,
            )

        _draw_text(draw, pct_right_x, cy, fmt_pct(pct), txt_col, font_pct, anchor="rm")


def _draw_compact_tile(
    draw: ImageDraw.ImageDraw,
    ox_dip: float,
    tile_w: int,
    item: RenderItem,
    mode: str,
    crit_pct: int,
    palette: dict,
    ss: float,
) -> None:
    pct_right_x = (ox_dip + tile_w - 7.0) * ss
    if mode == "both":
        rows = (
            (12.5, item.session_pct, item.session_severity, round(11.0 * ss)),
            (27.5, item.weekly_pct, item.weekly_severity, round(11.0 * ss)),
        )
    elif mode == "session":
        rows = ((20.0, item.session_pct, item.session_severity, round(12.5 * ss)),)
    else:
        rows = ((20.0, item.weekly_pct, item.weekly_severity, round(12.5 * ss)),)

    for cy_dip, pct, sev, font_px in rows:
        col = _usage_color(pct, sev, crit_pct, palette, dim=item.dim, for_text=True)
        _draw_text(draw, pct_right_x, cy_dip * ss, fmt_pct(pct), col, font_px, anchor="rm")


def to_premultiplied_bgra(img: Image.Image) -> bytes:
    """UpdateLayeredWindow(AC_SRC_ALPHA)용 Premultiplied BGRA 바이트 버퍼 반환."""
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    return rgba.convert("RGBa").tobytes("raw", "BGRa")
