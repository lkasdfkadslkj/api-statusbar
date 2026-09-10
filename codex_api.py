"""Codex App Server의 계정 사용량 조회. 인증은 Codex 본체가 관리한다.

모델 실행 없이 initialize → account/rateLimits/read만 호출한다.
캐시에는 사용률과 리셋 시각만 저장하며 자격증명은 읽거나 복사하지 않는다.
"""
from __future__ import annotations

import json
import math
import os
import queue
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import config
from usage_api import Limit, Status, status_from_dict, status_to_dict

TIMEOUT = 25
DIM_AFTER = 24 * 60 * 60


class CodexError(Exception):
    pass


def _command() -> list[str]:
    executable = shutil.which("codex.exe")
    if executable:
        return [executable, "app-server"]
    # 데스크톱 설치본: Explorer로 시작한 위젯의 PATH에 없을 수 있다.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "OpenAI" / "Codex" / "bin"
        candidates = list(root.glob("*/codex.exe"))
        if candidates:
            return [str(max(candidates, key=lambda p: p.stat().st_mtime)), "app-server"]
    # npm 설치본은 .cmd를 shell로 실행하지 않고 번들된 네이티브 exe를 찾는다.
    shim = shutil.which("codex.cmd")
    if shim:
        root = Path(shim).parent / "node_modules" / "@openai"
        candidates = list(root.glob("codex*/**/codex.exe"))
        if candidates:
            return [str(candidates[0]), "app-server"]
    raise CodexError("Codex 설치 필요 · codex login 후 재시도")


def fetch_usage() -> dict:
    """수명이 제한된 숨김 stdio 서버. 알림은 건너뛰고 요청 ID로 응답을 매칭."""
    proc = subprocess.Popen(
        _command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    messages = queue.Queue()

    def read():
        try:
            for line in proc.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            messages.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + TIMEOUT

    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def receive(request_id):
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
                # 서버 오류 원문에는 계정 정보가 들어갈 수 있으므로 노출하지 않는다.
                raise CodexError("Codex 조회 실패 · ChatGPT 로그인 확인 필요")
            return message.get("result")

    try:
        send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "api_statusbar", "version": "1.0.0"}}})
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
        proc.stdin.close()
        proc.stdout.close()


def _limit(window) -> Limit:
    if not isinstance(window, dict):
        return Limit(None, "normal", None, False)
    value = window.get("usedPercent")
    pct = None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        pct = round(max(0, min(value, 100)))
    reset = window.get("resetsAt")
    dt = None
    if isinstance(reset, (int, float)) and not isinstance(reset, bool):
        try:
            dt = datetime.fromtimestamp(reset, timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    return Limit(pct, "normal", dt, pct is not None)


def parse_usage(data: dict) -> Status:
    if not isinstance(data, dict):
        raise CodexError("Codex 사용량 응답 없음")
    buckets = data.get("rateLimitsByLimitId")
    snapshot = buckets.get("codex") if isinstance(buckets, dict) else None
    if snapshot is None:
        snapshot = data.get("rateLimits")
    if not isinstance(snapshot, dict) or snapshot.get("limitId") not in (None, "codex"):
        raise CodexError("Codex 기본 사용량 정보 없음")
    # primary/secondary 순서를 가정하지 않는다. 다른 길이의 창을 5h/7d로 오표시하지 않음.
    windows = {w.get("windowDurationMins"): w
               for w in (snapshot.get("primary"), snapshot.get("secondary"))
               if isinstance(w, dict)}
    return Status(_limit(windows.get(300)), _limit(windows.get(10080)), 0, 0,
                  plan=snapshot.get("planType") or None)


def get_status() -> Status:
    try:
        return parse_usage(fetch_usage())
    except CodexError as exc:
        error = str(exc)
    except Exception:
        error = "Codex 조회 실패 · 설치 및 로그인 확인 필요"
    return Status(_limit(None), _limit(None), 0, 0, ok=False, error=error)


def cache_path() -> Path:
    return config.config_dir() / "last_codex_usage.json"


def save_cache(status: Status) -> None:
    if not status.ok:
        return
    try:
        path = cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ts": time.time(), "data": status_to_dict(status)}),
                        encoding="utf-8")
    except OSError:
        pass


def load_cache() -> tuple[Status, float] | None:
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
        age = max(0, time.time() - float(data["ts"]))
        if not math.isfinite(age):
            return None
        return status_from_dict(data["data"]), age
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
