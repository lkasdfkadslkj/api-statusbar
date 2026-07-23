"""widget.py - Claude 사용량 데스크톱 위젯 (Windows)

트레이 아이콘 대신, 항상 위에 떠 있는 작은 창에
  C5h  [====      ]  81%
  C7d  [==        ]  45%
형태로 5시간/주간 사용률을 막대바 + % 로 표시한다.

데이터 소스는 /usage 와 동일한 Anthropic OAuth usage 엔드포인트(usage_api.py).
Tkinter(표준 라이브러리)만 사용 → 추가 설치 불필요.

실행:  python widget.py
빌드:  pyinstaller --onefile --noconsole --name ClaudeUsageWidget widget.py
조작:  좌클릭 드래그 = 이동 / 우클릭 = 메뉴(새로고침·위치잠금·종료)
"""
from __future__ import annotations

import threading
import tkinter as tk
from datetime import datetime, timezone

import config
import usage_api as api

# Windows 고해상도(DPI) 선명하게
try:
    from ctypes import windll
    windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# 색상
BG = "#1e2128"
TRACK = "#3a3f4b"
TEXT = "#c8ccd4"
SUBTEXT = "#8b90a0"
GREEN = "#3c9a5a"
ORANGE = "#d28c28"
RED = "#c83c3c"
GREY = "#6a6f7b"

# 레이아웃
W, H = 228, 62
PAD = 10
LABEL_X = PAD
BAR_X0 = 84
BAR_X1 = W - 46
PCT_X = W - PAD
ROW_Y = (22, 44)
BAR_H = 8


class Widget:
    def __init__(self):
        self.cfg = config.load()
        self._status = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._drag = (0, 0)

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", bool(self.cfg.get("always_on_top", True)))
        try:
            self.root.attributes("-alpha", float(self.cfg.get("opacity", 0.92)))
        except tk.TclError:
            pass
        self.root.geometry(f"{W}x{H}+{self.cfg['widget_x']}+{self.cfg['widget_y']}")
        self.root.configure(bg=BG)

        self.canvas = tk.Canvas(self.root, width=W, height=H, bg=BG,
                                highlightthickness=0, bd=0)
        self.canvas.pack()

        # 조작 바인딩
        for w in (self.root, self.canvas):
            w.bind("<Button-1>", self._on_press)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._on_release)
            w.bind("<Button-3>", self._on_menu)

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="지금 새로고침", command=self._refresh_now)
        self.menu.add_command(label="설정 파일 열기", command=self._open_config)
        self.menu.add_separator()
        self.menu.add_command(label="종료", command=self._quit)

        self._tip = None  # 툴팁 창
        self.canvas.bind("<Enter>", self._show_tip)
        self.canvas.bind("<Leave>", self._hide_tip)

        threading.Thread(target=self._worker, daemon=True).start()
        self._tick()

    # ---- 데이터 ----
    def _worker(self):
        while not self._stop.is_set():
            s = api.get_status()
            with self._lock:
                self._status = s
            self._stop.wait(self.cfg["poll_seconds"])

    def _refresh_now(self):
        threading.Thread(target=lambda: self._set(api.get_status()), daemon=True).start()

    def _set(self, s):
        with self._lock:
            self._status = s

    # ---- 렌더 ----
    @staticmethod
    def _color(pct, severity, crit):
        if pct is None:
            return GREY
        if pct >= crit or severity in ("severe", "critical", "exceeded"):
            return RED
        if severity == "warning" or pct >= 75:
            return ORANGE
        return GREEN

    def _bar(self, y, label, pct, severity):
        c = self.canvas
        c.create_text(LABEL_X, y, text=label, anchor="w",
                      fill=TEXT, font=("Segoe UI", 9, "bold"))
        # 트랙
        c.create_rectangle(BAR_X0, y - BAR_H // 2, BAR_X1, y + BAR_H // 2,
                           fill=TRACK, outline="")
        # 채움
        frac = 0 if pct is None else max(0, min(pct, 100)) / 100
        if frac > 0:
            xf = BAR_X0 + (BAR_X1 - BAR_X0) * frac
            c.create_rectangle(BAR_X0, y - BAR_H // 2, xf, y + BAR_H // 2,
                               fill=self._color(pct, severity, self.cfg["crit_pct"]),
                               outline="")
        # 퍼센트
        txt = "--" if pct is None else (f"{pct}%" if pct < 100 else "MAX")
        c.create_text(PCT_X, y, text=txt, anchor="e",
                      fill=TEXT, font=("Segoe UI", 9, "bold"))

    def _tick(self):
        with self._lock:
            s = self._status
        c = self.canvas
        c.delete("all")
        if s is None:
            c.create_text(W // 2, H // 2, text="로딩중…", fill=SUBTEXT,
                          font=("Segoe UI", 9))
        elif not s.ok:
            c.create_text(W // 2, H // 2 - 8, text="오류", fill=RED,
                          font=("Segoe UI", 9, "bold"))
            c.create_text(W // 2, H // 2 + 8, text=(s.error or "")[:26],
                          fill=SUBTEXT, font=("Segoe UI", 8))
        else:
            self._bar(ROW_Y[0], "Claude 5h", s.session.percent, s.session.severity)
            self._bar(ROW_Y[1], "Claude 7d", s.weekly.percent, s.weekly.severity)
        if not self._stop.is_set():
            self.root.after(1000, self._tick)

    # ---- 툴팁(리셋/크레딧) ----
    def _tip_text(self):
        with self._lock:
            s = self._status
        if not s or not s.ok:
            return None
        return (f"5시간: {s.session.percent}%  ·  리셋 {_reset(s.session.resets_at)}\n"
                f"주간:  {s.weekly.percent}%  ·  리셋 {_reset(s.weekly.resets_at)}\n"
                f"크레딧: ${s.credit_used:.2f} / ${s.credit_limit:.0f}")

    def _show_tip(self, _e):
        txt = self._tip_text()
        if not txt:
            return
        self._hide_tip()
        self._tip = tk.Toplevel(self.root)
        self._tip.overrideredirect(True)
        self._tip.attributes("-topmost", True)
        self._tip.configure(bg="#000000")
        x = self.root.winfo_x()
        y = self.root.winfo_y() + H + 4
        self._tip.geometry(f"+{x}+{y}")
        tk.Label(self._tip, text=txt, justify="left", bg="#2a2e37", fg=TEXT,
                 font=("Segoe UI", 8), padx=8, pady=6).pack()

    def _hide_tip(self, _e=None):
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None

    # ---- 조작 ----
    def _on_press(self, e):
        self._drag = (e.x, e.y)

    def _on_drag(self, e):
        x = self.root.winfo_x() + e.x - self._drag[0]
        y = self.root.winfo_y() + e.y - self._drag[1]
        self.root.geometry(f"+{x}+{y}")

    def _on_release(self, _e):
        self.cfg["widget_x"] = self.root.winfo_x()
        self.cfg["widget_y"] = self.root.winfo_y()
        config.save(self.cfg)

    def _on_menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def _open_config(self):
        import os
        import subprocess
        p = config.ensure_file()
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["notepad.exe", str(p)])

    def _quit(self):
        self._stop.set()
        self._hide_tip()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def _reset(dt):
    if dt is None:
        return "-"
    mins = int((dt - datetime.now(timezone.utc)).total_seconds() // 60)
    if mins < 0:
        return "곧"
    h, m = divmod(mins, 60)
    when = dt.astimezone().strftime("%H:%M")
    return f"{h}h{m:02d}m 후 ({when})" if h else f"{m}m 후 ({when})"


if __name__ == "__main__":
    Widget().run()
