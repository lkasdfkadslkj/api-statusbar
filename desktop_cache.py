"""desktop_cache.py - Claude 데스크톱 앱이 이미 로컬에 남기는 usage 캐시를 읽는다.

Claude 데스크톱 앱(트레이의 GUI 버전)은 켜져 있는 동안 자체적으로
usage 엔드포인트를 5분(300초)마다 폴링해 아래 파일에 이력을 남긴다:

  %APPDATA%/Claude/plan-usage-history.json
  {"version":2,"samples":[{"t":<ms epoch>,"org":"<uuid>",
                            "u":{"fh":<5h %>,"sd":<7d %>}}, ...]}

이 파일을 읽기만 하면 우리가 엔드포인트를 직접 호출할 필요가 없다.
API 호출 0회, rate limit 걱정 없음, 데스크톱 앱이 갱신하는 주기(~5분)로 신선.

데스크톱 앱이 꺼져 있으면 파일이 갱신되지 않는다 - 그 경우 taskbar.py 가
usage_api.py 로 폴백한다(오래된 샘플로 판단).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from usage_api import Limit, Status

CACHE_PATH = (Path.home() / "AppData" / "Roaming" / "Claude"
              / "plan-usage-history.json")

# 이보다 오래되면 데스크톱 앱이 꺼진 것으로 보고 API 폴백을 '시도'하는 기준.
# (유휴/절전 중엔 이 기기 사용량이 안 늘므로 값은 그대로 유효 → 넉넉히 60분)
STALE_AFTER = 60 * 60
# 이보다 오래된 값만 '오래됨'으로 흐리게(dim) 표시. 5시간 창이 리셋됐을 수 있는
# 구간부터는 값이 실제와 다를 수 있으므로 그때만 신뢰도를 낮춰 보여준다.
DIM_AFTER = 3 * 60 * 60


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
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    samples = data.get("samples") or []
    if not samples:
        return None
    last = samples[-1]
    u = last.get("u") or {}
    fh, sd = u.get("fh"), u.get("sd")
    if fh is None and sd is None:
        return None
    ts_s = last.get("t", 0) / 1000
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
