"""taskbar.py - Claude 사용량을 작업표시줄 위에 얹어 표시 (Windows 11).

Win11은 작업표시줄 툴바(Deskband) API가 없고, 커스텀 창을 작업표시줄의 자식으로
SetParent 하는 방식은 tkinter에서 불안정하다. 그래서 여기서는 더 견고한 방법을 쓴다:

  내 소유의 topmost 오버레이 창을 작업표시줄의 빈 영역(시계 왼쪽)에 정확히 겹쳐 얹는다.
  작업표시줄 위치/크기를 주기적으로 추적해 항상 그 자리에 붙어 있게 한다.

  … Claude 5h [==== ] 81%   Claude 7d [== ] 45%   [트레이 시계]

데이터 소스: Claude 데스크톱 앱이 5분마다 남기는 로컬 usage 캐시(desktop_cache) 우선,
없거나 오래되면(앱 꺼짐) /usage 엔드포인트(usage_api)로 폴백.

실행:  python taskbar.py
빌드:  pyinstaller --onefile --noconsole --name ClaudeTaskbar taskbar.py
"""
from __future__ import annotations

import ctypes
import threading
import time
import tkinter as tk
from ctypes import wintypes

import config
import desktop_cache
import usage_api as api

u32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# --- 색 (Win11 다크 작업표시줄 기준) ---
BG = "#1f2023"          # 작업표시줄과 비슷한 다크 (config 로 변경 가능)
TEXT = "#e6e8ee"
TRACK = "#565b68"
GREEN = "#4bb56a"
ORANGE = "#e39a2e"
RED = "#e04b4a"
GREY = "#8b90a0"

# --- 세로 2줄 레이아웃 (px): 5h 위, 7d 아래 ---
FONT = ("Segoe UI", 8, "bold")
LBLW = 52       # "Claude 5h" 라벨 폭
GAP1 = 6
BARW = 42
BARH = 7
GAP2 = 6
PCTW = 30
PADX = 10
W = PADX * 2 + LBLW + GAP1 + BARW + GAP2 + PCTW
H = 40
ROW_Y = (13, 29)   # 두 줄의 세로 중심
MARGIN_RIGHT = 12


def _rect(hwnd):
    r = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r


