"""gemini_api.py - Gemini 사용량(5시간 / 주간 쿼터) 조회 모듈.

1순위: 공식 Antigravity CLI (`agy`)의 문서화된 `statusLine` JSON 페이로드(`quota`, `plan_tier`, `email`)를
      임시 세션(`--settings`, 프롬프트 미전송·토큰 소모 0)으로 조회한다.
2순위: `agy` 미설치 환경에서는 기존 로컬 `language_server` RPC(`--csrf_token` 제공 시)로 폴백한다.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import select
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

if sys.platform != "win32":
    import fcntl
    import pty
    import termios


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
    plan: str | None = None
    account: str | None = None   # 로그인 계정 식별용 비가역 해시 (원문 이메일 미저장)


# language_server 연결 캐시 (csrf_token, port)
_ls_cache: dict[str, any] = {"csrf": None, "port": None, "checked_at": 0.0}
_last_discover_error: str | None = None


def _hash_account(email: str | None) -> str | None:
    if not isinstance(email, str) or not email.strip():
        return None
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        # 미사용 구간의 초기값(1970-01-01T00:00:00Z)은 활성 리셋 시각이 아님
        if dt.year <= 1970:
            return None
        return dt
    except ValueError:
        return None


def format_reset_delta(dt: datetime | None) -> str | None:
    """리셋 시각까지 남은 시간을 'N일 N시간 후' 또는 'N시간 N분 후' 문자열로 포맷."""
    if dt is None:
        return None
    now = datetime.now(timezone.utc)
    diff = dt - now
    total_seconds = int(diff.total_seconds())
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


def _sev(pct: int | None) -> str:
    """사용 퍼센트(%) 기준 심각도."""
    if pct is None:
        return "normal"
    if pct >= 90:
        return "critical"
    if pct >= 75:
        return "warning"
    return "normal"


def _none_limit() -> Limit:
    return Limit(None, "normal", None, False, None)


def find_agy() -> str | None:
    """설치된 공식 Antigravity CLI (`agy`) 실행 파일 경로 탐색."""
    candidates = [
        os.environ.get("AGY_BINARY"),
        shutil.which("agy"),
        str(Path.home() / ".local" / "bin" / "agy"),
        "/opt/homebrew/bin/agy",
        "/usr/local/bin/agy",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def fetch_agy_statusline(timeout: float = 12.0) -> dict:
    """공식 `agy --settings` 임시 세션의 `statusLine` JSON에서 쿼터·플랜·계정을 조회.

    프롬프트를 전송하지 않으므로 모델 토큰 소모가 0이며, 사용자 `settings.json`이나
    `~/.gemini/antigravity-cli/log`에 파일을 남기지 않는다.
    """
    if sys.platform == "win32":
        raise FileNotFoundError("Windows에서는 agy PTY 조회를 지원하지 않습니다.")
    agy_bin = find_agy()
    if not agy_bin:
        raise FileNotFoundError("agy CLI가 설치되어 있지 않습니다.")

    with tempfile.TemporaryDirectory(prefix="agy_quota_") as td:
        out_file = os.path.join(td, "status.jsonl")
        log_file = os.path.join(td, "cli.log")
        sh_cmd = "(cat; printf '\\n') >> " + shlex.quote(out_file) + "; printf 'ok\\n'"
        settings = json.dumps({
            "statusLine": {"type": "command", "command": sh_cmd},
            "trustedWorkspaces": [td],
            "showTips": False,
            "showFeedbackSurvey": False,
        })

        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        except OSError:
            pass
        env = dict(os.environ, TERM="xterm-256color", NO_COLOR="1")
        proc = subprocess.Popen(
            [agy_bin, "--log-file", log_file, "--settings", settings],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=td,
            env=env,
            close_fds=True,
        )
        os.close(slave)

        start = time.monotonic()
        best_obj: dict | None = None
        last_obj: dict | None = None
        first_quota_at: float | None = None
        sent_usage = False
        read_offset = 0

        try:
            while time.monotonic() - start < timeout:
                r, _, _ = select.select([master], [], [], 0.2)
                if r:
                    try:
                        chunk = os.read(master, 8192)
                        if not chunk and proc.poll() is not None:
                            break
                    except OSError:
                        break

                if os.path.exists(out_file):
                    try:
                        with open(out_file, "r", encoding="utf-8", errors="ignore") as f:
                            f.seek(read_offset)
                            new_text = f.read()
                            if new_text.endswith("\n"):
                                read_offset = f.tell()
                                lines = new_text.splitlines()
                            else:
                                last_nl = new_text.rfind("\n")
                                if last_nl >= 0:
                                    complete = new_text[: last_nl + 1]
                                    read_offset += len(complete.encode("utf-8"))
                                    lines = complete.splitlines()
                                else:
                                    lines = []
                    except OSError:
                        lines = []

                    for line in lines:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        last_obj = obj
                        q = obj.get("quota")
                        if isinstance(q, dict) and q:
                            best_obj = obj
                            if first_quota_at is None:
                                first_quota_at = time.monotonic()
                            if obj.get("plan_tier"):
                                break

                if best_obj is not None:
                    if best_obj.get("plan_tier") or (time.monotonic() - (first_quota_at or start) >= 2.5):
                        break
                else:
                    elapsed = time.monotonic() - start
                    if (
                        last_obj is not None
                        and last_obj.get("agent_state") == "authenticating"
                        and not last_obj.get("email")
                        and elapsed >= 5.0
                    ):
                        break
                    if elapsed >= 4.0 and not sent_usage:
                        try:
                            os.write(master, b"/usage\r")
                        except OSError:
                            pass
                        sent_usage = True
        finally:
            if proc.poll() is None:
                try:
                    os.write(master, b"\x04\x04")
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            try:
                os.close(master)
            except OSError:
                pass

        if best_obj is not None:
            return best_obj
        if last_obj is not None and (
            last_obj.get("agent_state") == "authenticating" or not last_obj.get("email")
        ):
            raise RuntimeError("Antigravity 로그인 필요 · 터미널에서 agy 실행 후 로그인해 주세요")
        raise RuntimeError("Antigravity CLI 쿼터 조회 시간 초과")


def parse_statusline_quota(data: dict) -> Status:
    """공식 `agy` statusLine JSON의 `quota`, `plan_tier`, `email` 파싱."""
    quota = data.get("quota")
    if not isinstance(quota, dict) or not quota:
        return Status(_none_limit(), _none_limit(), ok=False, error="Gemini 쿼터 항목 없음")

    session_lim = _none_limit()
    weekly_lim = _none_limit()
    saw_gemini = False

    for bid, b in quota.items():
        if not isinstance(b, dict):
            continue
        key_low = str(bid).lower()
        if not key_low.startswith("gemini"):
            continue
        saw_gemini = True

        if b.get("disabled"):
            lim = _none_limit()
        else:
            rem_frac = b.get("remaining_fraction")
            valid = (
                isinstance(rem_frac, (int, float))
                and not isinstance(rem_frac, bool)
                and math.isfinite(rem_frac)
            )
            pct = max(0, min(100, round((1.0 - float(rem_frac)) * 100))) if valid else None
            resets_at = _iso(b.get("reset_time"))
            lim = Limit(
                percent=pct,
                severity=_sev(pct),
                resets_at=resets_at,
                is_active=True,
                reset_str=format_reset_delta(resets_at),
            )

        if "5h" in key_low or "five" in key_low or "session" in key_low:
            session_lim = lim
        elif "week" in key_low or "7d" in key_low:
            weekly_lim = lim

    if not saw_gemini:
        return Status(_none_limit(), _none_limit(), ok=False, error="Gemini 쿼터 그룹 없음")

    raw_plan = data.get("plan_tier")
    plan = raw_plan.strip() if isinstance(raw_plan, str) and raw_plan.strip() else None
    account = _hash_account(data.get("email"))
    return Status(
        session=session_lim,
        weekly=weekly_lim,
        credit_used=0.0,
        credit_limit=0.0,
        ok=True,
        plan=plan,
        account=account,
    )


def _discover_language_server() -> tuple[str | None, int | None]:
    """실행 중인 language_server 프로세스에서 CSRF 토큰과 수신 포트를 자동 탐지."""
    global _last_discover_error
    _last_discover_error = None
    try:
        out = subprocess.check_output(["ps", "-A", "-o", "pid,command"], timeout=3).decode("utf-8")
    except Exception:
        _last_discover_error = "Antigravity Language Server를 찾을 수 없습니다."
        return None, None

    pid = None
    csrf = None
    saw_ls = False
    for line in out.splitlines():
        if "language_server" in line and "python" not in line:
            saw_ls = True
            if "--csrf_token" in line:
                m_pid = re.match(r"\s*(\d+)", line)
                m_csrf = re.search(r"--csrf_token\s+([a-zA-Z0-9\-]+)", line)
                if m_pid and m_csrf:
                    pid = m_pid.group(1)
                    csrf = m_csrf.group(1)
                    break

    if not pid or not csrf:
        _last_discover_error = (
            "Antigravity 로컬 서버 미지원(--csrf_token 없음) · agy CLI를 설치해 주세요"
            if saw_ls
            else "Antigravity Language Server를 찾을 수 없습니다."
        )
        return None, None

    try:
        lsof_out = subprocess.check_output(["lsof", "-Pan", "-p", pid, "-i"], timeout=3).decode("utf-8")
    except subprocess.CalledProcessError as e:
        lsof_out = e.output.decode("utf-8") if e.output else ""
    except Exception:
        lsof_out = ""

    ports: list[int] = []
    for l in lsof_out.splitlines():
        m_port = re.search(r":(\d+)\s+\(LISTEN\)", l)
        if m_port:
            p = int(m_port.group(1))
            if p not in ports:
                ports.append(p)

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

    _last_discover_error = "Antigravity 로컬 서버 응답 없음"
    return csrf, None


def fetch_quota_summary() -> dict:
    """공식 agy CLI 우선 조회, 미설치 시 LanguageServerService 폴백."""
    if find_agy() is not None:
        return fetch_agy_statusline()

    csrf = _ls_cache.get("csrf")
    port = _ls_cache.get("port")

    if not csrf or not port:
        csrf, port = _discover_language_server()
        if csrf and port:
            _ls_cache["csrf"] = csrf
            _ls_cache["port"] = port

    if not csrf or not port:
        raise RuntimeError(_last_discover_error or "Antigravity Language Server를 찾을 수 없습니다.")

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
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        _ls_cache["csrf"] = None
        _ls_cache["port"] = None
        csrf, port = _discover_language_server()
        if csrf and port:
            _ls_cache["csrf"] = csrf
            _ls_cache["port"] = port
            url = f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
            req2 = urllib.request.Request(
                url,
                data=b"{}",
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
    # 성공한 quota 조회와 동일한 로컬 서버/계정 사용. 플랜 오류는 쿼터 조회와 분리한다.
    csrf, port = _ls_cache.get("csrf"), _ls_cache.get("port")
    if not csrf or not port:
        return None
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/GetUserStatus",
        data=b"{}", headers={"Content-Type": "application/json",
        "Connect-Protocol-Version": "1", "x-codeium-csrf-token": csrf}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return parse_plan(json.load(response))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def get_status() -> Status:
    """Gemini 5시간 / 주간 사용량 상태 반환. 실패 시 ok=False."""
    try:
        data = fetch_quota_summary()
    except Exception as e:
        return Status(_none_limit(), _none_limit(), ok=False, error=str(e)[:80])

    if "quota" in data and "response" not in data:
        return parse_statusline_quota(data)

    resp = data.get("response") or {}
    groups = resp.get("groups") or []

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


if __name__ == "__main__":
    s = get_status()
    print("Gemini Status:", s)
    if s.ok:
        print(f"Plan: {s.plan}")
        print(f"5h Limit: {s.session.percent}% (Reset: {s.session.reset_str})")
        print(f"Weekly Limit: {s.weekly.percent}% (Reset: {s.weekly.reset_str})")
    else:
        print("Error:", s.error)
