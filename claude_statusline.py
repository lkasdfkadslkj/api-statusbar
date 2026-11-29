#!/usr/bin/env python3
"""claude_statusline.py - Claude Code 공식 statusLine 실시간 사용량 기록 스크립트.

`~/.claude/settings.json`에 등록하면 Claude Code 매 응답마다 서버 헤더에서 전달되는
`rate_limits`(`five_hour`, `seven_day` 사용률 및 리셋 시각)를 로컬 캐시 파일에 원자적으로 기록한다.
API 추가 호출 0회, rate limit 위험 0%.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path


def _tray_cache_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "claude-usage-tray"
    else:
        appdata = os.environ.get("APPDATA") or str(Path.home())
        base = Path(appdata) / "claude-usage-tray"
    return base / "claude_code_usage.json"


def write_tray_cache(payload: dict) -> None:
    rate_limits = payload.get("rate_limits")
    if not isinstance(rate_limits, dict):
        return
    fh = rate_limits.get("five_hour") if isinstance(rate_limits.get("five_hour"), dict) else {}
    sd = rate_limits.get("seven_day") if isinstance(rate_limits.get("seven_day"), dict) else {}
    five_pct = fh.get("used_percentage")
    seven_pct = sd.get("used_percentage")
    # 빈 초기 세션이 직전 활성 세션의 실시간 수치를 덮어쓰지 않도록 한도 값이 있을 때만 기록
    if five_pct is None and seven_pct is None:
        return

    out = _tray_cache_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "t": time.time(),
        "five_hour": {
            "used_percentage": five_pct,
            "resets_at": fh.get("resets_at"),
        },
        "seven_day": {
            "used_percentage": seven_pct,
            "resets_at": sd.get("resets_at"),
        },
    }
    fd, tmp = tempfile.mkstemp(prefix=".claude-code-", dir=str(out.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False)
    os.replace(tmp, out)


def main() -> None:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    try:
        write_tray_cache(payload)
    except OSError:
        pass

    model = (payload.get("model") or {}).get("display_name") or "Claude Code"
    rate_limits = payload.get("rate_limits") or {}
    five = (rate_limits.get("five_hour") or {}).get("used_percentage")
    seven = (rate_limits.get("seven_day") or {}).get("used_percentage")
    parts = [model]
    if isinstance(five, (int, float)) and not isinstance(five, bool):
        parts.append(f"5h {round(five)}%")
    if isinstance(seven, (int, float)) and not isinstance(seven, bool):
        parts.append(f"7d {round(seven)}%")
    print(" · ".join(parts))


if __name__ == "__main__":
    main()
