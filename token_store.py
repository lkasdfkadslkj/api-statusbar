"""token_store.py - /usage 호출용 OAuth 액세스 토큰 관리.

`~/.claude/.credentials.json` 은 **읽기 전용**으로만 다룬다. 그 파일을 갱신하는 건
Claude Code 본체의 몫이고, rotating refresh 토큰을 우리가 덮어쓰면 본체 로그인이
풀릴 수 있다.

문제: Claude Code 를 데스크톱 앱 번들
(`%APPDATA%/Claude/claude-code/<ver>/claude.exe`)로 실행하면 인증이 Electron 세션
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
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import config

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


class AuthError(RuntimeError):
    """갱신으로 복구 불가 - 사용자가 다시 로그인해야 하는 상태."""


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
    있고(최초 접근 시 macOS 가 승인 팝업을 띄울 수 있음), 다른 플랫폼에선
    시도하지 않는다."""
    if sys.platform != "darwin":
        return None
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
    try:
        p = _cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "accessToken": tok["accessToken"],
            "refreshToken": tok["refreshToken"],
            "expiresAt": int(tok["expiresAt"] * 1000),
        }, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass          # 저장 실패해도 이번 호출은 살아있는 토큰으로 진행


def _usable(tok: dict | None) -> bool:
    return tok is not None and tok["expiresAt"] - SKEW > time.time()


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
        if e.code in (400, 415):
            # 400 은 서버가 form-encoded 를 요구하는 경우일 수도, refresh 토큰이
            # 죽은 경우일 수도 있다. 인코딩을 바꿔 한 번만 더 시도한다(무해).
            try:
                d = _post(body, "application/x-www-form-urlencoded")
            except urllib.error.HTTPError as e2:
                raise AuthError(f"토큰 갱신 거부 (HTTP {e2.code})") from e2
        elif e.code in (401, 403):
            raise AuthError("refresh 토큰 만료 · claude 재로그인 필요") from e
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
            raise AuthError("credentials.json/키체인에서 토큰을 찾지 못함 · claude 로그인 필요")
        cands.sort(key=lambda t: t["expiresAt"], reverse=True)
        seen, last_err = set(), None
        for tok in cands:
            rt = tok["refreshToken"]
            if rt in seen:
                continue
            seen.add(rt)
            try:
                return _refresh(rt)["accessToken"]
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
