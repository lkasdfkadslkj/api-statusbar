"""layered_panel.py - Win32 WS_EX_LAYERED + UpdateLayeredWindow 투명 오버레이 패널.

tk.Toplevel에 UpdateLayeredWindow를 쓰면 Tk의 WM_PAINT와 충돌하므로,
메인 GUI 스레드에서 순수 Win32 CreateWindowExW 창을 생성한다.
동일 스레드의 tk.Tk.mainloop()가 Win32 메시지를 그대로 디스패치한다.

주의 (P0-1):
Tcl 이벤트 루프의 대기 단계(DispatchMessage) 중에 호출되는 WNDPROC 안에서
Tk(root.after / after_cancel 등)를 호출하면 _tkinter의 스레드 상태(tcl_tstate)가
깨져 Fatal Python error(PyEval_RestoreThread)로 프로세스가 강제 종료된다.
따라서 WNDPROC에서는 Win32 호출과 파이썬 deque 적재만 수행하고,
모든 타이머 예약·취소 및 콜백 호출은 메인 스레드의 poll 루프(process_pending_events)에서만 실행한다.
"""
from __future__ import annotations

import collections
import ctypes
import sys
from ctypes import wintypes
from typing import Callable

from PIL import Image

import taskbar_render

CS_DBLCLKS = 0x0008
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
WM_SETCURSOR = 0x0020

IDC_HAND = 32649
TME_LEAVE = 0x00000002

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

DIB_RGB_COLORS = 0
BI_RGB = 0
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
ULW_ALPHA = 0x00000002

_CLASS_NAME = "LLMUsageLayeredPanelClass"
_LRESULT = ctypes.c_ssize_t


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


if sys.platform == "win32":
    _WNDPROC_TYPE = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC_TYPE),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]
else:
    _WNDPROC_TYPE = None
    _WNDCLASSEXW = None


_panels_by_hwnd: dict[int, "LayeredPanel"] = {}
_events: collections.deque[tuple[int, int]] = collections.deque()
_win32_ready = False
_wndproc_ref = None
_u32 = None
_g32 = None
_k32 = None
_hand_cursor = None


def process_pending_events() -> int:
    """WNDPROC이 적재한 마우스 이벤트를 메인 Tk 스레드에서 안전하게 소비한다."""
    processed = 0
    while _events:
        hwnd, msg = _events.popleft()
        panel = _panels_by_hwnd.get(hwnd)
        if panel is not None:
            panel.process_event(msg)
            processed += 1
    return processed


def _ensure_win32() -> None:
    global _win32_ready, _wndproc_ref, _u32, _g32, _k32, _hand_cursor
    if _win32_ready:
        return
    if sys.platform != "win32":
        raise OSError("LayeredPanel은 Windows에서만 생성할 수 있습니다.")

    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    k32 = ctypes.windll.kernel32

    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleHandleW.restype = wintypes.HMODULE

    u32.DefWindowProcW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    u32.DefWindowProcW.restype = _LRESULT

    u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    u32.RegisterClassExW.restype = wintypes.ATOM

    u32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    u32.CreateWindowExW.restype = wintypes.HWND

    u32.DestroyWindow.argtypes = [wintypes.HWND]
    u32.DestroyWindow.restype = wintypes.BOOL

    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.ShowWindow.restype = wintypes.BOOL

    u32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    u32.SetWindowPos.restype = wintypes.BOOL

    u32.GetDC.argtypes = [wintypes.HWND]
    u32.GetDC.restype = wintypes.HDC

    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.ReleaseDC.restype = ctypes.c_int

    u32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
        ctypes.POINTER(_SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
        wintypes.COLORREF, ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
    ]
    u32.UpdateLayeredWindow.restype = wintypes.BOOL

    u32.TrackMouseEvent.argtypes = [ctypes.POINTER(_TRACKMOUSEEVENT)]
    u32.TrackMouseEvent.restype = wintypes.BOOL

    u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    u32.LoadCursorW.restype = wintypes.HANDLE

    u32.SetCursor.argtypes = [wintypes.HANDLE]
    u32.SetCursor.restype = wintypes.HANDLE

    g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g32.CreateCompatibleDC.restype = wintypes.HDC

    g32.DeleteDC.argtypes = [wintypes.HDC]
    g32.DeleteDC.restype = wintypes.BOOL

    g32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    g32.CreateDIBSection.restype = wintypes.HBITMAP

    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g32.SelectObject.restype = wintypes.HGDIOBJ

    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g32.DeleteObject.restype = wintypes.BOOL

    def _wndproc(hwnd, msg, wparam, lparam):
        panel = _panels_by_hwnd.get(int(hwnd))
        if panel is not None:
            handled = panel._handle_message(msg, wparam, lparam)
            if handled is not None:
                return handled
        return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

    _wndproc_ref = _WNDPROC_TYPE(_wndproc)
    _hand_cursor = u32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND))

    hinst = k32.GetModuleHandleW(None)
    wc = _WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    wc.style = CS_DBLCLKS
    wc.lpfnWndProc = _wndproc_ref
    wc.hInstance = hinst
    wc.hCursor = _hand_cursor
    wc.lpszClassName = _CLASS_NAME
    u32.RegisterClassExW(ctypes.byref(wc))

    _u32 = u32
    _g32 = g32
    _k32 = k32
    _win32_ready = True


