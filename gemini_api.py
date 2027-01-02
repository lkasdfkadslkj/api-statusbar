"""gemini_api.py - Gemini 사용량(5시간 / 주간 쿼터) 조회 모듈 (Windows).

1순위: 공식 Antigravity CLI (`agy`)의 문서화된 `statusLine` JSON 페이로드(`quota`, `plan_tier`, `email`)를
      Windows ConPTY(`win_conpty`) 임시 세션(`--settings <임시 JSON 파일>`, 프롬프트 미전송·토큰 소모 0)으로 조회한다.
2순위: `agy` 미설치 환경에서는 기존 로컬 `language_server` RPC(`--csrf_token` 제공 시)로 폴백한다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import models
import win_conpty
from models import Limit, format_reset_delta, none_limit, parse_reset_iso, severity

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_CLEANUP_BACKOFFS = (0.05, 0.15, 0.3)


class Status(models.Status):
    """Gemini 사용량."""

    SERVICE = "gemini"


# language_server 연결 캐시 (csrf_token, port)
_ls_cache: dict[str, Any] = {"csrf": None, "port": None, "checked_at": 0.0}
_last_discover_error: str | None = None


def _hash_account(email: str | None) -> str | None:
    if not isinstance(email, str) or not email.strip():
        return None
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]


def find_agy() -> str | None:
    """설치된 공식 Antigravity CLI (`agy`) 실행 파일 경로 탐색 (Windows 우선)."""
    candidates: list[str | None] = [
        os.environ.get("AGY_BINARY"),
        shutil.which("agy"),
        shutil.which("agy.exe"),
        shutil.which("agy.cmd"),
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        # 공식 Windows 설치 스크립트(install.ps1) 기본 경로: %LOCALAPPDATA%\agy\bin
        official_bin = Path(local_app) / "agy" / "bin"
        candidates.append(str(official_bin / "agy.exe"))
        candidates.append(str(official_bin / "agy.cmd"))
        ag_bin = Path(local_app) / "Programs" / "Antigravity" / "bin"
        candidates.append(str(ag_bin / "agy.cmd"))
        candidates.append(str(ag_bin / "agy.exe"))

    user_local = Path.home() / ".local" / "bin"
    candidates.append(str(user_local / "agy.exe"))
    candidates.append(str(user_local / "agy.cmd"))
    if sys.platform != "win32":
        candidates.append(str(user_local / "agy"))

    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(str(Path(appdata) / "npm" / "agy.cmd"))

    for candidate in candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        if sys.platform == "win32" or os.access(candidate, os.X_OK):
            return candidate
    return None


def _statusline_ps_script(out_file: str) -> str:
    """Windows PowerShell용 바이트 단위 표준 입력 append 스크립트.

    [Console]::In은 CP949 등 시스템 코드페이지로 디코딩하므로 한글 경로가 손상될 수 있다.
    [Console]::OpenStandardInput()으로 원시 UTF-8 바이트를 그대로 복사하고
    FileShare.ReadWrite로 열어 Python 리더와 충돌하지 않게 기록한다.
    """
    escaped = out_file.replace("'", "''")
    return (
        "$ProgressPreference='SilentlyContinue';"
        "$i=[Console]::OpenStandardInput();"
        "$m=New-Object IO.MemoryStream;"
        "try{"
        "$i.CopyTo($m);"
        "if($m.Length -gt 0){"
        "$m.WriteByte(10);"
        "$b=$m.ToArray();"
        f"$f=[IO.File]::Open('{escaped}',[IO.FileMode]::Append,[IO.FileAccess]::Write,[IO.FileShare]::ReadWrite);"
        "try{$f.Write($b,0,$b.Length)}finally{$f.Dispose()}"
        "}"
        "}finally{$m.Dispose()};"
        "'ok'"
    )


def _statusline_command(out_file: str) -> str:
    """statusLine JSON을 out_file에 한 줄씩 추가하는 OS별 커맨드 생성."""
    if sys.platform == "win32":
        script = _statusline_ps_script(out_file)
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return (
            "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass "
            f"-EncodedCommand {enc}"
        )
    return "(cat; printf '\\n') >> " + shlex.quote(out_file) + "; printf 'ok\\n'"


def _cleanup_temp_dir(td: str) -> None:
    """임시 폴더 정리 실패(Windows 파일 잠금 등)가 성공한 조회 결과를 덮어쓰지 않게 방어."""
    for delay in (0.0, *_CLEANUP_BACKOFFS):
        if delay > 0:
            time.sleep(delay)
        try:
            shutil.rmtree(td)
            return
        except FileNotFoundError:
            return
        except OSError:
            continue
    shutil.rmtree(td, ignore_errors=True)


def _read_new_jsonl_lines(out_file: str, read_offset: int) -> tuple[list[str], int]:
    if not os.path.exists(out_file):
        return [], read_offset
    try:
        with open(out_file, "rb") as f:
            f.seek(read_offset)
            chunk = f.read()
    except OSError:
        return [], read_offset
    if not chunk:
        return [], read_offset
    last_nl = chunk.rfind(b"\n")
    if last_nl < 0:
        return [], read_offset
    complete = chunk[: last_nl + 1]
    new_offset = read_offset + len(complete)
    text = complete.decode("utf-8", errors="ignore")
    return text.splitlines(), new_offset


def fetch_agy_statusline(timeout: float = 12.0) -> dict:
    """공식 `agy --settings <파일>` 임시 세션의 `statusLine` JSON에서 쿼터·플랜·계정을 조회.

    프롬프트를 전송하지 않으므로 모델 토큰 소모가 0이며, 설정은 임시 JSON 파일(UTF-8, BOM 없음)로
    전달해 `.cmd` 인자 이스케이프 문제를 원천 차단한다.
    """
    agy_bin = find_agy()
    if not agy_bin:
        raise FileNotFoundError("agy CLI가 설치되어 있지 않습니다.")

    td = tempfile.mkdtemp(prefix="agy_quota_")
    try:
        out_file = os.path.join(td, "status.jsonl")
        log_file = os.path.join(td, "cli.log")
        settings_file = os.path.join(td, "settings.json")
        settings_obj = {
            "statusLine": {"type": "command", "command": _statusline_command(out_file)},
            "trustedWorkspaces": [td],
            "showTips": False,
            "showFeedbackSurvey": False,
        }
        with open(settings_file, "w", encoding="utf-8") as f:
            json.dump(settings_obj, f, ensure_ascii=False)

        args = [agy_bin, "--log-file", log_file, "--settings", settings_file]
        env = dict(os.environ, TERM="xterm-256color", NO_COLOR="1")

        if sys.platform == "win32":
            proc = win_conpty.ConPtyProcess(args, cwd=td, env=env, cols=100, rows=30)
            return _poll_agy_output(proc, out_file, timeout)
        return _fetch_agy_posix(args, td, env, out_file, timeout)
    finally:
        _cleanup_temp_dir(td)


def _poll_agy_output(proc, out_file: str, timeout: float) -> dict:
    start = time.monotonic()
    best_obj: dict | None = None
    last_obj: dict | None = None
    first_quota_at: float | None = None
    sent_usage = False
    read_offset = 0

    try:
        while time.monotonic() - start < timeout:
            lines, read_offset = _read_new_jsonl_lines(out_file, read_offset)
            for line in lines:
                line = line.strip().lstrip("\ufeff")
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
                if best_obj.get("plan_tier") or (
                    time.monotonic() - (first_quota_at or start) >= 2.5
                ):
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
                        proc.write(b"/usage\r")
                    except OSError:
                        pass
                    sent_usage = True

            if proc.poll() is not None:
                # 종료 직전 남은 출력 한 번 더 수거
                lines, read_offset = _read_new_jsonl_lines(out_file, read_offset)
                for line in lines:
                    try:
                        obj = json.loads(line.strip().lstrip("\ufeff"))
                    except ValueError:
                        continue
                    if isinstance(obj, dict):
                        last_obj = obj
                        if isinstance(obj.get("quota"), dict) and obj.get("quota"):
                            best_obj = obj
                break
            time.sleep(0.15)
    finally:
        proc.close()

    if best_obj is not None:
        return best_obj
    if last_obj is not None and (
        last_obj.get("agent_state") == "authenticating" or not last_obj.get("email")
    ):
        raise RuntimeError("Antigravity 로그인 필요 · 터미널에서 agy 실행 후 로그인해 주세요")
    raise RuntimeError("Antigravity CLI 쿼터 조회 시간 초과")


def _fetch_agy_posix(
    args: list[str], cwd: str, env: dict[str, str], out_file: str, timeout: float
) -> dict:
    """macOS/Linux 환경 테스트·개발용 PTY 폴백."""
    import fcntl
    import pty
    import select
    import struct
    import termios

    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    except OSError:
        pass
    proc = subprocess.Popen(
        args, stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env, close_fds=True
    )
    os.close(slave)

    class _PosixWrap:
        def write(self, data: bytes) -> None:
            os.write(master, data)

        def poll(self):
            r, _, _ = select.select([master], [], [], 0.05)
            if r:
                try:
                    os.read(master, 8192)
                except OSError:
                    pass
            return proc.poll()

        def close(self) -> None:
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

    return _poll_agy_output(_PosixWrap(), out_file, timeout)


def parse_statusline_quota(data: dict) -> Status:
    """공식 `agy` statusLine JSON의 `quota`, `plan_tier`, `email` 파싱."""
    quota = data.get("quota")
    if not isinstance(quota, dict) or not quota:
        return Status(none_limit(), none_limit(), ok=False, error="Gemini 쿼터 항목 없음")

    session_lim = none_limit()
    weekly_lim = none_limit()
    saw_gemini = False

    for bid, b in quota.items():
        if not isinstance(b, dict):
            continue
        key_low = str(bid).lower()
        if not key_low.startswith("gemini"):
            continue
        saw_gemini = True

        if b.get("disabled"):
            lim = none_limit()
        else:
            rem_frac = b.get("remaining_fraction")
            valid = (
                isinstance(rem_frac, (int, float))
                and not isinstance(rem_frac, bool)
                and math.isfinite(rem_frac)
            )
            pct = max(0, min(100, round((1.0 - float(rem_frac)) * 100))) if valid else None
            resets_at = parse_reset_iso(b.get("reset_time"))
            lim = Limit(
                percent=pct,
                severity=severity(pct),
                resets_at=resets_at,
                is_active=True,
                reset_str=format_reset_delta(resets_at),
            )

        if "5h" in key_low or "five" in key_low or "session" in key_low:
            session_lim = lim
        elif "week" in key_low or "7d" in key_low:
            weekly_lim = lim

    if not saw_gemini:
        return Status(none_limit(), none_limit(), ok=False, error="Gemini 쿼터 그룹 없음")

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


_LS_URL = "http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/{method}"


def _ls_post(port: int, csrf: str, method: str, timeout: float, body: bytes = b"{}"):
    req = urllib.request.Request(
        _LS_URL.format(port=port, method=method),
        data=body,
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": csrf,
        },
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _ls_quota(csrf: str, port: int, force_refresh: bool = True) -> dict:
    body = json.dumps({"forceRefresh": force_refresh}).encode("utf-8")
    with _ls_post(port, csrf, "RetrieveUserQuotaSummary", 5, body=body) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _discover_and_cache() -> tuple[str | None, int | None]:
    csrf, port = _discover_language_server()
    if csrf and port:
        _ls_cache["csrf"] = csrf
        _ls_cache["port"] = port
    return csrf, port


def _discover_language_server() -> tuple[str | None, int | None]:
    """실행 중인 Windows language_server 프로세스에서 CSRF 토큰과 수신 포트를 자동 탐지."""
    global _last_discover_error
    _last_discover_error = None
    pid: str | None = None
    csrf: str | None = None
    saw_ls = False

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
            if p_id.strip():
                saw_ls = True
            m_csrf = re.search(r"--csrf_token\s+([a-zA-Z0-9\-]+)", cmdline)
            if m_csrf:
                pid = p_id.strip()
                csrf = m_csrf.group(1).strip()
                break
    except Exception:
        _last_discover_error = "Antigravity Language Server를 찾을 수 없습니다."
        return None, None

    if not pid or not csrf:
        _last_discover_error = (
            "Antigravity 로컬 서버 미지원(--csrf_token 없음) · agy CLI를 설치해 주세요"
            if saw_ls
            else "Antigravity Language Server를 찾을 수 없습니다."
        )
        return None, None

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
        for line in ns_out.splitlines():
            if "LISTENING" in line and line.strip().endswith(pid):
                m_port = re.search(r":(\d+)\s+.*LISTENING", line)
                if m_port:
                    p = int(m_port.group(1))
                    if p not in ports:
                        ports.append(p)
    except Exception:
        pass

    for port in ports:
        try:
            with _ls_post(port, csrf, "RetrieveUserQuotaSummary", 1.5) as resp:
                if resp.status == 200:
                    return csrf, port
        except Exception:
            continue

    _last_discover_error = "Antigravity 로컬 서버 응답 없음"
    return csrf, None


def fetch_quota_summary(force_refresh: bool = True) -> dict:
    """공식 agy CLI 우선 조회, 미설치 시 LanguageServerService 폴백."""
    if find_agy() is not None:
        return fetch_agy_statusline()

    csrf = _ls_cache.get("csrf")
    port = _ls_cache.get("port")
    if not csrf or not port:
        csrf, port = _discover_and_cache()
    if not csrf or not port:
        raise RuntimeError(
            _last_discover_error or "Antigravity Language Server를 찾을 수 없습니다."
        )

    try:
        return _ls_quota(csrf, port, force_refresh=force_refresh)
    except Exception as e:
        _ls_cache["csrf"] = None
        _ls_cache["port"] = None
        csrf, port = _discover_and_cache()
        if csrf and port:
            return _ls_quota(csrf, port, force_refresh=force_refresh)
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
    """성공한 쿼터 조회와 동일한 로컬 서버/계정을 사용. 플랜 조회 실패는 쿼터 조회와 분리."""
    csrf, port = _ls_cache.get("csrf"), _ls_cache.get("port")
    if not csrf or not port:
        return None
    try:
        with _ls_post(port, csrf, "GetUserStatus", 5) as resp:
            return parse_plan(json.loads(resp.read().decode("utf-8")))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def get_status(force_refresh: bool = True) -> Status:
    """Gemini 5시간 / 주간 사용량 상태 반환. 실패 시 ok=False."""
    try:
        data = fetch_quota_summary(force_refresh=force_refresh)
    except Exception as e:
        return Status(none_limit(), none_limit(), ok=False, error=str(e)[:80])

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
        return Status(none_limit(), none_limit(), ok=False, error="Gemini 쿼터 그룹 없음")

    buckets = target_group.get("buckets") or []
    session_lim = none_limit()
    weekly_lim = none_limit()

    for b in buckets:
        window = b.get("window", "")
        bid = b.get("bucketId", "")
        dname = b.get("displayName", "")

        rem_frac = b.get("remainingFraction")
        pct = (
            max(0, min(100, round((1.0 - rem_frac) * 100)))
            if rem_frac is not None
            else None
        )
        resets_at = parse_reset_iso(b.get("resetTime"))
        reset_str = format_reset_delta(resets_at)

        lim = Limit(
            percent=pct,
            severity=severity(pct),
            resets_at=resets_at,
            is_active=not b.get("disabled", False),
            reset_str=reset_str,
        )

        if window == "5h" or "5h" in bid or "5-hour" in dname.lower() or "five" in dname.lower():
            session_lim = lim
        elif window == "weekly" or "weekly" in bid or "week" in dname.lower():
            weekly_lim = lim

    return Status(
        session=session_lim,
        weekly=weekly_lim,
        credit_used=0.0,
        credit_limit=0.0,
        ok=True,
        plan=fetch_plan(),
    )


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
        "account": s.account,
    }


def status_from_dict(d: dict) -> Status:
    sess = d.get("session") or {}
    week = d.get("weekly") or {}
    sess_reset = parse_reset_iso(sess.get("resets_at"))
    week_reset = parse_reset_iso(week.get("resets_at"))
    return Status(
        session=Limit(
            percent=sess.get("percent"),
            severity=sess.get("severity", "normal"),
            resets_at=sess_reset,
            is_active=sess.get("is_active", True),
            reset_str=format_reset_delta(sess_reset) if sess_reset is not None else sess.get("reset_str"),
        ),
        weekly=Limit(
            percent=week.get("percent"),
            severity=week.get("severity", "normal"),
            resets_at=week_reset,
            is_active=week.get("is_active", True),
            reset_str=format_reset_delta(week_reset) if week_reset is not None else week.get("reset_str"),
        ),
        credit_used=d.get("credit_used", 0.0),
        credit_limit=d.get("credit_limit", 0.0),
        ok=d.get("ok", True),
        error=d.get("error"),
        plan=d.get("plan"),
        account=d.get("account"),
    )


if __name__ == "__main__":
    s = get_status()
    print("Gemini Status:", s)
    if s.ok:
        print(f"Plan: {s.plan}")
        print(f"5h Limit: {s.session.percent}% (Reset: {s.session.reset_str})")
        print(f"Weekly Limit: {s.weekly.percent}% (Reset: {s.weekly.reset_str})")
    else:
        print("Error:", s.error)