class TaskbarBar:
    def __init__(self):
        self.cfg = config.load()
        self._good = None       # 마지막 성공 Status
        self._stale = False     # 최근 조회 실패(만료/429/네트워크) 여부
        self._err = None        # 마지막 실패 메시지
        self._flash_text = None  # 일시 표시 메시지(보정 결과 등)
        self._flash_until = 0.0
        self._source = "api"     # 마지막 값의 출처: desktop | api
        self._last_geom = None   # 마지막 적용한 창 위치(중복 재배치 방지)
        # 지난 실행의 마지막 값을 디스크에서 복원(재시작·벌칙 중에도 값 표시)
        cached = config.load_cache()
        if cached and cached.get("data"):
            try:
                self._good = api.status_from_dict(cached["data"])
                self._stale = True
            except (KeyError, TypeError):
                pass
        self._lock = threading.Lock()
        self._stop = threading.Event()

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-toolwindow", True)  # alt-tab/작업표시줄 버튼 제외
        except tk.TclError:
            pass
        bg = self.cfg.get("taskbar_bg", BG)
        self.root.config(bg=bg)
        self.canvas = tk.Canvas(self.root, width=W, height=H, bg=bg,
                                highlightthickness=0, bd=0)
        self.canvas.pack()

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="지금 새로고침", command=self._refresh_now)
        self.menu.add_command(label="설정 파일 열기", command=self._open_config)
        self.menu.add_separator()
        self.menu.add_command(label="종료", command=self._quit)
        for w in (self.root, self.canvas):
            w.bind("<Button-3>", self._on_menu)

        self._place()
        threading.Thread(target=self._worker, daemon=True).start()
        self._tick()
        self._reposition_loop()

    # ---- 위치: 작업표시줄 트레이 옆에 겹치기 (가로/세로 방향 모두 대응) ----
    def _place(self):
        tb = u32.FindWindowW("Shell_TrayWnd", None)
        if not tb:
            return
        tbr = _rect(tb)
        tbw, tbh = tbr.right - tbr.left, tbr.bottom - tbr.top
        tray = u32.FindWindowExW(tb, 0, "TrayNotifyWnd", None)
        trr = _rect(tray) if tray else None
        if tbw >= tbh:                      # 가로 작업표시줄(하단/상단): 트레이 왼쪽
            edge = trr.left if trr else tbr.right - 200
            x = edge - W - MARGIN_RIGHT
            y = tbr.top + (tbh - H) // 2
        else:                               # 세로 작업표시줄(좌/우): 트레이 위
            top = trr.top if trr else tbr.bottom - 200
            x = tbr.left + (tbw - W) // 2
            y = top - H - MARGIN_RIGHT
        x += int(self.cfg.get("taskbar_x_offset", 0))
        y += int(self.cfg.get("taskbar_y_offset", 0))
        # 작업표시줄 rect 안으로 클램프 → 다중모니터/좁은 바에서도 화면 밖으로 안 나감
        x = min(max(x, tbr.left), max(tbr.left, tbr.right - W))
        y = min(max(y, tbr.top), max(tbr.top, tbr.bottom - H))
        geom = f"{W}x{H}+{x}+{y}"
        if geom != self._last_geom:         # 위치가 바뀔 때만 geometry 적용(불필요한 재배치 방지)
            self.root.geometry(geom)
            self._last_geom = geom
        self.root.attributes("-topmost", True)

    def _reposition_loop(self):
        if self._stop.is_set():
            return
        self._place()
        self.root.after(5000, self._reposition_loop)  # 작업표시줄은 거의 안 움직임

    # ---- 데이터 ----
    # 1순위: Claude 데스크톱 앱이 이미 5분마다 남기는 로컬 캐시(API 호출 0회).
    # 캐시가 없거나 오래됐으면(데스크톱 앱 꺼짐) /usage 엔드포인트로 폴백.
    def _worker(self):
        check = self.cfg.get("desktop_cache_check", 20)
        fallback_interval = self.cfg.get("poll_seconds", 900)
        last_fallback = 0.0
        while not self._stop.is_set():
            cached = desktop_cache.read_latest()
            if cached is not None:
                s, age = cached
                if age < desktop_cache.STALE_AFTER:
                    self._set(s, source="desktop")
                    self._stop.wait(check)
                    continue
            # 폴백: 데스크톱 앱 캐시가 없거나 오래됨
            now = time.time()
            if now - last_fallback >= fallback_interval:
                s = api.get_status()
                self._set(s, source="api")
                last_fallback = now
                if not s.ok and s.retry_after:
                    last_fallback = now + s.retry_after - fallback_interval + 5
            self._stop.wait(check)

    def _flash(self, text, secs=4):
        with self._lock:
            self._flash_text = text
            self._flash_until = time.time() + secs

    def _refresh_now(self):
        self._flash("새로고침…", 10)
        def run():
            cached = desktop_cache.read_latest()
            if cached is not None and cached[1] < desktop_cache.STALE_AFTER:
                s, _ = cached
                self._set(s, source="desktop")
                self._flash("갱신됨 ✓ (데스크톱 캐시)")
                return
            s = api.get_status()
            self._set(s, source="api")
            self._flash("갱신됨 ✓" if s.ok else f"실패: {s.error}")
        threading.Thread(target=run, daemon=True).start()

    def _set(self, s, source="api"):
        with self._lock:
            if s.ok:
                self._good = s
                self._stale = False
                self._err = None
                self._source = source
                if source == "api":   # 데스크톱 캐시는 이미 디스크에 있으니 재저장 불필요
                    config.save_cache({"ts": time.time(),
                                       "data": api.status_to_dict(s)})
            else:
                self._stale = True   # 마지막 성공값(_good)은 그대로 유지
                self._err = s.error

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

    def _row(self, cy, label, pct, severity, dim=False):
        c = self.canvas
        ox = PADX
        txt_col = GREY if dim else TEXT
        c.create_text(ox, cy, text=label, anchor="w", fill=txt_col, font=FONT)
        bx0 = ox + LBLW + GAP1
        bx1 = bx0 + BARW
        c.create_rectangle(bx0, cy - BARH // 2, bx1, cy + BARH // 2,
                           fill=TRACK, outline="")
        frac = 0 if pct is None else max(0, min(pct, 100)) / 100
        if frac > 0:
            fill = GREY if dim else self._color(pct, severity, self.cfg["crit_pct"])
            c.create_rectangle(bx0, cy - BARH // 2, bx0 + BARW * frac,
                               cy + BARH // 2, fill=fill, outline="")
        txt = "--" if pct is None else (f"{pct}%" if pct < 100 else "MAX")
        c.create_text(bx1 + GAP2 + PCTW, cy, text=txt, anchor="e",
                      fill=txt_col, font=FONT)

    def _tick(self):
        with self._lock:
            s = self._good
            stale = self._stale
            err = self._err
            flash = self._flash_text if time.time() < self._flash_until else None
        c = self.canvas
        c.delete("all")
        if flash:
            c.create_text(W // 2, H // 2, text=flash, fill=TEXT, font=FONT)
        elif s is None:
            # 아직 첫 성공 없음. 에러 종류별 안내.
            if not stale:
                msg = "로딩중…"
            elif err and "만료" in err:
                msg = "재로그인 필요"
            elif err and "429" in err:
                msg = "잠시 대기중…"
            else:
                msg = "연결 대기중…"
            c.create_text(W // 2, H // 2, text=msg, fill=GREY, font=FONT)
        else:
            # 마지막 성공값 표시. 실패 중이면 흐리게(dim).
            self._row(ROW_Y[0], "Claude 5h", s.session.percent,
                      s.session.severity, dim=stale)
            self._row(ROW_Y[1], "Claude 7d", s.weekly.percent,
                      s.weekly.severity, dim=stale)
        if not self._stop.is_set():
            self.root.after(1000, self._tick)

    # ---- 메뉴/조작 ----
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
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    TaskbarBar().run()
