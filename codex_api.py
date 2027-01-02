"""codex_api.py - Codex App Server의 계정 사용량 조회 (Windows).

모델 실행 없이 initialize → account/rateLimits/read만 호출한다.
Windows에서는 select.select가 파이프에 동작하지 않으므로 리더 스레드 + Queue +
CREATE_NO_WINDOW 방식을 사용하며, 60초 메모리 캐시와 지수 백오프(30s→300s),
last_codex_usage.json 원자적 디스크 캐시를 제공한다.
"""
from __future__ import annotations

import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import ClassVar

import config
import fileio
import models
from models import Limit

try:
    import winreg  # type: ignore[import-not-found]
except ImportError:
    winreg = None  # type: ignore[assignment]

TIMEOUT = 25
DIM_AFTER = 24 * 60 * 60
_MSIX_PACKAGES_KEY = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows"
    r"\CurrentVersion\AppModel\Repository\Packages"
)


class CodexError(Exception):
    pass


@dataclass
class Status(models.Status):
    """ChatGPT Codex 사용량. 플랜을 모르면 빈 문자열."""

    plan: str | None = ""
    SERVICE: ClassVar[str] = "codex"


def _find_codex_msix() -> str | None:
    """Windows Store(MSIX) 설치본 OpenAI.Codex_* 패키지의 번들 codex.exe 경로 탐색.

    WindowsApps 디렉터리 루트는 일반 권한에서 glob이 빈 목록을 반환하지만,
    HKCU AppModel Repository 레지스트리에서 PackageRootFolder를 읽으면 정확한 경로로 실행할 수 있다.
    """
    if winreg is None:
        return None
    candidates: list[Path] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MSIX_PACKAGES_KEY) as root:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root, idx)
                except OSError:
                    break
                idx += 1
                if not sub_name.lower().startswith("openai.codex_"):
                    continue
                try:
                    with winreg.OpenKey(root, sub_name) as sub:
                        pkg_root, _ = winreg.QueryValueEx(sub, "PackageRootFolder")
                except OSError:
                    continue
                if not isinstance(pkg_root, str) or not pkg_root.strip():
                    continue
                exe = Path(pkg_root) / "app" / "resources" / "codex.exe"
                if exe.is_file():
                    candidates.append(exe)
    except OSError:
        return None
    if not candidates:
        return None
    return str(max(candidates, key=lambda p: p.stat().st_mtime))


def find_codex() -> str:
    """CODEX_BINARY / PATH / 데스크톱 앱 / Windows Store(MSIX) / npm 번들 순으로 탐색."""
    env_bin = os.environ.get("CODEX_BINARY")
    if env_bin and os.path.isfile(env_bin):
        if sys.platform == "win32" or os.access(env_bin, os.X_OK):
            return env_bin

    # Windows에서는 shutil.which("codex")가 npm의 codex.cmd를 먼저 잡아
    # MSIX/네이티브 codex.exe 탐색을 건너뛰는 문제가 있으므로 codex.exe만 먼저 찾는다.
    which_names = ("codex.exe",) if sys.platform == "win32" else ("codex.exe", "codex")
    for name in which_names:
        executable = shutil.which(name)
        if executable:
            return executable

    # 데스크톱 설치본: Explorer로 시작한 위젯의 PATH에 없을 수 있다.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "OpenAI" / "Codex" / "bin"
        candidates = list(root.glob("*/codex.exe"))
        if candidates:
            return str(max(candidates, key=lambda p: p.stat().st_mtime))

    # Windows Store(MSIX) 설치본: WindowsApps\OpenAI.Codex_*\app\resources\codex.exe
    msix_exe = _find_codex_msix()
    if msix_exe:
        return msix_exe

    # npm 설치본은 .cmd를 shell로 실행하지 않고 번들된 네이티브 exe를 찾는다.
    shim = shutil.which("codex.cmd")
    if shim:
        root = Path(shim).parent / "node_modules" / "@openai"
        candidates = list(root.glob("codex*/**/codex.exe"))
        if candidates:
            return str(candidates[0])

    raise CodexError("Codex 설치 필요 · codex login 후 재시도")


def _command() -> list[str]:
    return [find_codex(), "app-server"]


def fetch_usage(timeout: float = TIMEOUT) -> dict:
    """수명이 제한된 숨김 stdio 서버. 알림은 건너뛰고 요청 ID로 응답을 매칭."""
    proc = subprocess.Popen(
        _command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    messages: queue.Queue = queue.Queue()

    def read():
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            messages.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout

    def send(message: dict) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def receive(request_id: int):
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexError("Codex 조회 시간 초과")
            try:
                message = messages.get(timeout=remaining)
            except queue.Empty:
                raise CodexError("Codex 조회 시간 초과") from None
            if message is None:
                raise CodexError("Codex 연결 종료 · 로그인 확인 필요")
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            if "error" in message:
                raise CodexError("Codex 조회 실패 · ChatGPT 로그인 확인 필요")
            return message.get("result")

    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": "api_statusbar", "version": "1.0.0"}},
            }
        )
        receive(1)
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "account/rateLimits/read"})
        return receive(2)
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        reader.join(timeout=1)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()


