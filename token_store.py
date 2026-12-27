"""token_store.py - /usage 호출용 OAuth 액세스 토큰 관리.

`~/.claude/.credentials.json` 은 **읽기 전용**으로만 다룬다. 그 파일을 갱신하는 건
Claude Code 본체의 몫이고, rotating refresh 토큰을 우리가 덮어쓰면 본체 로그인이
풀릴 수 있다.

문제: Claude Code 를 데스크톱 앱에 번들된 실행 파일로 쓰면 인증이 Electron 세션
쪽에 있어서 `.credentials.json` 이 갱신되지 않는다(실측: 5일간 mtime 불변).
액세스 토큰은 하루가 안 돼 만료되므로 그 뒤 `/usage` 호출이 전부 401 이 된다.

해결: 파일에 남아 있는 refresh 토큰(만료가 훨씬 김)으로 우리가 직접 액세스 토큰을
갱신하되, 결과는 **우리 캐시에만** 저장한다. 나중에 본체가 파일을 갱신하면
그쪽이 더 신선하므로 자동으로 다시 파일 값을 쓰게 된다.

토큰은 api.anthropic.com / platform.claude.com 에만 전송하며 로그로 출력하지 않는다.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import config
import fileio

CRED_PATH = Path.home() / ".claude" / ".credentials.json"
# macOS의 npm/네이티브 설치판 claude CLI는 파일 대신 키체인에 토큰을 남긴다
# (실측: claude auth login 직후에도 CRED_PATH 는 끝내 생기지 않음).
KEYCHAIN_SERVICE = "Claude Code-credentials"
# claude-code 2.1.219 번들에 박혀 있는 프로덕션 OAuth 설정과 동일.
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"

# 만료 직전(초) 토큰은 미리 갱신한다. 요청 왕복 중에 만료되는 것을 막는다.
SKEW = 120

# 워커 스레드와 수동 새로고침 스레드가 동시에 refresh 하면 한쪽이 회전시킨
# 토큰 때문에 다른 쪽이 무효화된다. 갱신 구간 전체를 직렬화한다.
_lock = threading.Lock()
_PERMANENT_OAUTH_ERRORS = frozenset({"invalid_grant", "invalid_token", "unauthorized_client"})
_EXPIRED_REFRESH_MSG = "refresh 토큰 만료 · claude auth login 필요"
# invalid_grant 등으로 영구 거부된 refresh 토큰은 프로세스 수명 동안 재전송하지 않는다.
# 사용자가 `claude auth login`으로 재로그인하면 새 refresh 토큰 문자열이 들어오므로 즉시 복구된다.
_dead_refresh_tokens: set[str] = set()


class AuthError(RuntimeError):
    """갱신으로 복구 불가 - 사용자가 다시 로그인해야 하는 상태."""


class _InvalidGrantError(AuthError):
    """서버가 refresh 토큰 자체를 영구 거부함 (재시도 무의미)."""


def _cache_path() -> Path:
    return config.config_dir() / "token_cache.json"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _norm(access, refresh, expires_ms) -> dict | None:
    """세 소스의 표기 차이를 하나로 맞춘다. expiresAt 은 초 단위로 정규화."""
    if not isinstance(access, str) or not access:
        return None
    try:
        exp = float(expires_ms) / 1000.0
    except (TypeError, ValueError):
        exp = 0.0
    return {
        "accessToken": access,
        "refreshToken": refresh if isinstance(refresh, str) and refresh else None,
        "expiresAt": exp,
    }


def _from_credentials() -> dict | None:
    d = _read_json(CRED_PATH)
    if not isinstance(d, dict):
        return None
    o = d.get("claudeAiOauth") or d.get("claude_ai_oauth")
    if not isinstance(o, dict):
        return None
    return _norm(o.get("accessToken") or o.get("access_token"),
                 o.get("refreshToken") or o.get("refresh_token"),
                 o.get("expiresAt") or o.get("expires_at"))


def _from_keychain() -> dict | None:
    """macOS 키체인의 "Claude Code-credentials" 항목. 계정 소유자만 읽을 수
    있다(최초 접근 시 macOS 가 승인 팝업을 띄울 수 있음)."""
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
             "-a", os.environ.get("USER", ""), "-w"],
            capture_output=True, text=True, timeout=5)
        if out.returncode != 0:
            return None
        d = json.loads(out.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    o = d.get("claudeAiOauth") or d.get("claude_ai_oauth")
    if not isinstance(o, dict):
        return None
    return _norm(o.get("accessToken") or o.get("access_token"),
                 o.get("refreshToken") or o.get("refresh_token"),
                 o.get("expiresAt") or o.get("expires_at"))


def _from_cache() -> dict | None:
    d = _read_json(_cache_path())
    if not isinstance(d, dict):
        return None
    return _norm(d.get("accessToken"), d.get("refreshToken"), d.get("expiresAt"))


def _save(tok: dict) -> None:
    # 회전된 refresh 토큰은 이 파일에만 남는다. 쓰다가 깨지면 재로그인해야 하므로
    # 원자적으로 교체하고, 토큰이라 소유자만 읽을 수 있게(0600) 둔다.
    try:
        fileio.atomic_write(_cache_path(), json.dumps({
            "accessToken": tok["accessToken"],
            "refreshToken": tok["refreshToken"],
            "expiresAt": int(tok["expiresAt"] * 1000),
        }, ensure_ascii=False))
    except OSError:
        pass          # 저장 실패해도 이번 호출은 살아있는 토큰으로 진행


def _clear_cache() -> None:
    """만료·거부된 로컬 토큰 캐시를 정리해 죽은 refresh 토큰 재전송을 막는다."""
    try:
        _cache_path().unlink(missing_ok=True)
    except OSError:
        pass


def _usable(tok: dict | None) -> bool:
    return tok is not None and tok["expiresAt"] - SKEW > time.time()


def _oauth_error_code(exc: urllib.error.HTTPError) -> str | None:
    """OAuth 오류 응답 본문에서 표준 error 코드(예: invalid_grant)를 읽는다."""
    try:
        raw = exc.read()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw)
    except Exception:
        return None
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        return data["error"].strip().lower()
    return None


def _is_permanent_grant_error(exc: urllib.error.HTTPError) -> bool:
    if exc.code in (401, 403):
        return True
    if exc.code == 400 and _oauth_error_code(exc) in _PERMANENT_OAUTH_ERRORS:
        return True
    return False


def _post(body: dict, content_type: str) -> dict:
    data = (json.dumps(body).encode("utf-8")
            if content_type == "application/json"
            else urllib.parse.urlencode(body).encode("utf-8"))
    req = urllib.request.Request(
        TOKEN_URL, data=data, method="POST",
        headers={"Content-Type": content_type,
                 "Accept": "application/json",
                 "User-Agent": "claude-usage-tray/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _refresh(refresh_token: str) -> dict:
    """refresh 토큰으로 새 액세스 토큰을 받아 우리 캐시에 저장하고 반환."""
    body = {"grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CLIENT_ID}
    try:
        d = _post(body, "application/json")
    except urllib.error.HTTPError as e:
        if _is_permanent_grant_error(e):
            raise _InvalidGrantError(_EXPIRED_REFRESH_MSG) from e
        if e.code in (400, 415):
            # 400/415 가 인코딩 요구 때문인 경우에만 form-encoded 로 한 번 더 시도한다.
            try:
                d = _post(body, "application/x-www-form-urlencoded")
            except urllib.error.HTTPError as e2:
                if _is_permanent_grant_error(e2):
                    raise _InvalidGrantError(_EXPIRED_REFRESH_MSG) from e2
                raise AuthError(f"토큰 갱신 거부 (HTTP {e2.code})") from e2
        else:
            raise
    access = d.get("access_token")
    if not isinstance(access, str) or not access:
        raise AuthError("토큰 응답에 access_token 이 없음")
    try:
        ttl = float(d.get("expires_in") or 0)
    except (TypeError, ValueError):
        ttl = 0.0
    tok = {
        "accessToken": access,
        # 회전(rotation)하지 않는 서버면 응답에 refresh_token 이 없다 → 기존 것 유지.
        "refreshToken": d.get("refresh_token") or refresh_token,
        "expiresAt": time.time() + (ttl if ttl > 0 else 3600.0),
    }
    _save(tok)
    return tok


def _mark_dead_refresh(refresh_token: str) -> None:
    if len(_dead_refresh_tokens) >= 32:
        _dead_refresh_tokens.clear()
    _dead_refresh_tokens.add(refresh_token)


def get_access_token(force_refresh: bool = False) -> str:
    """살아있는 액세스 토큰. 없으면 refresh 하고, 그것도 실패하면 AuthError."""
    with _lock:
        cache = _from_cache()
        cred = _from_credentials()
        keychain = _from_keychain()
        sources = (cred, keychain, cache)
        if not force_refresh:
            # 본체가 파일/키체인을 갱신했다면 그쪽이 최신이므로 만료가 늦은
            # 쪽을 먼저 본다.
            for tok in sorted((t for t in sources if t),
                              key=lambda t: t["expiresAt"], reverse=True):
                if _usable(tok):
                    return tok["accessToken"]
        # refresh 토큰도 만료가 늦은(=최근 발급된) 쪽부터 시도한다. 회전된 뒤라면
        # 파일/키체인 쪽 토큰은 이미 죽어 있으므로 캐시 쪽이 먼저 와야 한다.
        cands = [t for t in sources if t and t["refreshToken"]]
        if not cands:
            raise AuthError("토큰 없음 · claude auth login 필요")
        cands.sort(key=lambda t: t["expiresAt"], reverse=True)
        cache_rt = cache["refreshToken"] if cache else None
        seen, last_err = set(), None
        for tok in cands:
            rt = tok["refreshToken"]
            if rt in seen:
                continue
            seen.add(rt)
            if rt in _dead_refresh_tokens:
                if cache_rt and rt == cache_rt:
                    _clear_cache()
                last_err = last_err or _InvalidGrantError(_EXPIRED_REFRESH_MSG)
                continue
            try:
                return _refresh(rt)["accessToken"]
            except _InvalidGrantError as e:
                _mark_dead_refresh(rt)
                if cache_rt and rt == cache_rt:
                    _clear_cache()
                last_err = e          # 다른 소스의 refresh 토큰으로 한 번 더
            except AuthError as e:
                last_err = e          # 다른 소스의 refresh 토큰으로 한 번 더
        raise last_err or AuthError("토큰 갱신 실패")


if __name__ == "__main__":
    for name, tok in (("credentials.json", _from_credentials()),
                      ("키체인(macOS)", _from_keychain()),
                      ("token_cache.json", _from_cache())):
        if tok is None:
            print(f"{name:20s} 없음")
            continue
        left = tok["expiresAt"] - time.time()
        print(f"{name:20s} access={'유효' if _usable(tok) else '만료'} "
              f"({left / 3600:+.1f}h) refresh={'있음' if tok['refreshToken'] else '없음'}")
