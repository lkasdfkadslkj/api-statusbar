"""desktop_cache.py - 로컬에 저장된 Claude 사용량 캐시를 읽는다 (API 호출 0회).

지원 소스 (타임스탬프가 가장 최신인 샘플 자동 선택):
1. Claude Code `statusLine` 실시간 캐시 (`%APPDATA%\\claude-usage-tray\\claude_code_usage.json`)
2. RunCat 호환 캐시 (`%USERPROFILE%\\.claude\\runcat-usage.json`)
3. Claude 데스크톱 앱 로컬 캐시 (꼬리 4KB 고속 파서):
   - 클래식 설치: `%APPDATA%\\Claude\\plan-usage-history.json`
   - 최신 Windows MSIX: `%LOCALAPPDATA%\\Claude-Data\\anthropicpbc.claude_*\\plan-usage-history.json`
   - 구 Windows MSIX: `%LOCALAPPDATA%\\Packages\\AnthropicPBC.Claude_*\\LocalCache\\Roaming\\Claude\\plan-usage-history.json`

캐시가 10분(STALE_AFTER)보다 오래되면 `taskbar.py`가 `usage_api.py`로 폴백한다.
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import claude_plan
import config
from models import Limit, parse_reset_iso, severity
from usage_api import Status


def _cache_path() -> Path:
    """%APPDATA%\\Claude\\plan-usage-history.json (클래식 설치 경로)."""
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "Claude" / "plan-usage-history.json"


def _local_appdata_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) if base else Path.home() / "AppData" / "Local"


def _msix_desktop_cache_paths() -> list[Path]:
    """Windows MSIX(신/구) Claude Desktop의 plan-usage-history.json 후보 경로 목록."""
    local_root = _local_appdata_root()
    found: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p).lower()
        if key not in seen and p.is_file():
            seen.add(key)
            found.append(p)

    # 1) 최신 Windows MSIX: %LOCALAPPDATA%\Claude-Data\anthropicpbc.claude_<ID>\plan-usage-history.json
    claude_data = local_root / "Claude-Data"
    try:
        if claude_data.is_dir():
            for entry in claude_data.iterdir():
                if entry.is_dir() and entry.name.lower().startswith("anthropicpbc.claude_"):
                    _add(entry / "plan-usage-history.json")
    except OSError:
        pass

    # 2) 구 Windows MSIX: %LOCALAPPDATA%\Packages\AnthropicPBC.Claude_<ID>\LocalCache\Roaming\Claude\plan-usage-history.json
    packages = local_root / "Packages"
    try:
        if packages.is_dir():
            for entry in packages.iterdir():
                if entry.is_dir() and entry.name.lower().startswith("anthropicpbc.claude_"):
                    _add(entry / "LocalCache" / "Roaming" / "Claude" / "plan-usage-history.json")
    except OSError:
        pass

    return found


def _desktop_cache_paths() -> list[Path]:
    paths: list[Path] = [CACHE_PATH]
    seen = {str(CACHE_PATH).lower()}
    for p in _msix_desktop_cache_paths():
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            paths.append(p)
    return paths


def _statusline_cache_path() -> Path:
    return config.config_dir() / "claude_code_usage.json"


CACHE_PATH = _cache_path()
STATUSLINE_CACHE_PATH = _statusline_cache_path()
RUNCAT_CACHE_PATH = Path.home() / ".claude" / "runcat-usage.json"

# 10분 이상 갱신이 없으면 다른 기기 사용량 반영을 위해 API 폴백을 시도한다.
STALE_AFTER = 10 * 60
# 3시간 이상 된 캐시만 흐리게(dim) 표시한다.
DIM_AFTER = 3 * 60 * 60

TAIL_BYTES = 4096


def _norm_pct(val) -> int | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return max(0, min(100, round(float(val))))
    return None


def _parse_reset(val) -> datetime | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)) and math.isfinite(val):
        if val <= 86400:
            return None
        try:
            return datetime.fromtimestamp(float(val), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(val, str) and val.strip():
        return parse_reset_iso(val.strip())
    return None


def _last_sample_from_tail(path: Path) -> dict | None:
    """파일 꼬리만 읽어 마지막 샘플 하나를 파싱한다."""
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        tail = f.read().decode("utf-8", "ignore")
    dec = json.JSONDecoder()
    for start in range(len(tail) - 1, -1, -1):
        if tail[start] != "{":
            continue
        try:
            obj, _ = dec.raw_decode(tail[start:])
        except ValueError:
            continue
        if isinstance(obj, dict) and "u" in obj:
            return obj
    return None


def _candidate_from_desktop(path: Path) -> tuple[Limit, Limit, float, str, str | None] | None:
    last = None
    try:
        last = _last_sample_from_tail(path)
    except OSError:
        return None
    except Exception:
        last = None
    if last is None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        samples = data.get("samples")
        if not isinstance(samples, list) or not samples or not isinstance(samples[-1], dict):
            return None
        last = samples[-1]
    u = last.get("u") or {}
    if not isinstance(u, dict):
        return None
    fh, sd = _norm_pct(u.get("fh")), _norm_pct(u.get("sd"))
    if fh is None and sd is None:
        return None
    try:
        ts_s = float(last.get("t", 0)) / 1000.0
    except (TypeError, ValueError):
        return None
    if ts_s <= 0:
        return None
    session = Limit(fh, severity(fh), None, fh is not None)
    weekly = Limit(sd, severity(sd), None, False)
    org = last.get("org") if isinstance(last.get("org"), str) else None
    return session, weekly, ts_s, "desktop", org


def _candidate_from_statusline(path: Path) -> tuple[Limit, Limit, float, str, str | None] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_t = data.get("t")
    if not isinstance(raw_t, (int, float)) or isinstance(raw_t, bool) or raw_t <= 0:
        return None
    fh_obj = data.get("five_hour") if isinstance(data.get("five_hour"), dict) else {}
    sd_obj = data.get("seven_day") if isinstance(data.get("seven_day"), dict) else {}
    fh = _norm_pct(fh_obj.get("used_percentage"))
    sd = _norm_pct(sd_obj.get("used_percentage"))
    if fh is None and sd is None:
        return None
    fh_reset = _parse_reset(fh_obj.get("resets_at"))
    sd_reset = _parse_reset(sd_obj.get("resets_at"))
    session = Limit(fh, severity(fh), fh_reset, fh is not None)
    weekly = Limit(sd, severity(sd), sd_reset, sd is not None)
    return session, weekly, float(raw_t), "claude_code", None


def _candidate_from_runcat(path: Path) -> tuple[Limit, Limit, float, str, str | None] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    updated = _parse_reset(data.get("lastUpdatedDate"))
    if updated is None:
        return None
    metrics = data.get("metrics")
    if not isinstance(metrics, list):
        return None
    fh = None
    sd = None
    for m in metrics:
        if not isinstance(m, dict):
            continue
        title = m.get("title")
        norm = m.get("normalizedValue")
        if isinstance(norm, (int, float)) and not isinstance(norm, bool) and math.isfinite(norm):
            if title == "5h":
                fh = _norm_pct(norm * 100.0)
            elif title == "7d":
                sd = _norm_pct(norm * 100.0)
    if fh is None and sd is None:
        return None
    session = Limit(fh, severity(fh), None, fh is not None)
    weekly = Limit(sd, severity(sd), None, sd is not None)
    return session, weekly, updated.timestamp(), "claude_code", None


def read_latest() -> tuple[Status, float] | None:
    """로컬 캐시 후보(statusLine / RunCat / Desktop 클래식·MSIX) 중 가장 최신 샘플 반환."""
    raw_candidates = [
        _candidate_from_statusline(STATUSLINE_CACHE_PATH),
        _candidate_from_runcat(RUNCAT_CACHE_PATH),
    ]
    for path in _desktop_cache_paths():
        raw_candidates.append(_candidate_from_desktop(path))
    candidates = [c for c in raw_candidates if c is not None]
    if not candidates:
        return None

    session, weekly, ts_s, source, org = max(candidates, key=lambda item: item[2])
    age = max(0.0, time.time() - ts_s)
    if source == "desktop":
        plan = claude_plan.read_plan(org) if org else None
    else:
        plan = claude_plan.read_plan()
    return Status(session, weekly, 0.0, 0.0, ok=True, plan=plan), age


if __name__ == "__main__":
    r = read_latest()
    if r is None:
        print("캐시 없음/파싱 실패 - Claude Code 또는 Claude 데스크톱 캐시가 없음")
    else:
        s, age = r
        print(
            f"5h: {s.session.percent}% | 7d: {s.weekly.percent}% "
            f"| 샘플 나이: {age:.0f}초 {'(신선)' if age < STALE_AFTER else '(오래됨→폴백 필요)'}"
        )
