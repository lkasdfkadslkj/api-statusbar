"""flyout_menu.py - Windows 11 스타일 작업표시줄 상단 플라이아웃 팝업 & 호버 툴팁.

특징:
- 작업표시줄 패널 바로 위(상단 작업표시줄이면 아래)에 뜨는 테두리 없는 카드 팝업.
- Windows 11에서는 DWMWA_WINDOW_CORNER_PREFERENCE(DWMWCP_ROUND)로 OS 네이티브 둥근 모서리 적용.
- 모델 복수 선택 체크박스(Claude / Gemini / Codex)와 테마 세그먼트(자동 / 라이트 / 다크)는
  클릭해도 플라이아웃이 닫히지 않고 즉시 작업표시줄과 팝업 본문을 함께 갱신한다.
- 마지막 1개 남은 모델은 잠금 처리해 0개 선택을 방지한다.
"""
from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from ctypes import wintypes
from typing import Any, Callable

import config
import taskbar_placement
import win_theme

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
GA_ROOT = 2

SERVICE_LABELS = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex"}
THEME_LABELS = (("auto", "자동"), ("light", "라이트"), ("dark", "다크"))

_FONT_FAMILY = "Malgun Gothic" if sys.platform == "win32" else "Helvetica"


def _apply_win11_dwm(win: tk.Toplevel, dark: bool) -> None:
    """Windows 11 둥근 모서리 그림자 및 다크 프레임 속성 적용 (Win10에서는 안전 무시)."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        u32 = ctypes.windll.user32
        u32.GetAncestor.restype = wintypes.HWND
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        hwnd = u32.GetAncestor(win.winfo_id(), GA_ROOT)
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        dwm.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
        ]
        corner = ctypes.c_int(DWMWCP_ROUND)
        dwm.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner), ctypes.sizeof(corner)
        )
        dark_val = ctypes.c_int(1 if dark else 0)
        dwm.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
        )
    except Exception:
        pass


class HoverTooltip:
    """작업표시줄 오버레이 호버 시 표시되는 간결한 요약 툴팁."""

    def __init__(self, root: tk.Tk) -> None:
        self._root = root
        self._win: tk.Toplevel | None = None
        self.owner_hwnd: int | None = None

    def show(
        self,
        text: str,
        anchor_rect: taskbar_placement.Rect,
        tb_info: taskbar_placement.TaskbarInfo,
        theme_mode: str,
    ) -> None:
        self.hide()
        if not text:
            return
        resolved = win_theme.resolve_theme(theme_mode)
        pal = win_theme.PALETTES[resolved]

        win = tk.Toplevel(self._root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-toolwindow", True)
        except tk.TclError:
            pass
        win.configure(bg=pal["ui_border"])

        inner = tk.Frame(win, bg=pal["ui_card"], padx=11, pady=8)
        inner.pack(padx=1, pady=1)

        lbl = tk.Label(
            inner,
            text=text,
            justify="left",
            anchor="w",
            bg=pal["ui_card"],
            fg=pal["ui_fg"],
            font=(_FONT_FAMILY, 9),
        )
        lbl.pack()

        win.update_idletasks()
        pw = win.winfo_reqwidth()
        ph = win.winfo_reqheight()
        x, y = taskbar_placement.compute_flyout_position(
            anchor_rect, tb_info.rect, tb_info.work_rect, pw, ph, gap=6
        )
        win.geometry(f"{pw}x{ph}+{x}+{y}")
        win.deiconify()
        _apply_win11_dwm(win, resolved == "dark")
        self._win = win
        self.owner_hwnd = tb_info.hwnd

    def hide(self) -> None:
        self.owner_hwnd = None
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None


class FlyoutMenu:
    """작업표시줄 상단에 열리는 Windows 11 스타일 플라이아웃 팝업."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        get_snapshot: Callable[[], dict[str, Any]],
        on_toggle_service: Callable[[str, bool], None],
        on_set_theme: Callable[[str], None],
        on_refresh: Callable[[], None],
        on_open_settings: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._root = root
        self._get_snapshot = get_snapshot
        self._on_toggle_service = on_toggle_service
        self._on_set_theme = on_set_theme
        self._on_refresh = on_refresh
        self._on_open_settings = on_open_settings
        self._on_quit = on_quit

        self._win: tk.Toplevel | None = None
        self.owner_hwnd: int | None = None
        self._anchor_rect: taskbar_placement.Rect | None = None
        self._tb_info: taskbar_placement.TaskbarInfo | None = None
        self._focus_check_id = None
        self._suppress_focus_out = False

    @property
    def is_open(self) -> bool:
        return self._win is not None

    def toggle(
        self,
        anchor_rect: taskbar_placement.Rect,
        tb_info: taskbar_placement.TaskbarInfo,
    ) -> None:
        if self._win is not None:
            self.close()
            return
        self.open(anchor_rect, tb_info)

    def open(
        self,
        anchor_rect: taskbar_placement.Rect,
        tb_info: taskbar_placement.TaskbarInfo,
    ) -> None:
        self.close()
        self._anchor_rect = anchor_rect
        self._tb_info = tb_info
        self.owner_hwnd = tb_info.hwnd

        win = tk.Toplevel(self._root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-toolwindow", True)
        except tk.TclError:
            pass

        win.bind("<Escape>", lambda _e: self.close())
        win.bind("<FocusOut>", self._on_focus_out)
        self._win = win

        self.refresh_contents()
        win.deiconify()
        try:
            win.focus_force()
        except Exception:
            pass

    def close(self) -> None:
        self.owner_hwnd = None
        if self._focus_check_id is not None:
            try:
                self._root.after_cancel(self._focus_check_id)
            except Exception:
                pass
            self._focus_check_id = None
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None

    def _on_focus_out(self, _event=None) -> None:
        if self._suppress_focus_out or self._win is None:
            return
        if self._focus_check_id is not None:
            try:
                self._root.after_cancel(self._focus_check_id)
            except Exception:
                pass

        def _check():
            self._focus_check_id = None
            if self._win is None or self._suppress_focus_out:
                return
            try:
                focused = self._win.focus_get()
            except Exception:
                focused = None
            if focused is None:
                self.close()
                return
            try:
                if focused.winfo_toplevel() != self._win:
                    self.close()
            except Exception:
                self.close()

        self._focus_check_id = self._root.after(120, _check)

    def refresh_contents(self) -> None:
        """열려 있는 플라이아웃의 본문과 위치를 최신 상태에 맞춰 재구성한다."""
        win = self._win
        if win is None or self._anchor_rect is None or self._tb_info is None:
            return
        self._suppress_focus_out = True
        try:
            for child in win.winfo_children():
                child.destroy()

            snap = self._get_snapshot()
            theme_mode = snap.get("theme", "auto")
            resolved = win_theme.resolve_theme(theme_mode)
            pal = win_theme.PALETTES[resolved]
            selected: list[str] = list(snap.get("services") or ["claude"])
            sections: list[dict[str, Any]] = list(snap.get("sections") or [])

            win.configure(bg=pal["ui_border"])
            outer = tk.Frame(win, bg=pal["ui_bg"], padx=12, pady=12)
            outer.pack(padx=1, pady=1, fill="both", expand=True)

            # 1. 사용량·플랜·갱신 상태 카드 영역
            if len(sections) == 1:
                self._build_single_card(outer, sections[0], pal)
            else:
                for idx, sec in enumerate(sections):
                    self._build_multi_card(outer, sec, pal, top_pad=0 if idx == 0 else 6)

            self._divider(outer, pal)

            # 2. 인라인 모델 복수 선택 섹션 (클릭해도 닫히지 않음)
            tk.Label(
                outer,
                text="모델 선택",
                bg=pal["ui_bg"],
                fg=pal["ui_muted"],
                font=(_FONT_FAMILY, 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(0, 5))

            model_row = tk.Frame(outer, bg=pal["ui_bg"])
            model_row.pack(fill="x")
            for idx, svc in enumerate(config.SERVICES):
                checked = svc in selected
                locked = checked and len(selected) <= 1
                self._build_model_chip(model_row, svc, checked, locked, pal, idx)

            self._divider(outer, pal)

            # 3. 테마 빠른 전환 바 (클릭해도 닫히지 않음)
            tk.Label(
                outer,
                text="테마",
                bg=pal["ui_bg"],
                fg=pal["ui_muted"],
                font=(_FONT_FAMILY, 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(0, 5))

            seg_frame = tk.Frame(outer, bg=pal["ui_seg_bg"], padx=2, pady=2)
            seg_frame.pack(fill="x")
            for idx, (mode_key, mode_label) in enumerate(THEME_LABELS):
                active = theme_mode == mode_key
                btn = tk.Label(
                    seg_frame,
                    text=mode_label,
                    bg=pal["ui_accent"] if active else pal["ui_seg_bg"],
                    fg=pal["ui_accent_fg"] if active else pal["ui_fg"],
                    font=(_FONT_FAMILY, 9, "bold" if active else "normal"),
                    padx=8,
                    pady=4,
                    cursor="hand2",
                )
                btn.grid(row=0, column=idx, sticky="ew", padx=1)
                seg_frame.grid_columnconfigure(idx, weight=1)
                btn.bind("<Button-1>", lambda _e, m=mode_key: self._handle_theme(m))

            self._divider(outer, pal)

            # 4. 하단 액션 항목
            self._action_row(outer, "지금 새로고침", pal, self._handle_refresh)
            self._action_row(outer, "설정…", pal, self._handle_settings)
            self._action_row(outer, "종료", pal, self._handle_quit, danger=True)

            win.update_idletasks()
            pw = max(296, win.winfo_reqwidth())
            ph = win.winfo_reqheight()
            x, y = taskbar_placement.compute_flyout_position(
                self._anchor_rect, self._tb_info.rect, self._tb_info.work_rect, pw, ph, gap=8
            )
            win.geometry(f"{pw}x{ph}+{x}+{y}")
            _apply_win11_dwm(win, resolved == "dark")
        finally:
            self._suppress_focus_out = False

    def _build_single_card(self, parent: tk.Frame, sec: dict[str, Any], pal: dict) -> None:
        card = tk.Frame(
            parent,
            bg=pal["ui_card"],
            highlightbackground=pal["ui_border"],
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        card.pack(fill="x")
        for line in (sec.get("session_text"), sec.get("weekly_text")):
            if line:
                tk.Label(
                    card,
                    text=line,
                    bg=pal["ui_card"],
                    fg=pal["ui_fg"],
                    font=(_FONT_FAMILY, 9, "bold"),
                    anchor="w",
                    justify="left",
                ).pack(fill="x", pady=1)

        if sec.get("plan_text"):
            tk.Label(
                card,
                text=sec["plan_text"],
                bg=pal["ui_card"],
                fg=pal["ui_muted"],
                font=(_FONT_FAMILY, 9),
                anchor="w",
            ).pack(fill="x", pady=(3, 1))

        if sec.get("update_text"):
            tk.Label(
                card,
                text=sec["update_text"],
                bg=pal["ui_card"],
                fg=pal["ui_muted"],
                font=(_FONT_FAMILY, 8),
                anchor="w",
                justify="left",
                wraplength=266,
            ).pack(fill="x", pady=(2, 0))

        if sec.get("error_text"):
            tk.Label(
                card,
                text=sec["error_text"],
                bg=pal["ui_card"],
                fg=pal["ui_danger"],
                font=(_FONT_FAMILY, 8),
                anchor="w",
                justify="left",
                wraplength=266,
            ).pack(fill="x", pady=(2, 0))

    def _build_multi_card(
        self, parent: tk.Frame, sec: dict[str, Any], pal: dict, *, top_pad: int
    ) -> None:
        card = tk.Frame(
            parent,
            bg=pal["ui_card"],
            highlightbackground=pal["ui_border"],
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        card.pack(fill="x", pady=(top_pad, 0))
        tk.Label(
            card,
            text=sec.get("header_text") or SERVICE_LABELS.get(sec.get("service", ""), ""),
            bg=pal["ui_card"],
            fg=pal["ui_fg"],
            font=(_FONT_FAMILY, 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 2))

        for line in (sec.get("session_text"), sec.get("weekly_text")):
            if line:
                tk.Label(
                    card,
                    text=line,
                    bg=pal["ui_card"],
                    fg=pal["ui_fg"],
                    font=(_FONT_FAMILY, 9),
                    anchor="w",
                ).pack(fill="x", pady=1)

        if sec.get("update_text"):
            tk.Label(
                card,
                text=sec["update_text"],
                bg=pal["ui_card"],
                fg=pal["ui_muted"],
                font=(_FONT_FAMILY, 8),
                anchor="w",
                justify="left",
                wraplength=266,
            ).pack(fill="x", pady=(2, 0))

        if sec.get("error_text"):
            tk.Label(
                card,
                text=sec["error_text"],
                bg=pal["ui_card"],
                fg=pal["ui_danger"],
                font=(_FONT_FAMILY, 8),
                anchor="w",
                justify="left",
                wraplength=266,
            ).pack(fill="x", pady=(2, 0))

    def _build_model_chip(
        self,
        parent: tk.Frame,
        svc: str,
        checked: bool,
        locked: bool,
        pal: dict,
        col: int,
    ) -> None:
        mark = "☑" if checked else "☐"
        text = f"{mark} {SERVICE_LABELS[svc]}"
        bg = pal["ui_card_hover"] if checked else pal["ui_card"]
        fg = pal["ui_muted"] if locked else (pal["ui_fg"] if checked else pal["ui_muted"])
        border = pal["ui_accent"] if checked else pal["ui_border"]

        chip = tk.Label(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            font=(_FONT_FAMILY, 9, "bold" if checked else "normal"),
            highlightbackground=border,
            highlightthickness=1,
            padx=6,
            pady=5,
            cursor="arrow" if locked else "hand2",
        )
        chip.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 4, 0))
        parent.grid_columnconfigure(col, weight=1)
        if not locked:
            chip.bind("<Button-1>", lambda _e, s=svc, c=checked: self._handle_toggle_model(s, not c))

    def _divider(self, parent: tk.Frame, pal: dict) -> None:
        tk.Frame(parent, bg=pal["ui_border"], height=1).pack(fill="x", pady=8)

    def _action_row(
        self,
        parent: tk.Frame,
        label: str,
        pal: dict,
        callback: Callable[[], None],
        *,
        danger: bool = False,
    ) -> None:
        fg = pal["ui_danger"] if danger else pal["ui_fg"]
        row = tk.Label(
            parent,
            text=label,
            bg=pal["ui_bg"],
            fg=fg,
            font=(_FONT_FAMILY, 9),
            anchor="w",
            padx=8,
            pady=5,
            cursor="hand2",
        )
        row.pack(fill="x")
        row.bind("<Enter>", lambda _e: row.configure(bg=pal["ui_card_hover"]))
        row.bind("<Leave>", lambda _e: row.configure(bg=pal["ui_bg"]))
        row.bind("<Button-1>", lambda _e: callback())

    def _handle_toggle_model(self, svc: str, enabled: bool) -> None:
        self._on_toggle_service(svc, enabled)
        self.refresh_contents()
        if self._win is not None:
            try:
                self._win.focus_force()
            except Exception:
                pass

    def _handle_theme(self, mode: str) -> None:
        self._on_set_theme(mode)
        self.refresh_contents()
        if self._win is not None:
            try:
                self._win.focus_force()
            except Exception:
                pass

    def _handle_refresh(self) -> None:
        self.close()
        self._on_refresh()

    def _handle_settings(self) -> None:
        self.close()
        self._on_open_settings()

    def _handle_quit(self) -> None:
        self.close()
        self._on_quit()
