"""win_conpty.py - Windows 10(1809+)/11 내장 ConPTY(CreatePseudoConsole) ctypes 래퍼.

외부 패키지 없이 kernel32.dll의 ConPTY API로 TUI 프로그램(예: agy CLI)을
GUI(--noconsole) 앱 내부에서 콘솔 창 깜빡임 없이 실행·제어한다.
Windows가 아닌 환경에서도 안전하게 import 할 수 있다.

주의 (P0-3):
Windows 11 24H2 이전에서는 출력 파이프를 비우는 드레인 스레드가 살아 있지 않으면
ClosePseudoConsole 호출이 무기한 블로킹될 수 있다.
따라서 _closing(중복 진입 방지)과 _closed(완전 종료)를 분리하고,
Ctrl+D 전송 → 대기 → 필요 시 TerminateProcess → (드레인 활성 유지) ClosePseudoConsole
→ 드레인 join → 파이프/프로세스 핸들 해제 순서를 엄격히 지킨다.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
from ctypes import wintypes

EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
STARTF_USESTDHANDLES = 0x00000100
STILL_ACTIVE = 259
WAIT_OBJECT_0 = 0x00000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_CMD_META_CHARS = set('&|<>^()%!" \t')


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _quote_for_cmd(arg: str) -> str:
    """cmd.exe 메타문자(&, ^ 등)를 포함한 경로도 안전하게 감싸기 위한 인자 쿼팅."""
    if not arg:
        return '""'
    if any(ch in _CMD_META_CHARS for ch in arg):
        escaped = arg.replace('"', '\\"')
        return f'"{escaped}"'
    return arg


def build_command_line(args: list[str]) -> str:
    """CreateProcessW용 명령줄 생성. .cmd/.bat 파일은 cmd.exe /d /s /c 로 감싼다."""
    if not args:
        raise ValueError("args must not be empty")
    if args[0].lower().endswith((".cmd", ".bat")):
        inner = " ".join(_quote_for_cmd(a) for a in args)
        return f'cmd.exe /d /s /c "{inner}"'
    return subprocess.list2cmdline(args)


def _build_env_block(env: dict[str, str] | None):
    if env is None:
        return None
    pairs = [f"{k}={v}" for k, v in env.items()]
    text = "\0".join(pairs) + "\0\0"
    return ctypes.create_unicode_buffer(text)


_k32 = None


def _kernel32():
    global _k32
    if _k32 is not None:
        return _k32
    if sys.platform != "win32":
        raise OSError("ConPTY는 Windows에서만 지원됩니다.")

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    k32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(SECURITY_ATTRIBUTES),
        wintypes.DWORD,
    ]
    k32.CreatePipe.restype = wintypes.BOOL

    k32.CreatePseudoConsole.argtypes = [
        COORD,
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    k32.CreatePseudoConsole.restype = ctypes.c_long  # HRESULT

    k32.ClosePseudoConsole.argtypes = [ctypes.c_void_p]
    k32.ClosePseudoConsole.restype = None

    k32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL

    k32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k32.UpdateProcThreadAttribute.restype = wintypes.BOOL

    k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k32.DeleteProcThreadAttributeList.restype = None

    k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFOEXW),
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    k32.CreateProcessW.restype = wintypes.BOOL

    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD

    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL

    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL

    k32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k32.ReadFile.restype = wintypes.BOOL

    k32.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k32.WriteFile.restype = wintypes.BOOL

    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    if hasattr(k32, "CancelIoEx"):
        k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        k32.CancelIoEx.restype = wintypes.BOOL

    _k32 = k32
    return _k32


def _safe_close_handle(k32, h) -> None:
    if h and h != INVALID_HANDLE_VALUE:
        try:
            k32.CloseHandle(h)
        except Exception:
            pass


class ConPtyProcess:
    """Windows ConPTY에서 자식 프로세스를 실행하고 출력을 백그라운드로 드레인한다."""

    def __init__(
        self,
        args: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        cols: int = 100,
        rows: int = 30,
    ) -> None:
        self._k32 = _kernel32()
        self._hpc = ctypes.c_void_p(0)
        self._pty_in_write = wintypes.HANDLE(0)
        self._pty_out_read = wintypes.HANDLE(0)
        self._hprocess = wintypes.HANDLE(0)
        self._hthread = wintypes.HANDLE(0)
        self._closing = False
        self._closed = False
        self._close_out_in_drain = False
        self._drain_thread: threading.Thread | None = None

        pty_in_read = wintypes.HANDLE(0)
        pty_out_write = wintypes.HANDLE(0)
        attr_buf = None
        attr_initialized = False

        try:
            if not self._k32.CreatePipe(
                ctypes.byref(pty_in_read), ctypes.byref(self._pty_in_write), None, 0
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if not self._k32.CreatePipe(
                ctypes.byref(self._pty_out_read), ctypes.byref(pty_out_write), None, 0
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            size = COORD(cols, rows)
            hr = self._k32.CreatePseudoConsole(
                size, pty_in_read, pty_out_write, 0, ctypes.byref(self._hpc)
            )
            if hr != 0:
                raise OSError(f"CreatePseudoConsole failed: HRESULT 0x{hr & 0xFFFFFFFF:08x}")

            # ConPTY 생성 후 슬레이브 쪽 파이프 핸들은 부모에서 닫아도 ConPTY가 복제 보관한다.
            _safe_close_handle(self._k32, pty_in_read.value)
            pty_in_read = wintypes.HANDLE(0)
            _safe_close_handle(self._k32, pty_out_write.value)
            pty_out_write = wintypes.HANDLE(0)

            # CreateProcessW 실패 경로에서도 ClosePseudoConsole이 블로킹되지 않도록
            # ConPTY 생성 직후 출력 드레인 스레드를 먼저 기동한다.
            self._start_drain_thread()

            attr_size = ctypes.c_size_t(0)
            self._k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
            if attr_size.value == 0:
                raise ctypes.WinError(ctypes.get_last_error())

            attr_buf = ctypes.create_string_buffer(attr_size.value)
            attr_ptr = ctypes.cast(attr_buf, ctypes.c_void_p)
            if not self._k32.InitializeProcThreadAttributeList(
                attr_ptr, 1, 0, ctypes.byref(attr_size)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            attr_initialized = True

            # Microsoft 문서 명시: PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE의 lpValue는
            # 포인터의 포인터(&hpc)가 아니라 HPCON 핸들 값 자체이다.
            if not self._k32.UpdateProcThreadAttribute(
                attr_ptr,
                0,
                PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                ctypes.c_void_p(self._hpc.value),
                ctypes.sizeof(ctypes.c_void_p),
                None,
                None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            # 부모 파이프 상속을 차단해 agy TUI가 ConPTY TTY(CONIN$/CONOUT$)에 바인딩되게 한다.
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput = None
            si.StartupInfo.hStdOutput = None
            si.StartupInfo.hStdError = None
            si.lpAttributeList = attr_ptr

            pi = PROCESS_INFORMATION()
            cmdline_buf = ctypes.create_unicode_buffer(build_command_line(args))
            env_buf = _build_env_block(env)
            flags = EXTENDED_STARTUPINFO_PRESENT
            if env_buf is not None:
                flags |= CREATE_UNICODE_ENVIRONMENT

            ok = self._k32.CreateProcessW(
                None,
                cmdline_buf,
                None,
                None,
                False,
                flags,
                ctypes.cast(env_buf, ctypes.c_void_p) if env_buf is not None else None,
                cwd,
                ctypes.byref(si),
                ctypes.byref(pi),
            )
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())

            self._hprocess = wintypes.HANDLE(pi.hProcess)
            self._hthread = wintypes.HANDLE(pi.hThread)
        except Exception:
            _safe_close_handle(self._k32, pty_in_read.value)
            _safe_close_handle(self._k32, pty_out_write.value)
            self.close()
            raise
        finally:
            if attr_initialized and attr_buf is not None:
                try:
                    self._k32.DeleteProcThreadAttributeList(ctypes.cast(attr_buf, ctypes.c_void_p))
                except Exception:
                    pass

    def _start_drain_thread(self) -> None:
        if not self._pty_out_read.value:
            return
        if self._drain_thread is not None and self._drain_thread.is_alive():
            return
        self._drain_thread = threading.Thread(target=self._drain_loop, daemon=True)
        self._drain_thread.start()

    def _drain_loop(self) -> None:
        """ReadFile 실패 또는 0바이트(EOF)가 될 때까지 계속 출력 파이프를 비운다.

        ClosePseudoConsole이 끝날 때까지 드레인이 중단되지 않도록 플래그로 조기 종료하지 않는다.
        """
        buf = ctypes.create_string_buffer(8192)
        read_bytes = wintypes.DWORD(0)
        h_out = self._pty_out_read
        try:
            while h_out and h_out.value:
                ok = self._k32.ReadFile(
                    h_out, buf, len(buf), ctypes.byref(read_bytes), None
                )
                if not ok or read_bytes.value == 0:
                    break
        finally:
            if getattr(self, "_close_out_in_drain", False) and h_out and h_out.value:
                _safe_close_handle(self._k32, h_out.value)

    def write(self, data: bytes) -> None:
        if self._closed or not self._pty_in_write.value or not data:
            return
        written = wintypes.DWORD(0)
        self._k32.WriteFile(
            self._pty_in_write,
            ctypes.c_char_p(data),
            len(data),
            ctypes.byref(written),
            None,
        )

    def poll(self) -> int | None:
        if not self._hprocess.value:
            return 0
        code = wintypes.DWORD(0)
        if not self._k32.GetExitCodeProcess(self._hprocess, ctypes.byref(code)):
            return 0
        return None if code.value == STILL_ACTIVE else int(code.value)

    def wait(self, timeout: float = 1.5) -> int | None:
        if not self._hprocess.value:
            return 0
        ms = max(0, int(timeout * 1000))
        res = self._k32.WaitForSingleObject(self._hprocess, ms)
        if res == WAIT_OBJECT_0:
            return self.poll()
        return None

    def close(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "_closed", False):
            return
        self._closing = True
        try:
            if self._hprocess.value and self.poll() is None:
                try:
                    self.write(b"\x04\x04")
                except Exception:
                    pass
                if self.wait(1.0) is None:
                    try:
                        self._k32.TerminateProcess(self._hprocess, 1)
                    except Exception:
                        pass
                    self.wait(1.0)
        finally:
            if self._hpc.value:
                # ClosePseudoConsole 호출 시점에 반드시 드레인 스레드가 살아 있어야 한다.
                self._start_drain_thread()
                try:
                    self._k32.ClosePseudoConsole(self._hpc)
                except Exception:
                    pass
                self._hpc = ctypes.c_void_p(0)
            _safe_close_handle(self._k32, self._pty_in_write.value)
            self._pty_in_write = wintypes.HANDLE(0)
            # 드레인 스레드의 ReadFile이 완전히 종료된 뒤에만 출력 파이프 핸들을 닫는다.
            if self._drain_thread is not None and self._drain_thread.is_alive():
                self._drain_thread.join(timeout=1.5)
            if self._drain_thread is not None and self._drain_thread.is_alive():
                if self._pty_out_read.value and hasattr(self._k32, "CancelIoEx"):
                    try:
                        self._k32.CancelIoEx(self._pty_out_read, None)
                    except Exception:
                        pass
                self._drain_thread.join(timeout=0.5)
            if self._drain_thread is not None and self._drain_thread.is_alive():
                # 읽기가 아직 끝나지 않았으면 드레인 스레드 종료 시점에 핸들을 정리하도록 위임한다.
                self._close_out_in_drain = True
            else:
                _safe_close_handle(self._k32, self._pty_out_read.value)
            self._pty_out_read = wintypes.HANDLE(0)
            _safe_close_handle(self._k32, self._hthread.value)
            self._hthread = wintypes.HANDLE(0)
            _safe_close_handle(self._k32, self._hprocess.value)
            self._hprocess = wintypes.HANDLE(0)
            self._closed = True
