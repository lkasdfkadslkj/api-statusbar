"""taskbar.py - Claude/Gemini/Codex 사용량을 작업표시줄 위에 표시 (Windows 11).

Win11은 작업표시줄 툴바(Deskband) API가 없고, 커스텀 창을 작업표시줄의 자식으로
SetParent 하는 방식은 tkinter에서 불안정하다. 그래서 여기서는 더 견고한 방법을 쓴다:

  내 소유의 topmost 오버레이 창을 작업표시줄의 빈 영역(시계 왼쪽)에 정확히 겹쳐 얹는다.
  작업표시줄 위치/크기를 주기적으로 추적해 항상 그 자리에 붙어 있게 한다.

  … Claude 5h [==== ] 81%   Claude 7d [== ] 45%   [트레이 시계]

데이터 소스: Claude 데스크톱 앱이 15분마다 남기는 로컬 usage 캐시(desktop_cache) 우선,
없거나 오래되면(앱 꺼짐) /usage 엔드포인트(usage_api)로 폴백.

실행:  python taskbar.py
빌드:  pyinstaller --onefile --noconsole --name LLMUsage taskbar.py
"""
from __future__ import annotations

import ctypes
import threading
import time
import tkinter as tk
from ctypes import wintypes
from datetime import datetime, timezone

import config
import codex_api
import desktop_cache
import gemini_api
import gemini_cache
import usage_api as api

u32 = ctypes.windll.user32

# ctypes 기본 반환형은 c_int(부호 있는 32비트)다. 64비트 Windows에서 HWND는
# 포인터이므로 값이 0x80000000 을 넘으면 음수로 잘려 엉뚱한 창을 가리킨다.
# (작업표시줄을 못 찾거나 위젯이 안 뜨는 산발적 증상의 원인) → 명시적으로 지정.
u32.FindWindowW.restype = wintypes.HWND
u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.FindWindowExW.restype = wintypes.HWND
u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND,
                              wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.GetAncestor.restype = wintypes.HWND
u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetWindowRect.restype = wintypes.BOOL
u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u32.SetWindowPos.restype = wintypes.BOOL
u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wintypes.UINT]


def _attach_default_desktop():
    """만약 프로세스가 별도 격리 데스크톱(예: IDE 샌드박스)에서 시작되었다면
    실제 작업표시줄이 있는 'Default' 대화형 데스크톱으로 전환한다."""
    try:
        hdesk = u32.OpenDesktopW("Default", 0, False, 0x01FF)
        if hdesk:
            u32.SetThreadDesktop(hdesk)
    except Exception:
        pass


_attach_default_desktop()


def _init_dpi():
    """모니터별 배율이 다른 듀얼 모니터에서 좌표가 어긋나지 않게 한다.

    per-monitor v2(가장 정확) → per-monitor → 시스템 DPI 순으로 시도.
    시스템 DPI 인식만 켜면 보조 모니터 배율이 다를 때 위치·크기가 틀어진다.
    """
    try:   # Win10 1703+ : per-monitor v2
        u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:   # Win8.1+ : PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per-monitor"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return "system"
    except Exception:
        return "none"


DPI_MODE = _init_dpi()

# --- 색 (Win11 다크 작업표시줄 기준) ---
BG = "#1f2023"          # 작업표시줄과 비슷한 다크 (config 로 변경 가능)
TEXT = "#e6e8ee"
TRACK = "#565b68"
GREEN = "#4bb56a"
ORANGE = "#e39a2e"
RED = "#e04b4a"
GREY = "#8b90a0"
SERVICES = ("claude", "gemini", "codex")
SERVICE_LABELS = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex"}

# --- 세로 2줄 레이아웃 (px): 5h 위, 7d 아래 ---
FONT = ("Segoe UI", 8, "bold")
LBLW = 54       # "Claude 5h" / "Gemini 5h" 라벨 폭 (~52-53px)
GAP1 = 6
BARW = 42
BARH = 7
GAP2 = 6
PCTW = 30
PADX = 10
W = PADX * 2 + LBLW + GAP1 + BARW + GAP2 + PCTW  # 158
H = 40
ROW_Y = (13, 29)   # 두 줄의 세로 중심
MARGIN_RIGHT = 12

# Win32 상수
ERROR_ALREADY_EXISTS = 183
GA_ROOT = 2
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040


def _rect(hwnd):
    r = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r


