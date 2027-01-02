"""taskbar_placement.py - 다중 모니터 작업표시줄 탐색, 좌표·DPI 계산, 전체화면 감지.

순수 기하학·판정 함수(compute_panel_rect, is_taskbar_hidden, is_fullscreen_client_rect,
compute_flyout_position)는 OS 독립적으로 분리해 macOS/Windows 모두에서 단위 테스트가
가능하며, Win32 API 호출부는 sys.platform == "win32" 가드로 보호한다.
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass

MONITOR_DEFAULTTONEAREST = 2
_IGNORED_SHELL_CLASSES = frozenset(
    {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
)


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def intersect(self, other: Rect) -> Rect:
        l = max(self.left, other.left)
        t = max(self.top, other.top)
        r = min(self.right, other.right)
        b = min(self.bottom, other.bottom)
        if r <= l or b <= t:
            return Rect(0, 0, 0, 0)
        return Rect(l, t, r, b)


@dataclass(frozen=True)
class TaskbarInfo:
    hwnd: int
    rect: Rect
    tray_rect: Rect | None
    monitor_rect: Rect
    work_rect: Rect
    dpi_scale: float
    is_primary: bool
    visible: bool = True


def compute_panel_rect(
    tb: TaskbarInfo,
    panel_w: int,
    panel_h: int,
    *,
    x_offset: int = 0,
    y_offset: int = 0,
    extra_x: int = 0,
) -> Rect:
    """트레이 시계 왼쪽(세로 작업표시줄은 위)에 패널을 배치하고 작업표시줄 RECT 내로 클램프."""
    scale = max(0.75, float(tb.dpi_scale))
    tbr = tb.rect
    trr = tb.tray_rect
    margin = round(10 * scale)

    if tbr.width >= tbr.height:
        # 가로 작업표시줄 (하단 또는 상단)
        if trr is not None and trr.width > 0:
            edge = trr.left
        else:
            # Win11 보조 모니터 작업표시줄은 TrayNotifyWnd가 없을 수 있으므로 시계 영역 여유 확보
            edge = tbr.right - round(108 * scale)
        x = edge - panel_w - margin + x_offset + extra_x
        y = tbr.top + (tbr.height - panel_h) // 2 + y_offset
    else:
        # 세로 작업표시줄 (좌측 또는 우측)
        if trr is not None and trr.height > 0:
            edge = trr.top
        else:
            edge = tbr.bottom - round(108 * scale)
        x = tbr.left + (tbr.width - panel_w) // 2 + x_offset + extra_x
        y = edge - panel_h - margin + y_offset

    max_x = max(tbr.left, tbr.right - panel_w)
    max_y = max(tbr.top, tbr.bottom - panel_h)
    x = min(max(x, tbr.left), max_x)
    y = min(max(y, tbr.top), max_y)
    return Rect(x, y, x + panel_w, y + panel_h)


def is_taskbar_hidden(tb: TaskbarInfo) -> bool:
    """작업표시줄이 비가시 상태이거나 자동 숨김으로 화면 밖으로 내려갔는지 판정."""
    if not tb.visible or tb.rect.width <= 0 or tb.rect.height <= 0:
        return True
    inter = tb.rect.intersect(tb.monitor_rect)
    if inter.width <= 0 or inter.height <= 0:
        return True
    min_thickness = max(4, round(8 * max(0.75, float(tb.dpi_scale))))
    return min(inter.width, inter.height) < min_thickness


def is_fullscreen_client_rect(
    client_screen_rect: Rect,
    monitor_rect: Rect,
    tolerance: int = 0,
) -> bool:
    """포그라운드 창의 실제 클라이언트 영역(스크린 좌표)이 모니터 전체를 덮는지 판정.

    일반 최대화 창은 작업표시줄 위(rcWork)까지만 클라이언트 영역이 미치므로 False,
    게임/유튜브 전체화면 등 진짜 전체화면 창은 rcMonitor 전체를 덮으므로 True를 반환한다.
    """
    if monitor_rect.width <= 0 or monitor_rect.height <= 0:
        return False
    if client_screen_rect.width <= 0 or client_screen_rect.height <= 0:
        return False
    return (
        client_screen_rect.left <= monitor_rect.left + tolerance
        and client_screen_rect.top <= monitor_rect.top + tolerance
        and client_screen_rect.right >= monitor_rect.right - tolerance
        and client_screen_rect.bottom >= monitor_rect.bottom - tolerance
    )


def compute_flyout_position(
    anchor_rect: Rect,
    tb_rect: Rect,
    work_rect: Rect,
    popup_w: int,
    popup_h: int,
    gap: int = 8,
) -> tuple[int, int]:
    """작업표시줄 패널 바로 위(상단 작업표시줄이면 아래, 세로면 옆) 플라이아웃 좌표 계산."""
    if tb_rect.width >= tb_rect.height:
        cx = anchor_rect.left + anchor_rect.width // 2
        x = cx - popup_w // 2
        # 작업표시줄이 화면 상단에 있는지 하단에 있는지 판별
        if tb_rect.top <= work_rect.top and tb_rect.bottom <= work_rect.top + tb_rect.height + 4:
            y = tb_rect.bottom + gap
        else:
            y = tb_rect.top - popup_h - gap
    else:
        cy = anchor_rect.top + anchor_rect.height // 2
        y = cy - popup_h // 2
        if tb_rect.left <= work_rect.left:
            x = tb_rect.right + gap
        else:
            x = tb_rect.left - popup_w - gap

    max_x = max(work_rect.left, work_rect.right - popup_w)
    max_y = max(work_rect.top, work_rect.bottom - popup_h)
    x = min(max(x, work_rect.left), max_x)
    y = min(max(y, work_rect.top), max_y)
    return x, y


# ---- Win32 구현부 (sys.platform == "win32" 전용) ----

_u32 = None


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _user32():
    global _u32
    if _u32 is not None:
        return _u32
    if sys.platform != "win32":
        return None
    u32 = ctypes.windll.user32
    u32.FindWindowW.restype = wintypes.HWND
    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.FindWindowExW.restype = wintypes.HWND
    u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetClientRect.restype = wintypes.BOOL
    u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.ClientToScreen.restype = wintypes.BOOL
    u32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    u32.IsWindowVisible.restype = wintypes.BOOL
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.GetForegroundWindow.argtypes = []
    u32.GetClassNameW.restype = ctypes.c_int
    u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.MonitorFromWindow.restype = wintypes.HMONITOR
    u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    u32.GetMonitorInfoW.restype = wintypes.BOOL
    u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    if hasattr(u32, "GetDpiForWindow"):
        u32.GetDpiForWindow.restype = wintypes.UINT
        u32.GetDpiForWindow.argtypes = [wintypes.HWND]
    _u32 = u32
    return _u32


def attach_default_desktop() -> None:
    """격리 데스크톱에서 실행된 경우 실제 작업표시줄이 있는 Default 데스크톱으로 전환."""
    u32 = _user32()
    if u32 is None:
        return
    try:
        u32.OpenDesktopW.restype = wintypes.HANDLE
        u32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        u32.SetThreadDesktop.restype = wintypes.BOOL
        u32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
        hdesk = u32.OpenDesktopW("Default", 0, False, 0x01FF)
        if hdesk:
            u32.SetThreadDesktop(hdesk)
    except Exception:
        pass


def init_dpi_awareness() -> str:
    """Per-Monitor v2 → Per-Monitor → System DPI 인식 순으로 초기화."""
    u32 = _user32()
    if u32 is None:
        return "none"
    try:
        u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per-monitor"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return "system"
    except Exception:
        return "none"


def _win_rect(u32, hwnd: int) -> Rect:
    r = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    return Rect(r.left, r.top, r.right, r.bottom)


def _monitor_rects(u32, hwnd: int) -> tuple[int, Rect, Rect]:
    hmon = u32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if hmon and u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        mon = Rect(mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom)
        work = Rect(mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom)
        return int(hmon), mon, work
    r = _win_rect(u32, hwnd)
    return int(hmon or 0), r, r


def _dpi_scale_for_window(u32, hwnd: int) -> float:
    try:
        if hasattr(u32, "GetDpiForWindow"):
            dpi = int(u32.GetDpiForWindow(hwnd))
            if dpi > 0:
                return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _build_taskbar_info(u32, hwnd: int, is_primary: bool) -> TaskbarInfo:
    tbr = _win_rect(u32, hwnd)
    tray = u32.FindWindowExW(hwnd, 0, "TrayNotifyWnd", None)
    trr: Rect | None = None
    if tray:
        cand = _win_rect(u32, tray)
        if cand.width > 0 and cand.height > 0:
            trr = cand
    _, mon_rect, work_rect = _monitor_rects(u32, hwnd)
    scale = _dpi_scale_for_window(u32, hwnd)
    visible = bool(u32.IsWindowVisible(hwnd))
    return TaskbarInfo(
        hwnd=int(hwnd),
        rect=tbr,
        tray_rect=trr,
        monitor_rect=mon_rect,
        work_rect=work_rect,
        dpi_scale=scale,
        is_primary=is_primary,
        visible=visible,
    )


def enumerate_taskbars(monitor_mode: str = "all") -> list[TaskbarInfo]:
    """monitor_mode('all' | 'primary' | 'secondary')에 해당하는 작업표시줄 목록 반환."""
    u32 = _user32()
    if u32 is None:
        return []
    primary = u32.FindWindowW("Shell_TrayWnd", None)
    secondaries: list[int] = []
    prev = 0
    while True:
        h = u32.FindWindowExW(0, prev, "Shell_SecondaryTrayWnd", None)
        if not h:
            break
        secondaries.append(int(h))
        prev = h

    results: list[TaskbarInfo] = []
    if monitor_mode in ("all", "primary") and primary:
        results.append(_build_taskbar_info(u32, int(primary), True))
    if monitor_mode in ("all", "secondary"):
        for h in secondaries:
            results.append(_build_taskbar_info(u32, h, False))
    return results


def is_foreground_fullscreen_on_monitor(
    tb_hwnd: int, monitor_rect: Rect, own_pid: int | None = None
) -> bool:
    """포그라운드 창이 tb_hwnd와 동일한 모니터에서 실제 전체화면 상태인지 검사."""
    u32 = _user32()
    if u32 is None:
        return False
    fg = u32.GetForegroundWindow()
    if not fg or not u32.IsWindowVisible(fg):
        return False

    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    my_pid = own_pid if own_pid is not None else os.getpid()
    if pid.value == my_pid:
        return False

    cls_buf = ctypes.create_unicode_buffer(128)
    u32.GetClassNameW(fg, cls_buf, len(cls_buf))
    if cls_buf.value in _IGNORED_SHELL_CLASSES:
        return False

    fg_mon = u32.MonitorFromWindow(fg, MONITOR_DEFAULTTONEAREST)
    tb_mon = u32.MonitorFromWindow(tb_hwnd, MONITOR_DEFAULTTONEAREST)
    if not fg_mon or fg_mon != tb_mon:
        return False

    cr = wintypes.RECT()
    if not u32.GetClientRect(fg, ctypes.byref(cr)):
        return False
    tl = wintypes.POINT(cr.left, cr.top)
    br = wintypes.POINT(cr.right, cr.bottom)
    if not u32.ClientToScreen(fg, ctypes.byref(tl)) or not u32.ClientToScreen(fg, ctypes.byref(br)):
        return False

    client_screen = Rect(tl.x, tl.y, br.x, br.y)
    return is_fullscreen_client_rect(client_screen, monitor_rect)


def should_hide_panel(tb: TaskbarInfo, fg_client_rect: Rect | None) -> bool:
    """작업표시줄 상태와 포그라운드 클라이언트 영역을 종합해 오버레이 숨김 여부를 판정한다.

    자동 숨김 작업표시줄(work_rect == monitor_rect)에서는 최대화 창(Chrome/VS Code 등)의
    클라이언트 영역도 monitor_rect 전체를 덮으므로, 작업표시줄 자체가 내려가 있는지
    (is_taskbar_hidden)만으로 판정한다.
    """
    if is_taskbar_hidden(tb):
        return True
    if tb.work_rect == tb.monitor_rect:
        return False
    if fg_client_rect is None:
        return False
    return is_fullscreen_client_rect(fg_client_rect, tb.monitor_rect)


def should_hide_for_taskbar(tb: TaskbarInfo, own_pid: int | None = None) -> bool:
    """작업표시줄 자동 숨김 또는 포그라운드 전체화면 감지 시 True."""
    if is_taskbar_hidden(tb):
        return True
    # 자동 숨김 모드에서는 작업표시줄이 올라와 있는 동안 최대화 창을 전체화면으로 오판하지 않는다.
    if tb.work_rect == tb.monitor_rect:
        return False
    return is_foreground_fullscreen_on_monitor(tb.hwnd, tb.monitor_rect, own_pid=own_pid)
