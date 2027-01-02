"""gemini_cache.py - Gemini 사용량 데이터 캐싱 및 로컬 저장소 관리 (Windows).

계정 해시(account)를 함께 보존하고, 캐시 로드 시 resets_at 기준 reset_str을
실시간으로 재계산한다. 구형 Windows 캐시 포맷({"t": ..., "data": ...})도 하위 호환 로드.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import config
import fileio
from gemini_api import Status
from models import Limit, format_reset_delta, parse_reset_iso

STALE_AFTER = 60 * 60       # 60분
DIM_AFTER = 24 * 60 * 60    # 24시간


def cache_path() -> Path:
    return config.config_dir() / "last_gemini_usage.json"


def save_cache(s: Status) -> None:
    try:
        data = {
            "t": time.time(),
            "plan": s.plan,
            "account": s.account,
            "session": {
                "percent": s.session.percent,
                "severity": s.session.severity,
                "resets_at": s.session.resets_at.isoformat() if s.session.resets_at else None,
                "reset_str": s.session.reset_str,
            },
            "weekly": {
                "percent": s.weekly.percent,
                "severity": s.weekly.severity,
                "resets_at": s.weekly.resets_at.isoformat() if s.weekly.resets_at else None,
                "reset_str": s.weekly.reset_str,
            },
        }
        fileio.atomic_write(cache_path(), json.dumps(data, ensure_ascii=False))
    except OSError:
        pass


def load_cache() -> tuple[Status, float] | None:
    p = cache_path()
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        raw_t = raw.get("t", 0.0)
        t = (
            float(raw_t)
            if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool)
            else 0.0
        )
        age = max(0.0, time.time() - t)

        # 구형 Windows 포맷({"t": ..., "data": {"session": ..., "weekly": ...}}) 하위 호환
        body = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        sess = body.get("session") if isinstance(body.get("session"), dict) else {}
        week = body.get("weekly") if isinstance(body.get("weekly"), dict) else {}

        sess_reset = parse_reset_iso(sess.get("resets_at"))
        week_reset = parse_reset_iso(week.get("resets_at"))

        s = Status(
            session=Limit(
                percent=sess.get("percent"),
                severity=sess.get("severity", "normal"),
                resets_at=sess_reset,
                is_active=sess.get("is_active", True),
                reset_str=(
                    format_reset_delta(sess_reset)
                    if sess_reset is not None
                    else sess.get("reset_str")
                ),
            ),
            weekly=Limit(
                percent=week.get("percent"),
                severity=week.get("severity", "normal"),
                resets_at=week_reset,
                is_active=week.get("is_active", True),
                reset_str=(
                    format_reset_delta(week_reset)
                    if week_reset is not None
                    else week.get("reset_str")
                ),
            ),
            ok=True,
            plan=body.get("plan") if "plan" in body else raw.get("plan"),
            account=body.get("account") if "account" in body else raw.get("account"),
        )
        return s, age
    except Exception:
        return None


if __name__ == "__main__":
    res = load_cache()
    if res:
        st, age = res
        print(f"Gemini 5h: {st.session.percent}% | Weekly: {st.weekly.percent}% | Age: {age:.0f}s")
    else:
        print("No cache")
