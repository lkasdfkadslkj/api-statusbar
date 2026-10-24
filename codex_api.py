"""ChatGPT 구독의 Codex 한도. 공식 app-server RPC로 로그인/토큰 갱신을 위임한다.

토큰을 직접 읽거나 저장하지 않으며 대화 생성/모델 호출 없이 한도만 조회한다.
"""
from __future__ import annotations

import json
import math
import os
import select
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class Limit:
    percent: int | None = None
    resets_at: datetime | None = None

    @property
    def reset_str(self):
        if self.resets_at is None:
            return ""
        minutes = max(0, math.ceil((self.resets_at - datetime.now(timezone.utc)).total_seconds() / 60))
        if not minutes:
            return "리셋 대기 중"
        days, minutes = divmod(minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        parts = ([f"{days}일"] if days else []) + ([f"{hours}시간"] if hours else [])
        if minutes or not parts:
            parts.append(f"{minutes}분")
        return " ".join(parts) + " 후"


@dataclass
class Status:
    session: Limit
    weekly: Limit
    plan: str = ""
    ok: bool = True
    error: str | None = None


def find_codex():
    candidates = [os.environ.get("CODEX_BINARY"), shutil.which("codex")]
    for root in (Path('/Applications'), Path.home() / 'Applications'):
        for app in ('Codex.app', 'ChatGPT.app'):
            # 최신 ChatGPT 앱은 codex-cli/bin/ 아래로, 구버전은 Resources/ 바로 아래에 둔다.
            candidates.append(str(root / app / 'Contents/Resources/codex-cli/bin/codex'))
            candidates.append(str(root / app / 'Contents/Resources/codex'))
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError("Codex 앱 또는 CLI를 설치하고 ChatGPT 계정으로 로그인해 주세요")


def fetch_usage(timeout=20):
    # 별도 연결의 수명은 조회 한 번으로 제한. 사용자의 Codex 프로세스는 건드리지 않는다.
    p = subprocess.Popen([find_codex(), 'app-server'], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    def send(message):
        p.stdin.write((json.dumps(message) + '\n').encode())
        p.stdin.flush()
    try:
        send({'id': 1, 'method': 'initialize', 'params': {
            'clientInfo': {'name': 'api_statusbar', 'version': '1.0.0'}}})
        buffer = b''
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not select.select([p.stdout], [], [], min(1, max(0, deadline - time.monotonic())))[0]:
                continue
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError('Codex 연결이 종료되었습니다')
            buffer += chunk
            while b'\n' in buffer:
                line, buffer = buffer.split(b'\n', 1)
                message = json.loads(line)
                if message.get('id') not in (1, 2):
                    continue
                if 'error' in message:
                    # 서버 오류 원문에는 계정 정보가 포함될 수 있어 UI에 그대로 노출하지 않는다.
                    raise RuntimeError('Codex 한도 조회 실패 · ChatGPT 로그인 상태를 확인해 주세요')
                if message['id'] == 1:
                    send({'method': 'initialized'})
                    send({'id': 2, 'method': 'account/rateLimits/read'})
                else:
                    return message['result']
        raise RuntimeError('Codex 사용량 조회 시간 초과')
    finally:
        if p.poll() is None:
            p.terminate()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        p.stdin.close()
        p.stdout.close()


def parse_usage(data):
    buckets = data.get('rateLimitsByLimitId')
    bucket = buckets.get('codex') if isinstance(buckets, dict) else data.get('rateLimits')
    if not isinstance(bucket, dict):
        raise ValueError('Codex 사용량 한도가 제공되지 않습니다')
    windows = {}
    for name in ('primary', 'secondary'):
        value = bucket.get(name)
        if not isinstance(value, dict):
            continue
        duration = value.get('windowDurationMins')
        if duration not in (300, 10080):
            continue
        pct = value.get('usedPercent')
        if pct is not None and (isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct)):
            raise ValueError('Codex 사용률 응답 형식 오류')
        reset = value.get('resetsAt')
        windows[duration] = Limit(None if pct is None else round(max(0, min(100, pct))),
                                 datetime.fromtimestamp(reset, timezone.utc) if reset is not None else None)
    return Status(windows.get(300, Limit()), windows.get(10080, Limit()), bucket.get('planType') or '')


_fetch_lock = threading.Lock()
_last_status = None
_next_fetch = 0.0
_backoff = 30.0


def get_status(force=False):
    """60초 메모리 캐시, 실패 시 최대 5분 백오프. 실패를 0%로 표시하지 않는다."""
    global _last_status, _next_fetch, _backoff
    with _fetch_lock:
        if time.monotonic() < _next_fetch and _last_status is not None:
            # 수동 갱신도 오류 백오프는 준수한다.
            if not force or not _last_status.ok:
                return _last_status
        try:
            status = parse_usage(fetch_usage())
            _backoff = 30.0
            delay = 60.0
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, OverflowError):
            status = Status(Limit(), Limit(), ok=False,
                            error='Codex 조회 실패 · 앱/CLI의 ChatGPT 로그인과 네트워크를 확인해 주세요')
            delay = _backoff
            _backoff = min(_backoff * 2, 300.0)
        _next_fetch = time.monotonic() + delay
        _last_status = status
        return status


if __name__ == '__main__':
    s = get_status()
    print(f'Codex ({s.plan}): 5h={s.session.percent}%, 7d={s.weekly.percent}%')
    if not s.ok:
        print(s.error)
        raise SystemExit(1)
