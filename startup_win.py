"""startup_win.py - HKCU\\...\\Run 레지스트리 기반 Windows 로그인 시 자동 실행 관리."""
from __future__ import annotations

import os
import sys
from pathlib import Path

try:
    import winreg  # type: ignore[import-not-found]
except ImportError:
    winreg = None  # type: ignore[assignment]

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "LLMUsage"


def resolve_command() -> str:
    """자동 실행 레지스트리에 등록할 실행 명령줄을 반환한다.

    - PyInstaller 단일 실행 파일(frozen): "<abs_exe_path>"
    - 소스 실행: 콘솔 창이 뜨지 않도록 옆의 pythonw.exe를 우선 사용한다.
    """
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'

    exe_path = Path(os.path.abspath(sys.executable))
    pythonw = exe_path.with_name("pythonw.exe")
    runner = str(pythonw) if pythonw.is_file() else str(exe_path)
    script = str(Path(__file__).resolve().with_name("taskbar.py"))
    return f'"{runner}" "{script}"'


def is_enabled() -> bool:
    """HKCU\\...\\Run\\LLMUsage 값이 등록되어 있는지 확인한다."""
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return isinstance(val, str) and bool(val.strip())
    except OSError:
        return False


def set_enabled(enabled: bool) -> None:
    """Windows 로그인 시 자동 실행을 등록하거나 해제한다."""
    if winreg is None:
        return
    if enabled:
        cmd = resolve_command()
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, cmd)
    else:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            pass
        except OSError:
            pass
