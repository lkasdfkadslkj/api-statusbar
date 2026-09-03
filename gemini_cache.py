"""gemini_cache.py - Gemini 사용량 데이터 캐싱 및 로컬 저장소 관리 (Windows).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import config
import gemini_api as api
from gemini_api import Status

STALE_AFTER = 60 * 60       # 60분
DIM_AFTER = 24 * 60 * 60    # 24시간


def cache_path() -> Path:
    return config.config_dir() / "last_gemini_usage.json"


def save_cache(s: Status) -> None:
    try:
        p = cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "t": time.time(),
            "data": api.status_to_dict(s),
        }
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def load_cache() -> tuple[Status, float] | None:
    p = cache_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        t = data.get("t", 0.0)
        age = time.time() - t
        d = data.get("data")
        if not d:
            sess = data.get("session") or {}
            week = data.get("weekly") or {}
            d = {"session": sess, "weekly": week, "ok": True}
        s = api.status_from_dict(d)
        # 리셋 시각 차이 업데이트
        if s.session.resets_at:
            s.session.reset_str = api.format_reset_delta(s.session.resets_at)
        if s.weekly.resets_at:
            s.weekly.reset_str = api.format_reset_delta(s.weekly.resets_at)
        return s, age
    except Exception:
        return None


def read_latest() -> tuple[Status, float] | None:
    """최신 Gemini 상태 및 나이(초) 반환."""
    s = api.get_status()
    if s.ok:
        save_cache(s)
        return s, 0.0
    return load_cache()


if __name__ == "__main__":
    res = read_latest()
    if res:
        st, age = res
        print(f"Gemini 5h: {st.session.percent}% | Weekly: {st.weekly.percent}% | Age: {age:.0f}s")
    else:
        print("No cache")
