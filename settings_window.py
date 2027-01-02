"""settings_window.py - Windows 통합 설정 GUI 창 (Tkinter / ttk).

표시 항목(5h+7d / 5h만 / 7d만), 위젯 스타일(막대바 / 컴팩트), 표시 모니터,
X/Y 위치 오프셋, 위험 % 임계값, Windows 로그인 시 자동 실행(레지스트리),
갱신 주기 3종을 하나의 창에서 제어하며, JSON 수동 커스텀 주기 값을 보존한다.
"""
from __future__ import annotations

import os
import sys
import tkinter as tk
from tkinter import ttk
from typing import Callable

import config
import startup_win
import taskbar_render
import win_theme

DISPLAY_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("both", "5시간 + 주간"),
    ("session", "5시간만"),
    ("weekly", "주간만"),
)

BAR_STYLE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("bar", "막대바형 (아이콘 + 게이지 + %)"),
    ("compact", "컴팩트형 (아이콘 + %)"),
)

MONITOR_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "모든 모니터"),
    ("primary", "주 모니터만"),
    ("secondary", "보조 모니터만"),
)

_FONT_FAMILY = "Malgun Gothic" if sys.platform == "win32" else "Helvetica"


def format_duration(seconds: int) -> str:
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{seconds // 3600}시간"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60}분"
    return f"{seconds}초"


def build_popup_choices(
    presets: tuple[tuple[int, str], ...], current_value: int
) -> list[tuple[int, str]]:
    """프리셋 목록에 현재 설정값이 없으면 '(사용자 지정)' 항목을 동적으로 포함해 손실을 막는다."""
    choices = list(presets)
    preset_values = {v for v, _ in choices}
    if current_value not in preset_values:
        choices.append((current_value, f"{format_duration(current_value)} (사용자 지정)"))
        choices.sort(key=lambda item: item[0])
    return choices


def apply_gui_changes(
    base_cfg: dict,
    *,
    display_mode: str,
    bar_style: str,
    monitor: str,
    taskbar_x_offset: int,
    taskbar_y_offset: int,
    crit_pct: int,
    desktop_cache_check: int,
    gemini_poll_seconds: int,
    poll_seconds: int,
) -> dict:
    """service, services, theme 및 숨겨진 호환 키는 보존한 채 설정 창 항목만 반영한다."""
    merged = dict(base_cfg)
    merged["display_mode"] = display_mode
    merged["bar_style"] = bar_style
    merged["monitor"] = monitor
    merged["taskbar_x_offset"] = taskbar_x_offset
    merged["taskbar_y_offset"] = taskbar_y_offset
    merged["crit_pct"] = crit_pct
    merged["desktop_cache_check"] = desktop_cache_check
    merged["gemini_poll_seconds"] = gemini_poll_seconds
    merged["poll_seconds"] = poll_seconds
    return config.normalize(merged)


def _safe_int(raw: str, default: int) -> int:
    try:
        return int(raw.strip())
    except (ValueError, AttributeError):
        return default


def _configure_combobox_style(win: tk.Misc, pal: dict) -> ttk.Style:
    """clam 테마 readonly Combobox 및 드롭다운 Listbox에 다크/라이트 팔레트를 반영한다."""
    style = ttk.Style(win)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(
        "Settings.TCombobox",
        fieldbackground=pal["ui_input_bg"],
        background=pal["ui_card"],
        foreground=pal["ui_fg"],
        bordercolor=pal["ui_border"],
        arrowcolor=pal["ui_fg"],
    )
    style.map(
        "Settings.TCombobox",
        fieldbackground=[("readonly", pal["ui_input_bg"]), ("disabled", pal["ui_bg"])],
        foreground=[("readonly", pal["ui_fg"]), ("disabled", pal["ui_muted"])],
        selectbackground=[("readonly", pal["ui_input_bg"])],
        selectforeground=[("readonly", pal["ui_fg"])],
        background=[("readonly", pal["ui_card"]), ("active", pal["ui_card_hover"])],
    )
    win.option_add("*TCombobox*Listbox.background", pal["ui_input_bg"])
    win.option_add("*TCombobox*Listbox.foreground", pal["ui_fg"])
    win.option_add("*TCombobox*Listbox.selectBackground", pal["ui_accent"])
    win.option_add("*TCombobox*Listbox.selectForeground", pal["ui_accent_fg"])
    return style


class SettingsWindow:
    """LLMUsage Windows 통합 설정 창."""

    def __init__(self, root: tk.Tk) -> None:
        self._root = root
        self._win: tk.Toplevel | None = None
        self._on_saved: Callable[[], None] | None = None
        self._on_open_json: Callable[[], None] | None = None

        self._cache_choices: list[tuple[int, str]] = []
        self._gemini_choices: list[tuple[int, str]] = []
        self._claude_choices: list[tuple[int, str]] = []

    def show(
        self,
        *,
        on_saved: Callable[[], None] | None = None,
        on_open_json: Callable[[], None] | None = None,
    ) -> None:
        self._on_saved = on_saved
        self._on_open_json = on_open_json

        if self._win is not None and self._win.winfo_exists():
            self._win.lift()
            self._win.focus_force()
            return

        cfg = config.load()
        autostart = startup_win.is_enabled()
        resolved = win_theme.resolve_theme(cfg.get("theme", "auto"))
        pal = win_theme.PALETTES[resolved]

        win = tk.Toplevel(self._root)
        win.title("LLMUsage 설정")
        win.resizable(False, False)
        win.configure(bg=pal["ui_bg"])
        self._win = win

        ico = taskbar_render.asset_path("combined_icon.ico")
        if sys.platform == "win32" and os.path.isfile(ico):
            try:
                win.iconbitmap(ico)
            except Exception:
                pass

        self._display_var = tk.StringVar(master=win)
        self._style_var = tk.StringVar(master=win)
        self._monitor_var = tk.StringVar(master=win)
        self._x_var = tk.StringVar(master=win)
        self._y_var = tk.StringVar(master=win)
        self._crit_var = tk.StringVar(master=win)
        self._autostart_var = tk.BooleanVar(master=win)
        self._cache_var = tk.StringVar(master=win)
        self._gemini_var = tk.StringVar(master=win)
        self._claude_var = tk.StringVar(master=win)

        _configure_combobox_style(win, pal)

        body = tk.Frame(win, bg=pal["ui_bg"], padx=18, pady=14)
        body.pack(fill="both", expand=True)

        # ---- 카드 섹션 1: 표시 및 위치 ----
        tk.Label(
            body,
            text="표시 및 위치",
            bg=pal["ui_bg"],
            fg=pal["ui_fg"],
            font=(_FONT_FAMILY, 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        card1 = tk.Frame(
            body,
            bg=pal["ui_card"],
            highlightbackground=pal["ui_border"],
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        card1.pack(fill="x")

        # 표시 항목
        r = tk.Frame(card1, bg=pal["ui_card"])
        r.pack(fill="x", pady=3)
        tk.Label(r, text="표시 항목", width=15, anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        disp_box = tk.Frame(r, bg=pal["ui_card"])
        disp_box.pack(side="right")
        for key, label in DISPLAY_SEGMENTS:
            tk.Radiobutton(
                disp_box,
                text=label,
                variable=self._display_var,
                value=key,
                bg=pal["ui_card"],
                fg=pal["ui_fg"],
                selectcolor=pal["ui_input_bg"],
                activebackground=pal["ui_card"],
                activeforeground=pal["ui_fg"],
                font=(_FONT_FAMILY, 9),
            ).pack(side="left", padx=(6, 0))

        # 위젯 스타일
        r = tk.Frame(card1, bg=pal["ui_card"])
        r.pack(fill="x", pady=3)
        tk.Label(r, text="위젯 스타일", width=15, anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        style_box = tk.Frame(r, bg=pal["ui_card"])
        style_box.pack(side="right", fill="x")
        for key, label in BAR_STYLE_OPTIONS:
            tk.Radiobutton(
                style_box,
                text=label,
                variable=self._style_var,
                value=key,
                bg=pal["ui_card"],
                fg=pal["ui_fg"],
                selectcolor=pal["ui_input_bg"],
                activebackground=pal["ui_card"],
                activeforeground=pal["ui_fg"],
                font=(_FONT_FAMILY, 9),
                anchor="w",
            ).pack(anchor="w")

        # 표시 모니터
        r = tk.Frame(card1, bg=pal["ui_card"])
        r.pack(fill="x", pady=4)
        tk.Label(r, text="표시 모니터", width=15, anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        self._monitor_combo = ttk.Combobox(
            r,
            textvariable=self._monitor_var,
            values=[lbl for _, lbl in MONITOR_OPTIONS],
            state="readonly",
            width=22,
            style="Settings.TCombobox",
        )
        self._monitor_combo.pack(side="right")

        # 위치 오프셋 X / Y
        r = tk.Frame(card1, bg=pal["ui_card"])
        r.pack(fill="x", pady=4)
        tk.Label(r, text="위치 오프셋 (px)", width=15, anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        off_box = tk.Frame(r, bg=pal["ui_card"])
        off_box.pack(side="right")
        tk.Label(off_box, text="가로(X)", bg=pal["ui_card"], fg=pal["ui_muted"], font=(_FONT_FAMILY, 9)).pack(side="left")
        tk.Spinbox(
            off_box,
            from_=-4000,
            to=4000,
            width=7,
            textvariable=self._x_var,
            bg=pal["ui_input_bg"],
            fg=pal["ui_fg"],
            insertbackground=pal["ui_fg"],
            buttonbackground=pal["ui_card_hover"],
            relief="solid",
            bd=1,
        ).pack(side="left", padx=(4, 10))
        tk.Label(off_box, text="세로(Y)", bg=pal["ui_card"], fg=pal["ui_muted"], font=(_FONT_FAMILY, 9)).pack(side="left")
        tk.Spinbox(
            off_box,
            from_=-4000,
            to=4000,
            width=7,
            textvariable=self._y_var,
            bg=pal["ui_input_bg"],
            fg=pal["ui_fg"],
            insertbackground=pal["ui_fg"],
            buttonbackground=pal["ui_card_hover"],
            relief="solid",
            bd=1,
        ).pack(side="left", padx=(4, 0))

        # 위험 색상 임계값
        r = tk.Frame(card1, bg=pal["ui_card"])
        r.pack(fill="x", pady=4)
        tk.Label(r, text="위험 색상 임계값", width=15, anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        crit_box = tk.Frame(r, bg=pal["ui_card"])
        crit_box.pack(side="right")
        tk.Spinbox(
            crit_box,
            from_=50,
            to=100,
            width=6,
            textvariable=self._crit_var,
            bg=pal["ui_input_bg"],
            fg=pal["ui_fg"],
            insertbackground=pal["ui_fg"],
            buttonbackground=pal["ui_card_hover"],
            relief="solid",
            bd=1,
        ).pack(side="left")
        tk.Label(crit_box, text="% 이상 빨강", bg=pal["ui_card"], fg=pal["ui_muted"], font=(_FONT_FAMILY, 9)).pack(side="left", padx=(4, 0))

        tk.Frame(card1, bg=pal["ui_border"], height=1).pack(fill="x", pady=6)

        # Windows 로그인 시 자동 실행
        r = tk.Frame(card1, bg=pal["ui_card"])
        r.pack(fill="x", pady=2)
        tk.Checkbutton(
            r,
            text="Windows 로그인 시 자동 실행",
            variable=self._autostart_var,
            bg=pal["ui_card"],
            fg=pal["ui_fg"],
            selectcolor=pal["ui_input_bg"],
            activebackground=pal["ui_card"],
            activeforeground=pal["ui_fg"],
            font=(_FONT_FAMILY, 9, "bold"),
        ).pack(side="left")

        # ---- 카드 섹션 2: 갱신 주기 ----
        tk.Label(
            body,
            text="갱신 주기",
            bg=pal["ui_bg"],
            fg=pal["ui_fg"],
            font=(_FONT_FAMILY, 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(12, 6))

        card2 = tk.Frame(
            body,
            bg=pal["ui_card"],
            highlightbackground=pal["ui_border"],
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        card2.pack(fill="x")

        r = tk.Frame(card2, bg=pal["ui_card"])
        r.pack(fill="x", pady=3)
        tk.Label(r, text="로컬 캐시 확인 주기", anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        self._cache_combo = ttk.Combobox(r, textvariable=self._cache_var, state="readonly", width=22, style="Settings.TCombobox")
        self._cache_combo.pack(side="right")

        r = tk.Frame(card2, bg=pal["ui_card"])
        r.pack(fill="x", pady=3)
        tk.Label(r, text="Gemini 자동 조회 주기", anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        self._gemini_combo = ttk.Combobox(r, textvariable=self._gemini_var, state="readonly", width=22, style="Settings.TCombobox")
        self._gemini_combo.pack(side="right")

        r = tk.Frame(card2, bg=pal["ui_card"])
        r.pack(fill="x", pady=3)
        tk.Label(r, text="Claude API 폴백 주기", anchor="w", bg=pal["ui_card"], fg=pal["ui_fg"], font=(_FONT_FAMILY, 9)).pack(side="left")
        self._claude_combo = ttk.Combobox(r, textvariable=self._claude_var, state="readonly", width=22, style="Settings.TCombobox")
        self._claude_combo.pack(side="right")

        tk.Label(
            card2,
            text="로컬 캐시가 멈췄을 때만 API를 호출합니다. 429 제한 방지를 위해 15분 이상을 권장합니다.",
            bg=pal["ui_card"],
            fg=pal["ui_muted"],
            font=(_FONT_FAMILY, 8),
            anchor="w",
            justify="left",
            wraplength=400,
        ).pack(fill="x", pady=(6, 0))

        # ---- 하단 버튼 바 ----
        btn_bar = tk.Frame(body, bg=pal["ui_bg"])
        btn_bar.pack(fill="x", pady=(14, 0))

        self._make_btn(btn_bar, "기본값 복원", pal, self._on_restore_defaults).pack(side="left")
        self._make_btn(btn_bar, "JSON 파일 열기", pal, self._handle_open_json).pack(side="left", padx=(6, 0))
        self._make_btn(btn_bar, "저장", pal, self._handle_save, primary=True).pack(side="right")
        self._make_btn(btn_bar, "취소", pal, self._handle_cancel).pack(side="right", padx=(0, 6))

        win.bind("<Escape>", lambda _e: self._handle_cancel())
        win.bind("<Return>", lambda _e: self._handle_save())
        win.protocol("WM_DELETE_WINDOW", self._handle_cancel)

        self._populate(cfg, autostart)
        win.update_idletasks()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        ww = win.winfo_reqwidth()
        wh = win.winfo_reqheight()
        win.geometry(f"{ww}x{wh}+{(sw - ww) // 2}+{(sh - wh) // 2}")
        win.lift()
        win.focus_force()

    def _make_btn(
        self,
        parent: tk.Frame,
        text: str,
        pal: dict,
        cmd: Callable[[], None],
        *,
        primary: bool = False,
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=pal["ui_accent"] if primary else pal["ui_card"],
            fg=pal["ui_accent_fg"] if primary else pal["ui_fg"],
            activebackground=pal["ui_accent"] if primary else pal["ui_card_hover"],
            activeforeground=pal["ui_accent_fg"] if primary else pal["ui_fg"],
            relief="flat",
            highlightbackground=pal["ui_border"],
            highlightthickness=1,
            padx=12,
            pady=5,
            font=(_FONT_FAMILY, 9, "bold" if primary else "normal"),
            cursor="hand2",
        )

    def _fill_combo(
        self,
        combo: ttk.Combobox,
        var: tk.StringVar,
        presets: tuple[tuple[int, str], ...],
        current: int,
    ) -> list[tuple[int, str]]:
        choices = build_popup_choices(presets, current)
        combo["values"] = [lbl for _, lbl in choices]
        selected_label = next((lbl for v, lbl in choices if v == current), choices[0][1])
        var.set(selected_label)
        return choices

    def _populate(self, cfg: dict, autostart: bool) -> None:
        self._display_var.set(cfg.get("display_mode", config.DEFAULTS["display_mode"]))
        self._style_var.set(cfg.get("bar_style", config.DEFAULTS["bar_style"]))
        mon_key = cfg.get("monitor", config.DEFAULTS["monitor"])
        mon_label = next((lbl for k, lbl in MONITOR_OPTIONS if k == mon_key), MONITOR_OPTIONS[0][1])
        self._monitor_var.set(mon_label)
        self._x_var.set(str(cfg.get("taskbar_x_offset", 0)))
        self._y_var.set(str(cfg.get("taskbar_y_offset", 0)))
        self._crit_var.set(str(cfg.get("crit_pct", 95)))
        self._autostart_var.set(bool(autostart))

        self._cache_choices = self._fill_combo(
            self._cache_combo,
            self._cache_var,
            config.CACHE_CHECK_OPTIONS,
            int(cfg.get("desktop_cache_check", config.DEFAULTS["desktop_cache_check"])),
        )
        self._gemini_choices = self._fill_combo(
            self._gemini_combo,
            self._gemini_var,
            config.GEMINI_POLL_OPTIONS,
            int(cfg.get("gemini_poll_seconds", config.DEFAULTS["gemini_poll_seconds"])),
        )
        self._claude_choices = self._fill_combo(
            self._claude_combo,
            self._claude_var,
            config.CLAUDE_POLL_OPTIONS,
            int(cfg.get("poll_seconds", config.DEFAULTS["poll_seconds"])),
        )

    def _on_restore_defaults(self) -> None:
        self._populate(dict(config.GUI_DEFAULTS), False)

    def _handle_open_json(self) -> None:
        if self._on_open_json is not None:
            self._on_open_json()

    def _handle_cancel(self) -> None:
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None

    def _handle_save(self) -> None:
        mon_label = self._monitor_var.get()
        monitor = next((k for k, lbl in MONITOR_OPTIONS if lbl == mon_label), "all")

        cache_sec = next(
            (v for v, lbl in self._cache_choices if lbl == self._cache_var.get()),
            config.DEFAULTS["desktop_cache_check"],
        )
        gemini_sec = next(
            (v for v, lbl in self._gemini_choices if lbl == self._gemini_var.get()),
            config.DEFAULTS["gemini_poll_seconds"],
        )
        claude_sec = next(
            (v for v, lbl in self._claude_choices if lbl == self._claude_var.get()),
            config.DEFAULTS["poll_seconds"],
        )

        updated = apply_gui_changes(
            config.load(),
            display_mode=self._display_var.get(),
            bar_style=self._style_var.get(),
            monitor=monitor,
            taskbar_x_offset=_safe_int(self._x_var.get(), 0),
            taskbar_y_offset=_safe_int(self._y_var.get(), 0),
            crit_pct=_safe_int(self._crit_var.get(), 95),
            desktop_cache_check=cache_sec,
            gemini_poll_seconds=gemini_sec,
            poll_seconds=claude_sec,
        )
        config.save(updated)
        try:
            startup_win.set_enabled(bool(self._autostart_var.get()))
        except Exception:
            pass
        self._handle_cancel()
        if self._on_saved is not None:
            self._on_saved()
