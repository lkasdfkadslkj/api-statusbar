import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import gemini_api as api
import gemini_cache
import tray


def make_status(session_pct=None, weekly_pct=None, *, session_reset=None,
                weekly_reset=None, session_reset_str=None, weekly_reset_str=None,
                plan="Google AI Pro", error=None):
    sess = api.Limit(session_pct, api._sev(session_pct), session_reset,
                     session_pct is not None, session_reset_str)
    week = api.Limit(weekly_pct, api._sev(weekly_pct), weekly_reset,
                     weekly_pct is not None, weekly_reset_str)
    return api.Status(sess, week, ok=error is None, error=error, plan=plan)


class GeminiCacheAndDiscoverTests(unittest.TestCase):
    def test_cache_recomputes_reset_str_and_marks_past_reset(self):
        now = datetime.now(timezone.utc)
        past = now - timedelta(days=2)
        future = now + timedelta(hours=3, minutes=15)
        raw = {
            "t": 1000.0,
            "plan": "Google AI Plus",
            "session": {
                "percent": 12,
                "severity": "normal",
                "resets_at": future.isoformat(),
                "reset_str": "오래된 문구",
            },
            "weekly": {
                "percent": 83,
                "severity": "warning",
                "resets_at": past.isoformat(),
                "reset_str": "2일 11시간 후",
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "last_gemini_usage.json"
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            with patch.object(gemini_cache, "cache_path", return_value=path):
                loaded = gemini_cache.load_cache()
        self.assertIsNotNone(loaded)
        st, age = loaded
        self.assertTrue(gemini_cache.is_stale(age))
        self.assertEqual(st.weekly.reset_str, "리셋 경과")
        self.assertNotEqual(st.session.reset_str, "오래된 문구")
        self.assertIn("시간", st.session.reset_str)

    def test_discover_distinguishes_missing_csrf_from_no_server(self):
        with patch.dict(api._ls_cache, {"csrf": None, "port": None}), \
             patch.object(api.subprocess, "check_output",
                          return_value=b"41531 /Applications/Antigravity.app/Contents/Resources/bin/language_server --standalone\n"):
            status = api.get_status()
        self.assertFalse(status.ok)
        self.assertIn("--csrf_token 없음", status.error)

        with patch.dict(api._ls_cache, {"csrf": None, "port": None}), \
             patch.object(api.subprocess, "check_output", return_value=b"1 /sbin/launchd\n"):
            status = api.get_status()
        self.assertFalse(status.ok)
        self.assertIn("찾을 수 없습니다", status.error)


class GeminiRefreshTests(unittest.TestCase):
    def setUp(self):
        patches = [
            patch.object(tray, "_current_service", return_value="gemini"),
            patch.object(tray, "_service_status", {"claude": None, "gemini": None, "codex": None}),
            patch.object(tray, "_service_sample_ts", {"claude": 0.0, "gemini": 0.0, "codex": 0.0}),
            patch.object(tray, "_state", {"status": None}),
            patch.object(tray, "_gemini_retry_until", 0.0),
            patch.object(tray, "_gemini_backoff", 10.0),
            patch.object(tray, "_gemini_error", None),
            patch.object(tray, "_gemini_error_ts", 0.0),
            patch.object(tray.time, "time", return_value=200000.0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.load_cache = patch.object(tray.gemini_cache, "load_cache").start()
        self.save_cache = patch.object(tray.gemini_cache, "save_cache").start()
        self.fetch = patch.object(tray.gemini_api, "get_status").start()
        self.addCleanup(patch.stopall)

    def test_manual_failure_with_stale_cache_shows_staleness_error_and_recomputed_reset(self):
        past = datetime.now(timezone.utc) - timedelta(days=3)
        stale_status = make_status(
            None, 83, weekly_reset=past, weekly_reset_str="2일 11시간 후", plan="Google AI Plus",
        )
        self.load_cache.return_value = (stale_status, 2 * 86400)
        self.fetch.return_value = make_status(
            error="Antigravity 로컬 서버 미지원(--csrf_token 없음)", plan=None,
        )

        tray._refresh_now_impl(None)

        self.assertEqual(tray._state["status"].weekly.percent, 83)
        self.assertEqual(tray._service_sample_ts["gemini"], 200000.0 - 2 * 86400)
        update = tray._mi_update(None)
        tooltip = tray._tooltip()
        self.assertIn("2일 전", update)
        self.assertIn("오래된 값", update)
        self.assertIn("--csrf_token 없음", update)
        self.assertIn("10초 후 재시도", update)
        self.assertIn("오래된 값", tooltip)
        self.assertIn("Gemini 플랜: Google AI Plus", tooltip)
        self.assertIn("리셋 경과", tray._mi_weekly(None))
        self.assertNotIn("2일 11시간 후", tooltip)

    def test_failure_without_cache_shows_error_and_respects_backoff(self):
        self.load_cache.return_value = None
        self.fetch.return_value = make_status(
            error="Antigravity Language Server를 찾을 수 없습니다.", plan=None,
        )

        first = tray._fetch_gemini()
        tray._apply_status(None, first)
        self.assertFalse(first.ok)
        self.assertEqual(tray._service_sample_ts["gemini"], 0.0)
        self.assertIn("찾을 수 없습니다", tray._tooltip())
        self.assertIn("사용량 갱신 대기 중", tray._mi_update(None))
        self.assertIn("10초 후 재시도", tray._mi_update(None))

        # 백오프 중 자동 조회는 프로세스 탐색/RPC 호출을 생략한다.
        second = tray._fetch_gemini()
        self.assertFalse(second.ok)
        self.assertEqual(self.fetch.call_count, 1)

        # 수동 새로고침은 백오프를 무시하고 즉시 재시도한다.
        tray._refresh_now_impl(None)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertIn("20초 후 재시도", tray._mi_update(None))

    def test_success_clears_error_saves_cache_and_resets_backoff(self):
        self.load_cache.return_value = None
        future = datetime.now(timezone.utc) + timedelta(hours=4)
        self.fetch.side_effect = [
            make_status(error="Antigravity 로컬 서버 응답 없음", plan=None),
            make_status(15, 22, session_reset=future, plan="Google AI Pro"),
        ]

        tray._refresh_now_impl(None)
        self.assertIsNotNone(tray._gemini_error)
        self.assertGreater(tray._gemini_retry_until, 0.0)

        tray._refresh_now_impl(None)
        self.assertIsNone(tray._gemini_error)
        self.assertEqual(tray._gemini_retry_until, 0.0)
        self.assertEqual(tray._gemini_backoff, 10.0)
        self.save_cache.assert_called_once()
        self.assertEqual(tray._state["status"].session.percent, 15)
        self.assertNotIn("조회 실패", tray._mi_update(None))
        self.assertNotIn("오래된 값", tray._mi_update(None))
        self.assertIn("Gemini 플랜: Google AI Pro", tray._tooltip())

    def test_apply_status_rejects_cross_service_status(self):
        import usage_api
        claude_status = usage_api.Status(
            usage_api.Limit(50, "normal", None, True),
            usage_api.Limit(20, "normal", None, True),
            0, 0,
        )
        tray._apply_status(None, claude_status)
        self.assertIsNone(tray._state["status"])


if __name__ == "__main__":
    unittest.main()
