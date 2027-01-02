"""models.py - 서비스(Claude / Gemini / Codex) 공용 사용량 데이터 모델과 표시용 유틸.

각 서비스 모듈은 Status 를 상속해 SERVICE 이름만 붙인 하위 클래스를 쓴다.
메인 앱은 그 클래스로 "다른 서비스의 늦게 도착한 응답"을 걸러낸다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import ClassVar


@dataclass
class Limit:
    percent: int | None = None       # 사용한 비율(0~100)
    severity: str = "normal"         # normal | warning | critical (Claude 는 API 값)
    resets_at: datetime | None = None
    is_active: bool = True
    reset_str: str | None = None     # resets_at 을 모를 때 캐시에 남아 있던 리셋 문구(Gemini)


@dataclass
class Status:
    session: Limit                   # 5시간 제한
    weekly: Limit                    # 주간 제한
    credit_used: float = 0.0
    credit_limit: float = 0.0
    ok: bool = True
    error: str | None = None
    retry_after: int | None = None   # 429 시 서버가 지정한 대기 초
    plan: str | None = None
    account: str | None = None       # 로그인 계정 식별용 비가역 해시(Gemini)

    SERVICE: ClassVar[str] = ""


def none_limit() -> Limit:
    """값을 모르는(조회 실패·미사용) 한도."""
    return Limit(None, "normal", None, False)


def severity(pct: int | None) -> str:
    """사용 퍼센트(%) 기준 심각도."""
    if pct is None:
        return "normal"
    if pct >= 90:
        return "critical"
    if pct >= 75:
        return "warning"
    return "normal"


def parse_iso(s: str | None) -> datetime | None:
    """ISO 8601 문자열을 시간대가 있는 datetime 으로. 시간대가 없으면 UTC 로 본다."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_reset_iso(s: str | None) -> datetime | None:
    """parse_iso 와 같되, 미사용 구간의 초기값(1970-01-01)은 리셋 시각이 아니므로 버린다."""
    dt = parse_iso(s)
    return None if dt is None or dt.year <= 1970 else dt


def format_reset_delta(dt: datetime | None) -> str | None:
    """Claude / Gemini 리셋까지 남은 시간: 'N일 N시간 후' / 'N시간 N분 후' / 'N분 후'."""
    if dt is None:
        return None
    total_seconds = int((dt - datetime.now(timezone.utc)).total_seconds())
    if total_seconds <= -60:
        return "리셋 경과"
    if total_seconds <= 0:
        return "곧 리셋"

    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60

    if days > 0:
        return f"{days}일 {hours}시간 후"
    if hours > 0:
        return f"{hours}시간 {minutes}분 후"
    if minutes > 0:
        return f"{minutes}분 후"
    return f"{total_seconds}초 후"


def format_reset_compact(dt: datetime | None) -> str:
    """Codex 리셋까지 남은 시간: 0인 단위는 빼고 분 단위 올림('3일 1분 후', '2시간 후')."""
    if dt is None:
        return ""
    minutes = max(0, math.ceil((dt - datetime.now(timezone.utc)).total_seconds() / 60))
    if not minutes:
        return "리셋 대기 중"
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts = ([f"{days}일"] if days else []) + ([f"{hours}시간"] if hours else [])
    if minutes or not parts:
        parts.append(f"{minutes}분")
    return " ".join(parts) + " 후"
