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

# Win32 상수
GA_ROOT = 2
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040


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
        self._retry_until = 0.0  # 429 쿨다운 종료 시각(워커/수동 새로고침 공유)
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

        self.bg = self.cfg.get("taskbar_bg", BG)
        self.root = tk.Tk()
        self.root.withdraw()   # 안 보이는 홀더. 실제 표시는 작업표시줄별 오버레이 창.

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="지금 새로고침", command=self._refresh_now)
        self.menu.add_command(label="설정 파일 열기", command=self._open_config)
        self.menu.add_separator()
        self.menu.add_command(label="종료", command=self._quit)

        self.panels = {}        # {작업표시줄 hwnd: (win, canvas)}
        self._panel_geom = {}   # {작업표시줄 hwnd: "x,y"} 중복 재배치 방지
        self._sync_panels()

        threading.Thread(target=self._worker, daemon=True).start()
        self._tick()
        self._reposition_loop()

    # ---- 작업표시줄 감지 & 패널 관리 (듀얼 모니터 지원) ----
    def _taskbar_hwnds(self):
        """config['monitor']에 따라 표시할 작업표시줄 hwnd 목록.
        Shell_TrayWnd=주 모니터, Shell_SecondaryTrayWnd=보조 모니터마다 1개."""
        mode = self.cfg.get("monitor", "all")
        primary = u32.FindWindowW("Shell_TrayWnd", None)
        secondaries = []
        prev = 0
        while True:
            h = u32.FindWindowExW(0, prev, "Shell_SecondaryTrayWnd", None)
            if not h:
                break
            secondaries.append(h)
            prev = h
        if mode == "primary":
            return [primary] if primary else []
        if mode == "secondary":
            return secondaries
        return ([primary] if primary else []) + secondaries   # all(기본)

    @staticmethod
    def _hwnd(win):
        win.update_idletasks()
        return u32.GetAncestor(win.winfo_id(), GA_ROOT)

    def _create_panel(self, tb):
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-toolwindow", True)
        except tk.TclError:
            pass
        win.config(bg=self.bg)
        canvas = tk.Canvas(win, width=W, height=H, bg=self.bg,
                           highlightthickness=0, bd=0)
        canvas.pack()
        for w in (win, canvas):
            w.bind("<Button-3>", self._on_menu)
        self.panels[tb] = (win, canvas)

    def _place_one(self, tb, win):
        """트레이 옆에 배치(가로/세로 대응 + rect 클램프).
        보조 모니터는 좌표가 음수라 geometry 대신 SetWindowPos 사용."""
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
        x = min(max(x, tbr.left), max(tbr.left, tbr.right - W))
        y = min(max(y, tbr.top), max(tbr.top, tbr.bottom - H))
        key = f"{x},{y}"
        if self._panel_geom.get(tb) != key:   # 위치가 바뀔 때만 적용
            u32.SetWindowPos(self._hwnd(win), 0, x, y, W, H,
                             SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self._panel_geom[tb] = key
        win.attributes("-topmost", True)

    def _sync_panels(self):
        """작업표시줄 목록과 패널을 동기화(모니터 연결/해제 대응) 후 재배치."""
        wanted = self._taskbar_hwnds()
        for tb in wanted:
            if tb not in self.panels:
                self._create_panel(tb)
        for tb in list(self.panels):
            if tb not in wanted:                 # 사라진 작업표시줄
                win, _ = self.panels.pop(tb)
                self._panel_geom.pop(tb, None)
                win.destroy()
        for tb, (win, _) in self.panels.items():
            self._place_one(tb, win)

    def _reposition_loop(self):
        if self._stop.is_set():
            return
        self._sync_panels()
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
                # 로컬 파일 값은 항상 표시. 아주 오래됐을 때만 흐리게(dim).
                self._set(s, source="desktop", stale=age >= desktop_cache.DIM_AFTER)
                if age < desktop_cache.STALE_AFTER:
                    self._stop.wait(check)     # 충분히 신선 → API 건드리지 않음
                    continue
            # 폴백: 데스크톱 캐시가 없거나(앱 미실행) 오래됨. 쿨다운/한도 준수.
            now = time.time()
            if now - last_fallback >= fallback_interval and now >= self._retry_until:
                s = api.get_status()
                if s.ok:
                    self._set(s, source="api")
                elif s.retry_after:            # 429: 쿨다운만 기록, 표시값은 유지
                    with self._lock:
                        self._retry_until = time.time() + s.retry_after
                # 실패해도 위에서 띄운 desktop 값을 회색으로 만들지 않는다
                last_fallback = now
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
            # 캐시가 오래됨 → API 폴백. 단 429 쿨다운 중이면 때리지 않는다
            # (재시도할수록 벌칙이 늘어남). 절전 복귀 직후가 대표적인 경우.
            left = self._retry_until - time.time()
            if left > 0:
                if cached is not None and self._good is None:
                    # 표시할 값이 아예 없으면 오래된 샘플이라도 흐리게 띄운다
                    self._set(cached[0], source="desktop")
                    with self._lock:
                        self._stale = True
                self._flash(f"대기중 {int(left // 60) + 1}분", 5)
                return
            s = api.get_status()
            self._set(s, source="api")
            if s.ok:
                self._flash("갱신됨 ✓")
            elif s.retry_after:
                self._flash(f"한도 초과 · {s.retry_after // 60 + 1}분 후 재시도", 6)
            else:
                self._flash(f"실패: {s.error}", 6)
        threading.Thread(target=run, daemon=True).start()

    def _set(self, s, source="api", stale=False):
        with self._lock:
            if s.ok:
                self._good = s
                self._stale = stale
                self._err = None
                self._source = source
                if source == "api":   # 데스크톱 캐시는 이미 디스크에 있으니 재저장 불필요
                    config.save_cache({"ts": time.time(),
                                       "data": api.status_to_dict(s)})
            else:
                self._stale = True   # 마지막 성공값(_good)은 그대로 유지
                self._err = s.error
                if s.retry_after:    # 429: 서버가 준 대기 시간을 전역으로 지킨다
                    self._retry_until = time.time() + s.retry_after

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

    def _row(self, c, cy, label, pct, severity, dim=False):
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
        for _win, canvas in self.panels.values():
            self._render(canvas, s, stale, err, flash)
        if not self._stop.is_set():
            self.root.after(1000, self._tick)

    def _render(self, c, s, stale, err, flash):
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
            self._row(c, ROW_Y[0], "Claude 5h", s.session.percent,
                      s.session.severity, dim=stale)
            self._row(c, ROW_Y[1], "Claude 7d", s.weekly.percent,
                      s.weekly.severity, dim=stale)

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
