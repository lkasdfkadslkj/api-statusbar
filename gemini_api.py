"""gemini_api.py - Gemini 사용량(5시간/주간 쿼터) 조회 모듈 (Windows).

Google Antigravity의 로컬 language_server 프로세스(LanguageServerService)와
통신하여 Gemini Models의 쿼터 잔여량 및 리셋 시각을 조회합니다.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

# Windows에서 콘솔 창 깜빡임 방지 플래그
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


@dataclass
class Limit:
    percent: int | None          # 사용 퍼센트 (0~100)
    severity: str                # normal | warning | critical
    resets_at: datetime | None   # 리셋 예정 시각 (UTC)
    is_active: bool = True
    reset_str: str | None = None # e.g. "3시간 51분 후", "6일 22시간 후"


@dataclass
class Status:
    session: Limit               # 5시간 제한 (Five Hour Limit)
    weekly: Limit                # 주간 제한 (Weekly Limit)
    credit_used: float = 0.0
    credit_limit: float = 0.0
    ok: bool = True
    error: str | None = None
    retry_after: int | None = None
    plan: str | None = None      # 구독 이름 (예: "Google AI Pro")


# language_server 연결 캐시 (csrf_token, port)
_ls_cache: dict[str, any] = {"csrf": None, "port": None, "checked_at": 0.0}


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def format_reset_delta(dt: datetime | None) -> str | None:
    """리셋 시각까지 남은 시간을 'N일 N시간 후' 또는 'N시간 N분 후' 문자열로 포맷."""
    if dt is None:
        return None
    now = datetime.now(timezone.utc)
    diff = dt - now
    total_seconds = int(diff.total_seconds())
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


def _sev(pct: int | None) -> str:
    """사용 퍼센트(%) 기준 심각도."""
    if pct is None:
        return "normal"
    if pct >= 95:
        return "critical"
    if pct >= 75:
        return "warning"
    return "normal"


def _none_limit() -> Limit:
    return Limit(None, "normal", None, False, None)


def _discover_language_server() -> tuple[str | None, int | None]:
    """실행 중인 language_server 프로세스에서 CSRF 토큰과 수신 포트를 자동 탐지."""
    pid: str | None = None
    csrf: str | None = None

    # 1. 프로세스 및 CSRF 토큰 탐색 (PowerShell CIM 쿼리)
    try:
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            'Get-CimInstance Win32_Process -Filter "name like \'language_server%\'" | ForEach-Object { "$($_.ProcessId)::$($_.CommandLine)" }',
        ]
        out = subprocess.check_output(
            cmd,
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        for line in out.splitlines():
            line = line.strip()
            if not line or "::" not in line:
                continue
            p_id, cmdline = line.split("::", 1)
            m_csrf = re.search(r"--csrf_token\s+([a-zA-Z0-9\-]+)", cmdline)
            if m_csrf:
                pid = p_id.strip()
                csrf = m_csrf.group(1).strip()
                break
    except Exception:
        pass

    if not pid or not csrf:
        return None, None

    # 2. 리스닝 포트 탐색 (netstat -ano -p tcp)
    ports: list[int] = []
    try:
        ns_out = subprocess.check_output(
            ["netstat", "-ano", "-p", "tcp"],
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        # 예: TCP    127.0.0.1:51154        0.0.0.0:0              LISTENING       11700
        for l in ns_out.splitlines():
            if "LISTENING" in l and l.strip().endswith(pid):
                m_port = re.search(r":(\d+)\s+.*LISTENING", l)
                if m_port:
                    p = int(m_port.group(1))
                    if p not in ports:
                        ports.append(p)
    except Exception:
        pass

    # 3. Quota Summary RPC 엔드포인트에 핑을 보내 올바른 포트 검증
    for port in ports:
        url = f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
        req = urllib.request.Request(
            url,
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-codeium-csrf-token": csrf,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if resp.status == 200:
                    return csrf, port
        except Exception:
            continue

    return csrf, None


def fetch_quota_summary(force_refresh: bool = True) -> dict:
    """LanguageServerService 에서 Quota Summary JSON 조회.
    force_refresh=True 일 때 언어 서버 내부 캐시를 우회하고 최신 쿼터를 백엔드에서 즉시 강제 갱신합니다.
    """
    csrf = _ls_cache.get("csrf")
    port = _ls_cache.get("port")

    if not csrf or not port:
        csrf, port = _discover_language_server()
        if csrf and port:
            _ls_cache["csrf"] = csrf
            _ls_cache["port"] = port

    if not csrf or not port:
        raise RuntimeError("Antigravity Language Server를 찾을 수 없습니다.")

    url = f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
    body = json.dumps({"forceRefresh": force_refresh}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": csrf,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        # 캐시된 포트/토큰이 변경되었을 수 있으므로 1회 재탐지
        _ls_cache["csrf"] = None
        _ls_cache["port"] = None
        csrf, port = _discover_language_server()
        if csrf and port:
            _ls_cache["csrf"] = csrf
            _ls_cache["port"] = port
            url = f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
            req2 = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-codeium-csrf-token": csrf,
                },
                method="POST",
            )
            with urllib.request.urlopen(req2, timeout=5) as resp2:
                return json.loads(resp2.read().decode("utf-8"))
        raise e


def parse_plan(data: dict) -> str | None:
    """화면용 구독 이름 우선. 모델/내부 tier 코드로 플랜을 추정하지 않는다."""
    status = data.get("userStatus")
    if not isinstance(status, dict):
        return None
    tier = status.get("userTier")
    name = tier.get("name") if isinstance(tier, dict) else None
    if not isinstance(name, str) or not name.strip():
        plan_status = status.get("planStatus")
        info = plan_status.get("planInfo") if isinstance(plan_status, dict) else None
        name = info.get("planName") if isinstance(info, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def fetch_plan() -> str | None:
    """성공한 쿼터 조회와 동일한 로컬 서버/계정을 사용. 플랜 조회 실패는 쿼터 조회와 분리한다."""
    csrf, port = _ls_cache.get("csrf"), _ls_cache.get("port")
    if not csrf or not port:
        return None
    url = f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/GetUserStatus"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": csrf,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return parse_plan(json.loads(resp.read().decode("utf-8")))
    except Exception:
        return None


def get_status(force_refresh: bool = True) -> Status:
    """Gemini 5시간 / 주간 잔여 쿼터 상태 반환. 실패 시 ok=False."""
    try:
        data = fetch_quota_summary(force_refresh=force_refresh)
    except Exception as e:
        return Status(_none_limit(), _none_limit(), ok=False, error=str(e)[:80])

    resp = data.get("response") or {}
    groups = resp.get("groups") or []

    # "Gemini Models" 그룹 우선 탐색
    target_group = None
    for g in groups:
        name = g.get("displayName", "")
        if "Gemini" in name:
            target_group = g
            break
    if not target_group and groups:
        target_group = groups[0]

    if not target_group:
        return Status(_none_limit(), _none_limit(), ok=False, error="Gemini 쿼터 그룹 없음")

    buckets = target_group.get("buckets") or []
    session_lim = _none_limit()
    weekly_lim = _none_limit()

    for b in buckets:
        window = b.get("window", "")
        bid = b.get("bucketId", "")
        dname = b.get("displayName", "")

        rem_frac = b.get("remainingFraction")
        # 잔여량(remainingFraction)을 사용량(%)으로 변환 (100 - 잔여량)
        pct = max(0, min(100, round((1.0 - rem_frac) * 100))) if rem_frac is not None else None
        resets_at = _iso(b.get("resetTime"))
        reset_str = format_reset_delta(resets_at)

        lim = Limit(
            percent=pct,
            severity=_sev(pct),
            resets_at=resets_at,
            is_active=not b.get("disabled", False),
            reset_str=reset_str,
        )

        if window == "5h" or "5h" in bid or "5-hour" in dname.lower() or "five" in dname.lower():
            session_lim = lim
        elif window == "weekly" or "weekly" in bid or "week" in dname.lower():
            weekly_lim = lim

    return Status(session=session_lim, weekly=weekly_lim, credit_used=0.0, credit_limit=0.0, ok=True, plan=fetch_plan())


def status_to_dict(s: Status) -> dict:
    return {
        "session": {
            "percent": s.session.percent,
            "severity": s.session.severity,
            "resets_at": s.session.resets_at.isoformat() if s.session.resets_at else None,
            "is_active": s.session.is_active,
            "reset_str": s.session.reset_str,
        },
        "weekly": {
            "percent": s.weekly.percent,
            "severity": s.weekly.severity,
            "resets_at": s.weekly.resets_at.isoformat() if s.weekly.resets_at else None,
            "is_active": s.weekly.is_active,
            "reset_str": s.weekly.reset_str,
        },
        "credit_used": s.credit_used,
        "credit_limit": s.credit_limit,
        "ok": s.ok,
        "error": s.error,
        "plan": s.plan,
    }


def status_from_dict(d: dict) -> Status:
    sess = d.get("session") or {}
    week = d.get("weekly") or {}
    return Status(
        session=Limit(
            percent=sess.get("percent"),
            severity=sess.get("severity", "normal"),
            resets_at=_iso(sess.get("resets_at")),
            is_active=sess.get("is_active", True),
            reset_str=sess.get("reset_str"),
        ),
        weekly=Limit(
            percent=week.get("percent"),
            severity=week.get("severity", "normal"),
            resets_at=_iso(week.get("resets_at")),
            is_active=week.get("is_active", True),
            reset_str=week.get("reset_str"),
        ),
        credit_used=d.get("credit_used", 0.0),
        credit_limit=d.get("credit_limit", 0.0),
        ok=d.get("ok", True),
        error=d.get("error"),
        plan=d.get("plan"),
    )


if __name__ == "__main__":
    print("Discovering language server...")
    s = get_status()
    print("Gemini Status ok:", s.ok)
    if s.ok:
        print(f"5h Limit: {s.session.percent}% (Reset: {s.session.reset_str})")
        print(f"Weekly Limit: {s.weekly.percent}% (Reset: {s.weekly.reset_str})")
    else:
        print("Error:", s.error)