def _pos_int(v, default, lo=0, hi=None):
    """설정 파일에서 온 값을 정수로 안전하게 변환.

    사용자가 config.json 을 직접 편집하다 null/문자열/음수를 넣어도
    TypeError 로 죽지 않고 기본값 또는 허용 범위로 수렴하게 한다.
    """
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    if n < lo:
        return lo
    if hi is not None and n > hi:
        return hi
    return n


class TaskbarBar:
    def __init__(self, dev=False):
        self.is_dev = dev
        self.cfg = config.load()
        # config.json 을 손으로 편집하다 null/문자열이 들어가도 죽지 않게 정규화.
        self.cfg["crit_pct"] = _pos_int(self.cfg.get("crit_pct"), 95, lo=1, hi=100)
        self.cfg["taskbar_x_offset"] = _pos_int(
            self.cfg.get("taskbar_x_offset"), 0, lo=-4000, hi=4000)
        self.cfg["taskbar_y_offset"] = _pos_int(
            self.cfg.get("taskbar_y_offset"), 0, lo=-4000, hi=4000)
        self.dev_offset = -(W + 8) if self.is_dev else 0
        if self.cfg.get("monitor") not in ("all", "primary", "secondary"):
            self.cfg["monitor"] = "all"

        self._service = self.cfg.get("service", "claude")
        if self._service not in SERVICES:
            self._service = "claude"

        self._service_status = dict.fromkeys(SERVICES)
        self._service_sample_ts = dict.fromkeys(SERVICES, 0.0)
        self._codex_fetch_lock = threading.Lock()
        self._codex_next_fetch = 0.0
        self._gemini_next_fetch = 0.0
        self._gemini_retry_until = 0.0
        self._gemini_backoff = 10.0

        # 지난 실행의 Claude 캐시 복원
        cached = config.load_cache()
        if cached and cached.get("data"):
            try:
                c_s = api.status_from_dict(cached["data"])
                self._service_status["claude"] = c_s
                self._service_sample_ts["claude"] = cached.get("ts", 0.0)
            except (KeyError, TypeError):
                pass
        if self._service_status["claude"] is None:
            d_cached = desktop_cache.read_latest()
            if d_cached and d_cached[0].ok:
                self._service_status["claude"] = d_cached[0]
                self._service_sample_ts["claude"] = time.time() - d_cached[1]

        # 지난 실행의 Gemini 캐시 복원
        g_cached = gemini_cache.load_cache()
        if g_cached and g_cached[0].ok:
            self._service_status["gemini"] = g_cached[0]
            self._service_sample_ts["gemini"] = time.time() - g_cached[1]

        c_cached = codex_api.load_cache()
        if c_cached:
            self._service_status["codex"] = c_cached[0]
            self._service_sample_ts["codex"] = time.time() - c_cached[1]

        self._good = self._service_status.get(self._service)  # 마지막 성공 Status
        sample_ts = self._service_sample_ts.get(self._service, 0.0)
        current_age = (time.time() - sample_ts) if sample_ts > 0 else 0.0
        self._stale = current_age >= desktop_cache.DIM_AFTER   # 24시간 이상 된 아주 오래된 캐시만 흐리게(dim)
        self._err = None                                      # 마지막 실패 메시지
        self._flash_text = None                               # 일시 표시 메시지(보정 결과 등)
        self._flash_until = 0.0
        self._source = "desktop" if self._good else "api"     # 마지막 값의 출처: desktop | api
        self._retry_until = 0.0                               # 429 쿨다운 종료 시각(워커/수동 새로고침 공유)

        self._lock = threading.Lock()
        self._stop = threading.Event()

        self.root = tk.Tk()
        self.root.title("LLMUsage")
        self.root.withdraw()   # 안 보이는 홀더. 실제 표시는 작업표시줄별 오버레이 창.
        # 잘못된 색 문자열이면 Canvas 생성 시 TclError 로 죽으므로 미리 검증.
        self.bg = self.cfg.get("taskbar_bg", BG)
        try:
            self.root.winfo_rgb(self.bg)
        except (tk.TclError, TypeError):
            self.bg = BG

        self.menu = tk.Menu(self.root, tearoff=0)
        self.model_menu = tk.Menu(self.menu, tearoff=0)
        self.model_var = tk.StringVar(master=self.root, value=self._service)
        for service in SERVICES:
            self.model_menu.add_radiobutton(
                label=SERVICE_LABELS[service], variable=self.model_var, value=service,
                command=lambda svc=service: self._select_model(svc))
        self._update_menu()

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
        canvas.bind("<Button-3>", self._on_menu)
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
        x += self.cfg["taskbar_x_offset"] + self.dev_offset
        y += self.cfg["taskbar_y_offset"]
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
    # 1순위: Claude 데스크톱 앱이 이미 15분마다 남기는 로컬 캐시(API 호출 0회).
    # 캐시가 없거나 오래됐으면(데스크톱 앱 꺼짐) /usage 엔드포인트로 폴백.
    def _worker(self):
        check = _pos_int(self.cfg.get("desktop_cache_check"), 20, lo=5)
        interval = _pos_int(self.cfg.get("poll_seconds"), 900, lo=600)
        self._last_fallback = 0.0
        seen = time.time()
        # 앱 시작 직후 1회 백그라운드 최신값 동기화
        threading.Thread(target=self._fetch_latest_silent, daemon=True).start()
        while not self._stop.is_set():
            # 사이클을 방어한다. 예외가 새면 워커 스레드가 조용히 죽어
            # 위젯이 마지막 값에서 영구히 멈춘다(사용자는 원인을 알 수 없음).
            try:
                self._worker_once(interval)
            except Exception:
                pass
            self._stop.wait(check)
            now = time.time()
            # 절전/최대절전 복귀 감지: 자는 동안 벽시계만 훌쩍 흘렀다면
            # 표시 중인 값은 몇 시간~며칠 묵은 것이다(5시간 창은 그새 여러 번
            # 리셋됨). 폴백 주기 제한을 풀어 다음 사이클에서 즉시 한 번 조회한다.
            # 429 쿨다운(_retry_until)은 서버가 정한 것이라 그대로 지킨다.
            if now - seen > check * 3 + 60:
                self._last_fallback = 0.0
                self._codex_next_fetch = 0.0
                self._gemini_next_fetch = 0.0
            seen = now

    def _select_model(self, next_svc):
        if next_svc not in SERVICES or next_svc == self._service:
            return

        with self._lock:
            self._service = next_svc
            self.cfg["service"] = next_svc
            # 기존 플래시 메시지 즉시 제거하여 숫자가 가려지지 않게 함
            self._flash_text = None
            self._flash_until = 0.0

            # 1순위: 인메모리 최신 캐시
            mem_s = self._service_status.get(next_svc)
            if mem_s is not None and mem_s.ok:
                self._good = mem_s
                self._stale = False
                self._err = None
            else:
                # 2순위: 디스크 캐시 즉시 복원
                if next_svc == "gemini":
                    cached = gemini_cache.load_cache()
                elif next_svc == "codex":
                    cached = codex_api.load_cache()
                else:
                    cached = desktop_cache.read_latest()
                if cached is not None and cached[0].ok:
                    self._good = cached[0]
                    self._service_status[next_svc] = cached[0]
                    self._service_sample_ts[next_svc] = time.time() - cached[1]
                    self._stale = False
                    self._err = None
                else:
                    self._good = None
                    self._stale = False
                    self._err = None

            sample_ts = self._service_sample_ts.get(next_svc, 0.0)
            self._stale = self._good is not None and time.time() - sample_ts >= desktop_cache.DIM_AFTER

        # 클릭한 바로 그 순간 0.001초만에 즉각 화면 다시 그리기!
        self._redraw()
        threading.Thread(target=config.save, args=(self.cfg,), daemon=True).start()

        # 백그라운드에서 실시간 최신값 비동기 조회 (화면 가림 없이 조용히 최신화)
        threading.Thread(target=self._fetch_latest_silent, daemon=True).start()

    def _fetch_latest_silent(self):
        svc = self._service
        if svc == "codex":
            self._fetch_codex()
        elif svc == "gemini":
            self._gemini_retry_until = 0.0
            now = time.time()
            s = gemini_api.get_status()
            if s.ok:
                self._gemini_backoff = 10.0
                gemini_cache.save_cache(s)
                with self._lock:
                    self._service_status["gemini"] = s
                    self._service_sample_ts["gemini"] = now
                if self._service == "gemini":
                    self._set(s, source="api", service="gemini")
            else:
                self._gemini_retry_until = now + self._gemini_backoff
                self._gemini_backoff = min(self._gemini_backoff * 2, 120.0)
        else:
            cached = desktop_cache.read_latest()
            now = time.time()
            if cached is not None and cached[1] < desktop_cache.STALE_AFTER:
                s, _ = cached
                with self._lock:
                    self._service_status["claude"] = s
                    self._service_sample_ts["claude"] = now - cached[1]
                if self._service == "claude":
                    self._set(s, source="desktop", service="claude")
                return
            s = api.get_status()
            if s.ok:
                with self._lock:
                    self._service_status["claude"] = s
                    self._service_sample_ts["claude"] = now
                if self._service == "claude":
                    self._set(s, source="api", service="claude")

    def _worker_once(self, interval):
        """워커 1회 사이클. 예외는 호출자(_worker)가 흡수한다."""
        if self._service == "codex":
            self._fetch_codex()
        elif self._service == "gemini":
            self._worker_once_gemini()
        else:
            self._worker_once_claude(interval)

    def _worker_once_claude(self, interval):
        cached = desktop_cache.read_latest()
        if cached is not None:
            s, age = cached
            with self._lock:
                self._service_status["claude"] = s
                self._service_sample_ts["claude"] = time.time() - age
            if self._service == "claude":
                self._set(s, source="desktop", stale=age >= desktop_cache.DIM_AFTER, service="claude")
            if age < desktop_cache.STALE_AFTER:
                return            # 충분히 신선 → API 를 건드리지 않음
        # 폴백: 데스크톱 캐시가 없거나(앱 미실행) 오래됨. 쿨다운/한도 준수.
        now = time.time()
        with self._lock:
            retry_until = self._retry_until
        if now - self._last_fallback < interval or now < retry_until:
            return
        self._last_fallback = now
        s = api.get_status()
        if s.ok:
            with self._lock:
                self._service_status["claude"] = s
                self._service_sample_ts["claude"] = now
            if self._service == "claude":
                self._set(s, source="api", service="claude")
        elif s.retry_after:       # 429: 쿨다운만 기록, 표시 중인 값은 유지
            with self._lock:
                self._retry_until = time.time() + s.retry_after

    def _worker_once_gemini(self):
        cached = gemini_cache.load_cache()
        now = time.time()
        if cached is not None:
            s, age = cached
            with self._lock:
                self._service_status["gemini"] = s
                self._service_sample_ts["gemini"] = now - age
            if self._service == "gemini" and self._good is None:
                self._set(s, source="desktop", stale=age >= gemini_cache.DIM_AFTER, service="gemini")

        # 로컬 language_server 호출이라 429 위험 없음 → Claude용 poll_seconds가 아니라
        # 짧은 fast_poll_seconds로 게이트한다(캐시 나이는 여기서 더 이상 기준으로 안 씀).
        fast_interval = _pos_int(self.cfg.get("fast_poll_seconds"), 60, lo=20)
        if now < self._gemini_next_fetch or now < self._gemini_retry_until:
            return
        s = gemini_api.get_status()
        self._gemini_next_fetch = now + fast_interval
        if s.ok:
            self._gemini_backoff = 10.0
            gemini_cache.save_cache(s)
            with self._lock:
                self._service_status["gemini"] = s
                self._service_sample_ts["gemini"] = now
            if self._service == "gemini":
                self._set(s, source="api", service="gemini")
        else:
            self._gemini_retry_until = now + self._gemini_backoff
            self._gemini_backoff = min(self._gemini_backoff * 2, 120.0)
            if cached is not None:
                if self._service == "gemini":
                    self._set(cached[0], source="desktop", stale=True, service="gemini")
            else:
                if self._service == "gemini":
                    self._set(s, source="api", stale=True, service="gemini")

    def _fetch_codex(self, manual=False):
        # 시작/전환/워커/수동 갱신이 겹쳐도 서버 하나만 실행한다.
        if not self._codex_fetch_lock.acquire(blocking=False):
            return
        try:
            now = time.time()
            if not manual and now < self._codex_next_fetch:
                return
            s = codex_api.get_status()
            # 로컬 codex app-server 프로세스 호출이라 429 위험 없음 → fast_poll_seconds 사용.
            interval = _pos_int(self.cfg.get("fast_poll_seconds"), 60, lo=20)
            self._codex_next_fetch = time.time() + (interval if s.ok else 60)
            if s.ok:
                codex_api.save_cache(s)
                with self._lock:
                    self._service_status["codex"] = s
                    self._service_sample_ts["codex"] = time.time()
            self._set(s, source="codex", service="codex")
            if manual and self._service == "codex":
                self._flash("갱신됨 ✓ (Codex)" if s.ok else f"실패: {s.error}", 6)
        finally:
            self._codex_fetch_lock.release()

    def _flash(self, text, secs=4):
        with self._lock:
            self._flash_text = text
            self._flash_until = time.time() + secs

    def _refresh_now(self):
        self._flash("새로고침…", 10)
        svc = self._service
        def run():
            if svc == "codex":
                self._fetch_codex(manual=True)
            elif svc == "gemini":
                self._refresh_now_gemini()
            else:
                self._refresh_now_claude()
        threading.Thread(target=run, daemon=True).start()

    def _refresh_now_gemini(self):
        self._gemini_retry_until = 0.0
        now = time.time()
        s = gemini_api.get_status()
        if s.ok:
            self._gemini_backoff = 10.0
            gemini_cache.save_cache(s)
            with self._lock:
                self._service_status["gemini"] = s
                self._service_sample_ts["gemini"] = now
            if self._service == "gemini":
                self._set(s, source="api", service="gemini")
                self._flash("갱신됨 ✓ (Gemini)")
        else:
            self._gemini_retry_until = now + self._gemini_backoff
            self._gemini_backoff = min(self._gemini_backoff * 2, 120.0)
            cached = gemini_cache.load_cache()
            if cached is not None:
                if self._service == "gemini":
                    self._set(cached[0], source="desktop", stale=True, service="gemini")
                    self._flash("오프라인 (캐시 표시)", 5)
            else:
                if self._service == "gemini":
                    self._set(s, source="api", stale=True, service="gemini")
                    self._flash(f"실패: {s.error}", 6)

    def _refresh_now_claude(self):
        cached = desktop_cache.read_latest()
        if cached is not None and cached[1] < desktop_cache.STALE_AFTER:
            s, _ = cached
            with self._lock:
                self._service_status["claude"] = s
                self._service_sample_ts["claude"] = time.time() - cached[1]
            if self._service == "claude":
                self._set(s, source="desktop", service="claude")
                self._flash("갱신됨 ✓ (데스크톱 캐시)")
            return
        with self._lock:
            left = self._retry_until - time.time()
            have_value = self._good is not None
        if left > 0:
            if cached is not None and not have_value:
                if self._service == "claude":
                    self._set(cached[0], source="desktop", stale=True, service="claude")
            self._flash(f"대기중 {int(left // 60) + 1}분", 5)
            return
        s = api.get_status()
        with self._lock:
            if s.ok:
                self._service_status["claude"] = s
                self._service_sample_ts["claude"] = time.time()
        if self._service == "claude":
            self._set(s, source="api", service="claude")
            if s.ok:
                self._flash("갱신됨 ✓")
            elif s.retry_after:
                self._flash(f"한도 초과 · {s.retry_after // 60 + 1}분 후 재시도", 6)
            else:
                self._flash(f"실패: {s.error}", 6)

    def _set(self, s, source="api", stale=False, service=None):
        save = False
        with self._lock:
            svc = service or self._service
            if svc != self._service:
                return
            if s.ok:
                self._good = s
                self._stale = stale
                self._err = None
                self._source = source
                save = source == "api"
            else:
                self._stale = True   # 마지막 성공값(_good)은 그대로 유지
                self._err = s.error
                if s.retry_after:    # 429: 서버가 준 대기 시간을 전역으로 지킨다
                    self._retry_until = time.time() + s.retry_after
        if save:
            if svc == "gemini":
                gemini_cache.save_cache(s)
            elif svc == "codex":
                codex_api.save_cache(s)
            else:
                config.save_cache({"ts": time.time(), "data": api.status_to_dict(s)})
        try:
            self.root.after_idle(self._redraw)
        except Exception:
            pass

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

    def _redraw(self):
        with self._lock:
            s = self._good
            stale = self._stale
            err = self._err
            flash = self._flash_text if time.time() < self._flash_until else None
        for _win, canvas in self.panels.values():
            self._render(canvas, s, stale, err, flash)
            try:
                canvas.update_idletasks()
            except Exception:
                pass

    def _tick(self):
        self._redraw()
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
            lbl_pfx = SERVICE_LABELS[self._service]
            self._row(c, ROW_Y[0], f"{lbl_pfx} 5h", s.session.percent,
                      s.session.severity, dim=stale)
            self._row(c, ROW_Y[1], f"{lbl_pfx} 7d", s.weekly.percent,
                      s.weekly.severity, dim=stale)

    # ---- 메뉴/조작 ----
    @staticmethod
    def _format_plan_label(s, svc):
        """구독 플랜 표시. Codex는 planType이 소문자로 오므로 title-case로 보정."""
        lbl_pfx = "ChatGPT" if svc == "codex" else SERVICE_LABELS[svc]
        plan = s.plan if (s and s.ok and s.plan) else None
        if plan and svc == "codex":
            plan = plan.title()
        return f"{lbl_pfx} 플랜: {plan or '확인 불가'}"

    @staticmethod
    def _format_reset_label(lim, default_lbl):
        if lim is None:
            return f"{default_lbl}: --"
        pct_str = f"{lim.percent}%" if lim.percent is not None else "--"

        dt = getattr(lim, "resets_at", None)
        reset_str = getattr(lim, "reset_str", None)

        time_str = None
        if reset_str:
            time_str = reset_str
        elif dt:
            now = datetime.now(timezone.utc)
            diff = dt - now
            tot = int(diff.total_seconds())
            if tot <= 0:
                time_str = "곧 리셋"
            else:
                d = tot // 86400
                h = (tot % 86400) // 3600
                m = (tot % 3600) // 60
                if d > 0:
                    time_str = f"{d}일 {h}시간 후"
                elif h > 0:
                    time_str = f"{h}시간 {m}분 후"
                else:
                    time_str = f"{m}분 후"

        if time_str:
            return f"{default_lbl}: {pct_str} ({time_str})"
        return f"{default_lbl}: {pct_str}"

    def _update_menu(self):
        self.menu.delete(0, "end")
        with self._lock:
            s = self._good
            svc = self._service
            err = self._err

        lbl_pfx = SERVICE_LABELS[svc]
        if s and s.ok:
            lbl_5h = self._format_reset_label(s.session, f"{lbl_pfx} 5시간")
            lbl_7d = self._format_reset_label(s.weekly, f"{lbl_pfx} 7일")
        else:
            lbl_5h = f"{lbl_pfx} 5시간: --"
            lbl_7d = f"{lbl_pfx} 7일: --"

        self.menu.add_command(label=lbl_5h, command=lambda: None)
        self.menu.add_command(label=lbl_7d, command=lambda: None)
        self.menu.add_command(label=self._format_plan_label(s, svc), command=lambda: None)
        if svc == "codex" and err:
            self.menu.add_command(label=err, state="disabled")
        self.menu.add_separator()
        self.model_var.set(svc)
        self.menu.add_cascade(label="모델 전환하기", menu=self.model_menu)
        self.menu.add_separator()
        self.menu.add_command(label="지금 새로고침", command=self._refresh_now)
        self.menu.add_command(label="설정 파일 열기", command=self._open_config)
        self.menu.add_separator()
        self.menu.add_command(label="종료", command=self._quit)

    def _on_menu(self, e):
        self._update_menu()
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()
        return "break"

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


def _claim_single_instance(dev=False):
    """이미 실행 중이면 False. 오버레이가 겹쳐 두 개 뜨는 것을 막는다.

    반환된 핸들은 프로세스가 살아있는 동안 유지해야 하므로 호출자가 보관한다.
    (mutex 는 프로세스 종료 시 OS 가 자동 해제)
    """
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL,
                                 wintypes.LPCWSTR]
    # 이전 실행 파일과 중복 실행되지 않도록 기존 mutex 식별자는 유지한다.
    mutex_name = "ClaudeTaskbar_DevInstance_v1" if dev else "ClaudeTaskbar_SingleInstance_v1"
    h = k32.CreateMutexW(None, False, mutex_name)
    if not h:
        return None, True                  # mutex 생성 실패 시엔 실행을 막지 않음
    return h, k32.GetLastError() != ERROR_ALREADY_EXISTS


if __name__ == "__main__":
    import sys
    _attach_default_desktop()
    is_dev = "--dev" in sys.argv or "--offset" in sys.argv
    _mutex, first = _claim_single_instance(dev=is_dev)
    if not first:
        raise SystemExit(0)                # 이미 실행 중 → 조용히 종료
    TaskbarBar(dev=is_dev).run()
