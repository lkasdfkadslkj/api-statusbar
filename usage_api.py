"""usage_api.py - /usage 와 동일한 소스(Anthropic OAuth usage 엔드포인트) 조회.

로컬 로그 추정이 아니라 계정 전체의 실제 5시간/주간 사용률을 가져온다.
토큰은 ~/.claude/.credentials.json 에서 읽어 api.anthropic.com 에만 전송한다
(어디에도 저장/출력하지 않음).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

import token_store
import claude_plan

CRED_PATH = token_store.CRED_PATH
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
BETA = "oauth-2025-04-20"


def fetch_usage(force_refresh: bool = False) -> dict:
    """usage 엔드포인트 원본 JSON 반환."""
    req = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": f"Bearer {token_store.get_access_token(force_refresh)}",
            "anthropic-beta": BETA,
            "Accept": "application/json",
            "User-Agent": "claude-usage-tray/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


@dataclass
class Limit:
    percent: int | None
    severity: str          # normal | warning | ... (API 제공)
    resets_at: datetime | None
    is_active: bool


@dataclass
class Status:
    session: Limit         # 5시간 제한
    weekly: Limit          # 주간·전체 모델
    credit_used: float
    credit_limit: float
    ok: bool = True
    error: str | None = None
    retry_after: int | None = None   # 429 시 서버가 지정한 대기 초
    plan: str | None = None


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _limit_from(section: dict | None, lim: dict | None) -> Limit:
    section = section or {}
    lim = lim or {}
    pct = lim.get("percent")
    if pct is None:
        pct = section.get("utilization")
    return Limit(
        percent=None if pct is None else round(pct),
        severity=lim.get("severity", "normal"),
        resets_at=_iso(lim.get("resets_at") or section.get("resets_at")),
        is_active=bool(lim.get("is_active", True)),
    )


def get_status() -> Status:
    """파싱된 5시간/주간 사용률 반환. 실패 시 ok=False."""
    try:
        try:
            data = fetch_usage()
        except urllib.error.HTTPError as e:
            # 401 = 들고 있던 액세스 토큰이 죽음. 강제 갱신 후 딱 한 번만 재시도.
            # (그래도 401 이면 refresh 토큰까지 죽은 것 → 아래에서 재로그인 안내)
            if e.code != 401:
                raise
            data = fetch_usage(force_refresh=True)
    except token_store.AuthError as e:
        return Status(_none_limit(), _none_limit(), 0, 0,
                      ok=False, error=str(e)[:80])
    except urllib.error.HTTPError as e:
        retry = None
        if e.code == 429:
            try:
                retry = int(e.headers.get("Retry-After", "") or 0) or None
            except (ValueError, TypeError):
                retry = None
        msg = ("토큰 만료 · claude 재로그인 필요" if e.code == 401
               else f"HTTP {e.code}")
        return Status(_none_limit(), _none_limit(), 0, 0,
                      ok=False, error=msg, retry_after=retry)
    except Exception as e:
        return Status(_none_limit(), _none_limit(), 0, 0,
                      ok=False, error=str(e)[:80])

    limits = [l for l in (data.get("limits") or []) if isinstance(l, dict)]
    by_group = {l.get("group"): l for l in limits}
    session = _limit_from(data.get("five_hour"), by_group.get("session"))
    # weekly_all / weekly_scoped는 같은 group="weekly"를 사용한다.
    # 모델별 값이 전체 사용량을 덮어쓰지 않게 한다. is_active=False여도 사용량은 유효하다.
    weekly_all = next((l for l in limits
                       if l.get("kind") == "weekly_all" and not l.get("scope")), None)
    if weekly_all is None:
        # 구형 응답에는 kind / scope가 없다. 알려진 전체 항목만 사용한다.
        weekly_all = next((l for l in limits
                           if l.get("group") == "weekly"
                           and l.get("kind") in (None, "weekly")
                           and not l.get("scope")), None)
    weekly = _limit_from(data.get("seven_day"), weekly_all)

    spend = data.get("spend") or {}
    used = (spend.get("used") or {})
    limit = (spend.get("limit") or {})
    exp = used.get("exponent", 2)
    credit_used = used.get("amount_minor", 0) / (10 ** exp)
    credit_limit = limit.get("amount_minor", 0) / (10 ** limit.get("exponent", 2))

    return Status(session, weekly, credit_used, credit_limit, plan=claude_plan.read_plan())


def _none_limit() -> Limit:
    return Limit(None, "normal", None, False)


def status_to_dict(s: Status) -> dict:
    def lim(l: Limit) -> dict:
        return {"percent": l.percent, "severity": l.severity,
                "resets_at": l.resets_at.isoformat() if l.resets_at else None,
                "is_active": l.is_active}
    return {"session": lim(s.session), "weekly": lim(s.weekly),
            "credit_used": s.credit_used, "credit_limit": s.credit_limit, "plan": s.plan}


def status_from_dict(d: dict) -> Status:
    def lim(x: dict) -> Limit:
        return Limit(x.get("percent"), x.get("severity", "normal"),
                     _iso(x.get("resets_at")), x.get("is_active", True))
    return Status(lim(d["session"]), lim(d["weekly"]),
                  d.get("credit_used", 0), d.get("credit_limit", 0), plan=d.get("plan"))


if __name__ == "__main__":
    try:
        data = fetch_usage()
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.reason)
        print(e.read().decode("utf-8", "replace")[:500])
        raise SystemExit(1)
    # 토큰은 응답에 없음. 구조 확인용 출력.
    print(json.dumps(data, indent=2, ensure_ascii=False))
