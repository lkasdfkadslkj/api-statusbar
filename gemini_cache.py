"""gemini_cache.py - Gemini 사용량 데이터 캐싱 및 관리.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import config
import fileio
from gemini_api import Status
from models import Limit, format_reset_delta, parse_reset_iso

STALE_AFTER = 60 * 60  # 60분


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
        data = json.loads(p.read_text(encoding="utf-8"))
        raw_t = data.get("t", 0.0)
        t = float(raw_t) if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool) else 0.0
        age = max(0.0, time.time() - t)
        sess = data.get("session") or {}
        week = data.get("weekly") or {}
        sess_reset = parse_reset_iso(sess.get("resets_at"))
        week_reset = parse_reset_iso(week.get("resets_at"))

        s = Status(
            session=Limit(
                percent=sess.get("percent"),
                severity=sess.get("severity", "normal"),
                resets_at=sess_reset,
                is_active=True,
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
                is_active=True,
                reset_str=(
                    format_reset_delta(week_reset)
                    if week_reset is not None
                    else week.get("reset_str")
                ),
            ),
            ok=True,
            plan=data.get("plan"),
            account=data.get("account"),
        )
        return s, age
    except Exception:
        return None


if __name__ == "__main__":
    res = load_cache()
    if res:
        st, age = res
        print(f"5h: {st.session.percent}% | Weekly: {st.weekly.percent}% | Age: {age:.0f}s")
    else:
        print("No cache")
