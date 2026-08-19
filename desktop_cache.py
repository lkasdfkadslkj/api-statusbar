"""desktop_cache.py - Claude 데스크톱 앱이 이미 로컬에 남기는 usage 캐시를 읽는다.

Claude 데스크톱 앱(트레이의 GUI 버전)은 켜져 있는 동안 자체적으로
usage 엔드포인트를 5분(300초)마다 폴링해 아래 파일에 이력을 남긴다:

  Windows: %APPDATA%/Claude/plan-usage-history.json
  macOS:   ~/Library/Application Support/Claude/plan-usage-history.json
  {"version":2,"samples":[{"t":<ms epoch>,"org":"<uuid>",
                            "u":{"fh":<5h %>,"sd":<7d %>}}, ...]}

이 파일을 읽기만 하면 우리가 엔드포인트를 직접 호출할 필요가 없다.
API 호출 0회, rate limit 걱정 없음, 데스크톱 앱이 갱신하는 주기(~5분)로 신선.

데스크톱 앱이 꺼져 있으면 파일이 갱신되지 않는다 - 그 경우 taskbar.py 가
usage_api.py 로 폴백한다(오래된 샘플로 판단).
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from usage_api import Limit, Status

def _cache_path() -> Path:
    """Claude 데스크톱 앱의 usage 캐시 파일 경로.

    macOS: ~/Library/Application Support/Claude/plan-usage-history.json
    Windows: %APPDATA%\\Claude\\plan-usage-history.json
    (AppData/Roaming 을 하드코딩하지 않는다. 로밍 프로파일이 다른 위치로
    리다이렉트된 환경에서 config.py(%APPDATA% 사용)와 어긋나는 것을 막는다.)
    """
    if sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "Claude" / "plan-usage-history.json"


CACHE_PATH = _cache_path()

# 이보다 오래되면 데스크톱 앱이 꺼진 것으로 보고 API 폴백을 '시도'하는 기준.
# (유휴/절전 중엔 이 기기 사용량이 안 늘므로 값은 그대로 유효 → 넉넉히 60분)
STALE_AFTER = 60 * 60
# 이보다 오래된 값만 '오래됨'으로 흐리게(dim) 표시. 5시간 창이 리셋됐을 수 있는
# 구간부터는 값이 실제와 다를 수 있으므로 그때만 신뢰도를 낮춰 보여준다.
DIM_AFTER = 3 * 60 * 60


TAIL_BYTES = 4096   # 마지막 샘플 하나를 담기에 충분한 꼬리 크기


def _last_sample_from_tail(path: Path) -> dict | None:
    """파일 꼬리만 읽어 마지막 샘플 하나를 파싱한다.

    이 파일은 데스크톱 앱이 5분마다 append 하므로 장기적으로 수만 개까지 커진다.
    우리가 필요한 건 마지막 샘플 하나뿐이라 매번 전체를 JSON 파싱하는 건 낭비다.
    찾지 못하면 None 을 반환하고, 호출자가 전체 파싱으로 폴백한다
    (파일 포맷이 바뀌어도 안전).
    """
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        tail = f.read().decode("utf-8", "ignore")
    # '{' 위치를 오른쪽부터 훑으며 raw_decode 로 그 지점에서 시작하는 객체 하나만
    # 파싱한다(뒤에 남은 ']}' 같은 잔여물은 raw_decode 가 무시).
    # 안쪽의 {"fh":..,"sd":..} 를 먼저 만나므로 'u' 키를 가진 객체까지 계속 진행한다.
    dec = json.JSONDecoder()
    for start in range(len(tail) - 1, -1, -1):
        if tail[start] != "{":
            continue
        try:
            obj, _ = dec.raw_decode(tail[start:])
        except ValueError:
            continue                 # 꼬리에서 잘린 불완전한 객체
        if isinstance(obj, dict) and "u" in obj:
            return obj
    return None


def _sev(pct: int | None) -> str:
    if pct is None:
        return "normal"
    if pct >= 90:
        return "critical"
    if pct >= 75:
        return "warning"
    return "normal"


def read_latest() -> tuple[Status, float] | None:
    """(Status, 샘플 나이(초)) 반환. 파일 없거나 파싱 실패면 None.

    resets_at 은 이 파일에 없으므로 5h는 다음 정시, 7d는 제공하지 않음(None).
    """
    last = None
    try:
        last = _last_sample_from_tail(CACHE_PATH)
    except OSError:
        return None
    except Exception:
        last = None            # 꼬리 파싱 실패 → 아래 전체 파싱으로 폴백
    if last is None:
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        samples = data.get("samples")
        if not isinstance(samples, list) or not samples:
            return None
        if not isinstance(samples[-1], dict):
            return None
        last = samples[-1]
    u = last.get("u") or {}
    if not isinstance(u, dict):
        return None
    fh, sd = u.get("fh"), u.get("sd")
    if fh is None and sd is None:
        return None
    try:
        ts_s = float(last.get("t", 0)) / 1000
    except (TypeError, ValueError):
        return None
    if ts_s <= 0:
        return None
    age = time.time() - ts_s

    # 5h 리셋 시각은 이 파일에 없다: 관측 시각 기준 다음 5시간 정시로 근사.
    obs = datetime.fromtimestamp(ts_s, tz=timezone.utc)
    next_reset = obs.replace(minute=0, second=0, microsecond=0)
    while next_reset <= obs:
        next_reset += timedelta(hours=1)
    # 5시간 배수 정시로 맞춤(대략적 근사, 실제 창 경계와 다를 수 있음)
    hours_to_add = (5 - next_reset.hour % 5) % 5
    session_reset = next_reset + timedelta(hours=hours_to_add)

    session = Limit(fh, _sev(fh), session_reset, True)
    weekly = Limit(sd, _sev(sd), None, False)
    return Status(session, weekly, 0.0, 0.0, ok=True), age


if __name__ == "__main__":
    r = read_latest()
    if r is None:
        print("캐시 없음/파싱 실패 - Claude 데스크톱 앱이 한 번도 안 켜졌을 수 있음")
    else:
        s, age = r
        print(f"5h: {s.session.percent}% | 7d: {s.weekly.percent}% "
              f"| 샘플 나이: {age:.0f}초 {'(신선)' if age < STALE_AFTER else '(오래됨→폴백 필요)'}")