class LayeredPanel:
    """픽셀 알파 투명 작업표시줄 오버레이 창."""

    def __init__(
        self,
        tk_root,
        *,
        tb_hwnd: int,
        on_click: Callable[["LayeredPanel"], None] | None = None,
        on_double_click: Callable[["LayeredPanel"], None] | None = None,
        on_hover_enter: Callable[["LayeredPanel"], None] | None = None,
        on_hover_leave: Callable[["LayeredPanel"], None] | None = None,
    ) -> None:
        _ensure_win32()
        self.root = tk_root
        self.tb_hwnd = tb_hwnd
        self._on_click = on_click
        self._on_double_click = on_double_click
        self._on_hover_enter = on_hover_enter
        self._on_hover_leave = on_hover_leave

        self.x = 0
        self.y = 0
        self.width = 1
        self.height = 1
        self._visible = False
        self._destroyed = False
        self._tracking_hover = False
        self._ignore_next_lbutton_up = False
        self._click_timer = None
        self._hover_timer = None
        self._last_render_key = None

        hinst = _k32.GetModuleHandleW(None)
        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = _u32.CreateWindowExW(
            ex_style,
            _CLASS_NAME,
            "LLMUsageOverlay",
            WS_POPUP,
            0,
            0,
            1,
            1,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            raise ctypes.WinError()
        self.hwnd = int(hwnd)
        _panels_by_hwnd[self.hwnd] = self

    def _cancel_timer(self, attr: str) -> None:
        tid = getattr(self, attr, None)
        if tid is not None:
            try:
                self.root.after_cancel(tid)
            except Exception:
                pass
            setattr(self, attr, None)

    def _handle_message(self, msg: int, wparam, lparam):
        """Win32 WNDPROC 핸들러. 절대로 Tk/root 메서드를 호출하지 않고 큐에만 적재한다."""
        if self._destroyed:
            return None

        if msg == WM_SETCURSOR and _hand_cursor and _u32 is not None:
            _u32.SetCursor(_hand_cursor)
            return 1

        if msg in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP):
            _events.append((self.hwnd, msg))
            return 0

        if msg == WM_MOUSEMOVE:
            if not self._tracking_hover:
                self._tracking_hover = True
                if _u32 is not None:
                    tme = _TRACKMOUSEEVENT(
                        cbSize=ctypes.sizeof(_TRACKMOUSEEVENT),
                        dwFlags=TME_LEAVE,
                        hwndTrack=self.hwnd,
                        dwHoverTime=0,
                    )
                    _u32.TrackMouseEvent(ctypes.byref(tme))
                _events.append((self.hwnd, WM_MOUSEMOVE))
            return 0

        if msg == WM_MOUSELEAVE:
            self._tracking_hover = False
            _events.append((self.hwnd, WM_MOUSELEAVE))
            return 0

        return None

    def process_event(self, msg: int) -> None:
        """메인 Tk 스레드 폴링 타이머에서 호출되는 이벤트 처리기."""
        if self._destroyed:
            return

        if msg == WM_LBUTTONDOWN:
            # 이전 더블클릭 후 창 밖에서 버튼을 놓아 플래그가 남은 경우를 초기화한다.
            self._ignore_next_lbutton_up = False
            return

        if msg == WM_LBUTTONUP:
            if self._ignore_next_lbutton_up:
                self._ignore_next_lbutton_up = False
                return
            self._cancel_timer("_hover_timer")
            self._cancel_timer("_click_timer")
            if self._on_click is not None:
                def _fire_click():
                    self._click_timer = None
                    if not self._destroyed and self._on_click:
                        self._on_click(self)
                self._click_timer = self.root.after(220, _fire_click)
            return

        if msg == WM_LBUTTONDBLCLK:
            self._ignore_next_lbutton_up = True
            self._cancel_timer("_click_timer")
            self._cancel_timer("_hover_timer")
            if self._on_double_click is not None:
                self._on_double_click(self)
            return

        if msg == WM_RBUTTONUP:
            self._cancel_timer("_click_timer")
            self._cancel_timer("_hover_timer")
            if self._on_click is not None:
                self._on_click(self)
            return

        if msg == WM_MOUSEMOVE:
            self._cancel_timer("_hover_timer")
            if self._on_hover_enter is not None:
                def _fire_hover():
                    self._hover_timer = None
                    if not self._destroyed and self._tracking_hover and self._on_hover_enter:
                        self._on_hover_enter(self)
                self._hover_timer = self.root.after(400, _fire_hover)
            return

        if msg == WM_MOUSELEAVE:
            self._cancel_timer("_hover_timer")
            if self._on_hover_leave is not None:
                self._on_hover_leave(self)

    def update_image(self, rgba_img: Image.Image, x: int, y: int) -> bool:
        """Premultiplied BGRA DIB를 생성해 UpdateLayeredWindow로 전송 후 GDI 자원 해제.

        성공 시 True, DIB 생성이나 UpdateLayeredWindow 실패 시 False를 반환한다.
        """
        if self._destroyed:
            return False
        w, h = rgba_img.size
        raw_bgra = taskbar_render.to_premultiplied_bgra(rgba_img)

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bmi.bmiHeader.biSizeImage = len(raw_bgra)

        screen_dc = _u32.GetDC(0)
        if not screen_dc:
            return False
        mem_dc = None
        hbmp = None
        old_bmp = None
        try:
            mem_dc = _g32.CreateCompatibleDC(screen_dc)
            if not mem_dc:
                return False
            bits_ptr = ctypes.c_void_p(0)
            hbmp = _g32.CreateDIBSection(
                screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
            )
            if not hbmp or not bits_ptr.value:
                return False
            ctypes.memmove(bits_ptr.value, raw_bgra, len(raw_bgra))
            old_bmp = _g32.SelectObject(mem_dc, hbmp)

            pt_dst = wintypes.POINT(int(x), int(y))
            pt_src = wintypes.POINT(0, 0)
            sz = _SIZE(w, h)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

            ok = bool(
                _u32.UpdateLayeredWindow(
                    self.hwnd,
                    screen_dc,
                    ctypes.byref(pt_dst),
                    ctypes.byref(sz),
                    mem_dc,
                    ctypes.byref(pt_src),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
            )
            if ok:
                self.x, self.y, self.width, self.height = int(x), int(y), w, h
            return ok
        finally:
            if mem_dc and old_bmp:
                _g32.SelectObject(mem_dc, old_bmp)
            if hbmp:
                _g32.DeleteObject(hbmp)
            if mem_dc:
                _g32.DeleteDC(mem_dc)
            if screen_dc:
                _u32.ReleaseDC(0, screen_dc)

    def move(self, x: int, y: int) -> None:
        if self._destroyed:
            return
        _u32.SetWindowPos(
            self.hwnd,
            wintypes.HWND(HWND_TOPMOST),
            int(x),
            int(y),
            0,
            0,
            SWP_NOSIZE | SWP_NOACTIVATE,
        )
        self.x, self.y = int(x), int(y)

    def ensure_topmost(self) -> None:
        if self._destroyed or not self._visible:
            return
        _u32.SetWindowPos(
            self.hwnd,
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    def set_visible(self, visible: bool) -> None:
        if self._destroyed:
            return
        want = bool(visible)
        if want == self._visible:
            if want:
                self.ensure_topmost()
            return
        self._visible = want
        _u32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE if want else SW_HIDE)
        if want:
            self.ensure_topmost()

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        self._cancel_timer("_click_timer")
        self._cancel_timer("_hover_timer")
        _panels_by_hwnd.pop(self.hwnd, None)
        try:
            _u32.DestroyWindow(self.hwnd)
        except Exception:
            pass