def _limit(window) -> Limit:
    if not isinstance(window, dict):
        return Limit(None, "normal", None, False)
    value = window.get("usedPercent")
    pct = None
    if value is not None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise CodexError("Codex 사용률 응답 형식 오류")
        pct = round(max(0, min(value, 100)))
    reset = window.get("resetsAt")
    dt = None
    if isinstance(reset, (int, float)) and not isinstance(reset, bool) and math.isfinite(reset):
        try:
            dt = datetime.fromtimestamp(reset, timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    return Limit(pct, models.severity(pct), dt, pct is not None)


def parse_usage(data: dict) -> Status:
    if not isinstance(data, dict):
        raise CodexError("Codex 사용량 응답 없음")
    buckets = data.get("rateLimitsByLimitId")
    snapshot = buckets.get("codex") if isinstance(buckets, dict) else None
    if snapshot is None:
        snapshot = data.get("rateLimits")
    if not isinstance(snapshot, dict) or snapshot.get("limitId") not in (None, "codex"):
        raise CodexError("Codex 기본 사용량 정보 없음")
    # primary/secondary 순서를 가정하지 않으며, 300분(5h)/10080분(7d) 외의 창은 무시한다.
    windows = {}
    for w in (snapshot.get("primary"), snapshot.get("secondary")):
        if not isinstance(w, dict):
            continue
        dur = w.get("windowDurationMins")
        if dur in (300, 10080):
            windows[dur] = _limit(w)
    return Status(
        windows.get(300, Limit(None, "normal", None, False)),
        windows.get(10080, Limit(None, "normal", None, False)),
        0.0,
        0.0,
        plan=snapshot.get("planType") or "",
    )


_fetch_lock = threading.Lock()
_last_status: Status | None = None
_last_fetch_wall_ts = 0.0
_next_fetch = 0.0
_backoff = 30.0


def last_fetch_timestamp() -> float:
    """마지막으로 실제 Codex RPC 조회가 성공한 벽시계 타임스탬프."""
    return _last_fetch_wall_ts


def get_status(force: bool = False) -> Status:
    """60초 메모리 캐시, 실패 시 지수 백오프(30s→60s→120s→240s→300s)."""
    global _last_status, _last_fetch_wall_ts, _next_fetch, _backoff
    with _fetch_lock:
        now = time.monotonic()
        if now < _next_fetch and _last_status is not None:
            # 수동 갱신도 오류 백오프는 준수한다.
            if not force or not _last_status.ok:
                return _last_status
        try:
            status = parse_usage(fetch_usage())
            _last_fetch_wall_ts = time.time()
            _backoff = 30.0
            delay = 60.0
        except CodexError as exc:
            status = Status(
                Limit(None, "normal", None, False),
                Limit(None, "normal", None, False),
                ok=False,
                error=str(exc),
            )
            delay = _backoff
            _backoff = min(_backoff * 2, 300.0)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, OverflowError):
            status = Status(
                Limit(None, "normal", None, False),
                Limit(None, "normal", None, False),
                ok=False,
                error="Codex 조회 실패 · 앱/CLI의 ChatGPT 로그인과 네트워크를 확인해 주세요",
            )
            delay = _backoff
            _backoff = min(_backoff * 2, 300.0)
        _next_fetch = time.monotonic() + delay
        _last_status = status
        if status.ok:
            save_cache(status)
        return status


def cache_path() -> Path:
    return config.config_dir() / "last_codex_usage.json"


def _status_to_dict(s: Status) -> dict:
    def lim(l: Limit) -> dict:
        return {
            "percent": l.percent,
            "severity": l.severity,
            "resets_at": l.resets_at.isoformat() if l.resets_at else None,
            "is_active": l.is_active,
        }

    return {
        "session": lim(s.session),
        "weekly": lim(s.weekly),
        "plan": s.plan,
    }


def _status_from_dict(d: dict) -> Status:
    def lim(x: dict) -> Limit:
        return Limit(
            x.get("percent"),
            x.get("severity", "normal"),
            models.parse_iso(x.get("resets_at")),
            x.get("is_active", True),
        )

    return Status(
        lim(d["session"]),
        lim(d["weekly"]),
        0.0,
        0.0,
        ok=True,
        plan=d.get("plan") or "",
    )


def save_cache(status: Status) -> None:
    if not status.ok:
        return
    try:
        fileio.atomic_write(
            cache_path(),
            json.dumps({"ts": time.time(), "data": _status_to_dict(status)}, ensure_ascii=False),
        )
    except OSError:
        pass


def load_cache() -> tuple[Status, float] | None:
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
        age = max(0.0, time.time() - float(data["ts"]))
        if not math.isfinite(age):
            return None
        return _status_from_dict(data["data"]), age
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


if __name__ == "__main__":
    s = get_status()
    print(f"Codex ({s.plan}): 5h={s.session.percent}%, 7d={s.weekly.percent}%")
    if not s.ok:
        print(s.error)
        raise SystemExit(1)
