"""token_store.py - /usage 호출용 OAuth 액세스 토큰 관리 (Windows).

`%USERPROFILE%\\.claude\\.credentials.json` 은 **읽기 전용**으로만 다룬다.
그 파일을 갱신하는 건 Claude Code 본체의 몫이고, rotating refresh 토큰을 우리가
덮어쓰면 본체 로그인이 풀릴 수 있다.

Windows에서는 `.credentials.json`과 우리 전용 캐시(`%APPDATA%\\claude-usage-tray\\token_cache.json`)
2중 소스를 사용하며, macOS `security` 키체인은 호출하지 않는다.
영구 OAuth 오류(`invalid_grant`, `invalid_token`, `unauthorized_client`, HTTP 401/403)가
발생한 refresh 토큰은 블랙리스트에 등록하고 오염된 캐시는 즉시 삭제한다.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import config
import fileio

CRED_PATH = Path.home() / ".claude" / ".credentials.json"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"

# 만료 직전(초) 토큰은 미리 갱신한다.
SKEW = 120

_lock = threading.Lock()
_PERMANENT_OAUTH_ERRORS = frozenset({"invalid_grant", "invalid_token", "unauthorized_client"})
_EXPIRED_REFRESH_MSG = "refresh 토큰 만료 · claude auth login 필요"
# 영구 거부된 refresh 토큰은 프로세스 수명 동안 재전송하지 않는다.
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
    """소스 간 표기 차이를 하나로 맞춘다. expiresAt 은 초 단위로 정규화."""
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
    return _norm(
        o.get("accessToken") or o.get("access_token"),
        o.get("refreshToken") or o.get("refresh_token"),
        o.get("expiresAt") or o.get("expires_at"),
    )


def _from_cache() -> dict | None:
    d = _read_json(_cache_path())
    if not isinstance(d, dict):
        return None
    return _norm(d.get("accessToken"), d.get("refreshToken"), d.get("expiresAt"))


def has_credentials() -> bool:
    """Claude Code CLI 자격 증명(.credentials.json 또는 token_cache.json)이 존재하는지 여부."""
    return _from_credentials() is not None or _from_cache() is not None


def _save(tok: dict) -> None:
    try:
        fileio.atomic_write(
            _cache_path(),
            json.dumps(
                {
                    "accessToken": tok["accessToken"],
                    "refreshToken": tok["refreshToken"],
                    "expiresAt": int(tok["expiresAt"] * 1000),
                },
                ensure_ascii=False,
            ),
        )
    except OSError:
        pass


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
    data = (
        json.dumps(body).encode("utf-8")
        if content_type == "application/json"
        else urllib.parse.urlencode(body).encode("utf-8")
    )
    req = urllib.request.Request(
        TOKEN_URL,
        data=data,
        method="POST",
        headers={
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": "claude-usage-tray/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _refresh(refresh_token: str) -> dict:
    """refresh 토큰으로 새 액세스 토큰을 받아 우리 캐시에 저장하고 반환."""
    body = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": CLIENT_ID,
    }
    try:
        d = _post(body, "application/json")
    except urllib.error.HTTPError as e:
        if _is_permanent_grant_error(e):
            raise _InvalidGrantError(_EXPIRED_REFRESH_MSG) from e
        if e.code in (400, 415):
            # 400/415가 인코딩 요구 때문인 경우에만 form-encoded로 한 번 더 시도한다.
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
        sources = (cred, cache)
        if not force_refresh:
            for tok in sorted(
                (t for t in sources if t),
                key=lambda t: t["expiresAt"],
                reverse=True,
            ):
                if _usable(tok):
                    return tok["accessToken"]

        cands = [t for t in sources if t and t["refreshToken"]]
        if not cands:
            raise AuthError("토큰 없음 · claude auth login 필요")
        cands.sort(key=lambda t: t["expiresAt"], reverse=True)
        cache_rt = cache["refreshToken"] if cache else None
        seen: set[str] = set()
        last_err: AuthError | None = None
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
                last_err = e
            except AuthError as e:
                last_err = e
        raise last_err or AuthError("토큰 갱신 실패")


if __name__ == "__main__":
    for name, tok in (
        ("credentials.json", _from_credentials()),
        ("token_cache.json", _from_cache()),
    ):
        if tok is None:
            print(f"{name:20s} 없음")
            continue
        left = tok["expiresAt"] - time.time()
        print(
            f"{name:20s} access={'유효' if _usable(tok) else '만료'} "
            f"({left / 3600:+.1f}h) refresh={'있음' if tok['refreshToken'] else '없음'}"
        )
