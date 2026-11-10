"""desktop_cache.py - Claude 데스크톱 앱이 이미 로컬에 남기는 usage 캐시를 읽는다.

Claude 데스크톱 앱은 자체 usage 폴링 결과를 아래 파일에 남긴다.
실행 중이어도 자체 트레이를 최근 열지 않으면 폴링이 중단될 수 있다:

  Windows: %APPDATA%/Claude/plan-usage-history.json
  macOS:   ~/Library/Application Support/Claude/plan-usage-history.json
  {"version":2,"samples":[{"t":<ms epoch>,"org":"<uuid>",
                            "u":{"fh":<5h %>,"sd":<7d %>}}, ...]}

이 파일을 읽기만 하면 우리가 엔드포인트를 직접 호출할 필요가 없다.
캐시 읽기 자체는 API를 호출하지 않는다. 샘플 시각으로 신선도를 판단한다.

캐시가 오래되면 tray.py가 usage_api.py로 폴백한다.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from usage_api import Limit, Status
import claude_plan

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

# 앱이 실행 중이어도 트레이를 열지 않으면 캐시 폴링이 중단될 수 있다.
# 다른 기기의 사용량도 변하므로 10분 뒤에는 API 조회를 시도한다.
STALE_AFTER = 10 * 60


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

    이 파일엔 fh/sd 퍼센트만 있고 리셋 시각이 없다. 과거엔 "다음 5시간
    정시"로 근사했지만 실제 5시간 창은 세션 시작 시점 기준 롤링이라
    최대 1시간 반 넘게 틀렸다(실측). 잘못된 값을 보여주느니 5h/7d 둘 다
    resets_at=None 으로 두고, 정확한 값이 필요하면 usage_api.py(서버가
    직접 알려주는 진짜 resets_at)를 쓴다.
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

    session = Limit(fh, _sev(fh), None, True)
    weekly = Limit(sd, _sev(sd), None, False)
    plan = claude_plan.read_plan(last["org"]) if last.get("org") else None
    return Status(session, weekly, 0.0, 0.0, ok=True, plan=plan), age


if __name__ == "__main__":
    r = read_latest()
    if r is None:
        print("캐시 없음/파싱 실패 - Claude 데스크톱 앱이 한 번도 안 켜졌을 수 있음")
    else:
        s, age = r
        print(f"5h: {s.session.percent}% | 7d: {s.weekly.percent}% "
              f"| 샘플 나이: {age:.0f}초 {'(신선)' if age < STALE_AFTER else '(오래됨→폴백 필요)'}")
