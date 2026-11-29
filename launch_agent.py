"""launch_agent.py - macOS 로그인 시 자동 실행(LaunchAgents) 등록/해제 관리.

`~/Library/LaunchAgents/com.hanjaekyeong.claudeusage.plist` 파일을 통해 다음 로그인부터
앱이 자동 실행되도록 설정한다. 실행 중인 현재 프로세스를 중복 실행하거나 강제 종료하지 않도록
`launchctl load/unload` 대신 plist 원자적 기록 및 `launchctl enable`만 수행한다.
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

LABEL = "com.hanjaekyeong.claudeusage"
INSTALLED_APP_BIN = Path("/Applications/LLMUsage.app/Contents/MacOS/LLMUsage")


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def resolve_program_arguments() -> list[str]:
    """자동 실행에 등록할 실행 파일 인자 목록 결정."""
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        if ".app/Contents/MacOS/" in exe and INSTALLED_APP_BIN.exists():
            # 임시 경로/빌드 폴더에서 실행했더라도 /Applications에 설치본이 있으면 표준 경로 우선
            if exe != str(INSTALLED_APP_BIN) and "/dist/" in exe:
                return [str(INSTALLED_APP_BIN)]
        return [exe]

    if INSTALLED_APP_BIN.is_file() and os.access(str(INSTALLED_APP_BIN), os.X_OK):
        return [str(INSTALLED_APP_BIN)]

    tray_script = Path(__file__).resolve().with_name("tray.py")
    return [os.path.abspath(sys.executable), str(tray_script)]


def is_enabled() -> bool:
    """현재 로그인 시 자동 실행이 활성화되어 있는지 확인."""
    if sys.platform != "darwin":
        return False
    p = plist_path()
    if not p.is_file():
        return False
    try:
        data = plistlib.loads(p.read_bytes())
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    if data.get("Disabled") is True:
        return False
    return bool(data.get("RunAtLoad", False))


def set_enabled(enabled: bool) -> None:
    """로그인 시 자동 실행 설정을 활성화 또는 비활성화."""
    if sys.platform != "darwin":
        return
    p = plist_path()
    if not enabled:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        return

    payload = {
        "Label": LABEL,
        "ProgramArguments": resolve_program_arguments(),
        "RunAtLoad": True,
        "KeepAlive": False,
        "ProcessType": "Interactive",
    }
    raw = plistlib.dumps(payload)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".launchagent-", dir=str(p.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

    # 과거에 launchd override DB에서 비활성화된 적이 있을 경우에만 플래그 해제 (프로세스 즉시 기동 안 함)
    try:
        subprocess.run(
            ["launchctl", "enable", f"gui/{os.getuid()}/{LABEL}"],
            capture_output=True,
            timeout=3,
        )
    except Exception:
        pass
