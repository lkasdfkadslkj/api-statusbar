import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import claude_statusline
import desktop_cache
import tray
import usage_api as api


def status(percent=0, error=None, retry_after=None):
    limit = api.Limit(percent, "normal", None, True)
    return api.Status(limit, limit, 0, 0, ok=error is None,
                      error=error, retry_after=retry_after)


class ClaudeRefreshTests(unittest.TestCase):
    def setUp(self):
        patches = [
            patch.object(tray, "_current_service", return_value="claude"),
            patch.object(tray, "_service_status", {"claude": None}),
            patch.object(tray, "_service_display_status", {"claude": None, "gemini": None, "codex": None}),
            patch.object(tray, "_service_sample_ts", {"claude": 0.0}),
            patch.object(tray, "_state", {"status": None}),
            patch.object(tray, "_last_fallback", 0.0),
            patch.object(tray, "_retry_until", 0.0),
            patch.object(tray, "_claude_error", None),
            patch.object(tray, "_claude_error_ts", 0.0),
            patch.object(tray.time, "time", return_value=100000.0),
            patch.object(tray.config, "load", return_value={"poll_seconds": 900}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.cache = patch.object(tray.desktop_cache, "read_latest").start()
        self.addCleanup(patch.stopall)
        self.fetch = patch.object(tray.api, "get_status").start()

    def test_fresh_cache_avoids_api(self):
        self.cache.return_value = (status(12), 300)
        self.assertEqual(tray._fetch_claude().session.percent, 12)
        self.fetch.assert_not_called()

    def test_ten_minute_cache_fetches_and_keeps_newer_api_value(self):
        self.cache.return_value = (status(0), 600)
        self.fetch.return_value = status(25)
        self.assertEqual(tray._fetch_claude().session.percent, 25)
        self.assertEqual(tray._fetch_claude().session.percent, 25)
        self.assertEqual(self.fetch.call_count, 1)

    def test_manual_failure_shows_staleness_and_error_with_old_value(self):
        self.cache.return_value = (status(7), 4 * 3600)
        self.fetch.return_value = status(None, "로그인 필요")
        tray._refresh_now_impl(None)
        self.assertEqual(tray._state["status"].session.percent, 7)
        self.assertIn("오래된 값", tray._tooltip())
        self.assertIn("로그인 필요", tray._tooltip())
        self.assertEqual(tray._service_sample_ts["claude"], 85600)
        tray._fetch_claude()
        self.assertEqual(self.fetch.call_count, 1)

    def test_failure_without_cache_is_visible_and_does_not_date_sample(self):
        self.cache.return_value = None
        self.fetch.return_value = status(None, "로그인 필요")
        tray._refresh_now_impl(None)
        self.assertIn("로그인 필요", tray._tooltip())
        self.assertEqual(tray._service_sample_ts["claude"], 0)
        self.cache.return_value = (status(3), 30)
        self.assertEqual(tray._fetch_claude().session.percent, 3)

    def test_manual_refresh_respects_server_cooldown(self):
        self.cache.return_value = (status(8), 1200)
        self.fetch.return_value = status(None, "HTTP 429", 1800)
        tray._refresh_now_impl(None)
        tray._refresh_now_impl(None)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertIn("30분 후 재시도", tray._mi_update(None))

    def test_new_cache_clears_error_old_cache_does_not(self):
        self.cache.return_value = (status(0), 1200)
        self.fetch.return_value = status(None, "조회 실패")
        tray._fetch_claude()
        tray._fetch_claude()
        self.assertEqual(tray._claude_error, "조회 실패")
        with patch.object(tray.time, "time", return_value=100100):
            self.cache.return_value = (status(9), 10)
            self.assertEqual(tray._fetch_claude().session.percent, 9)
        self.assertIsNone(tray._claude_error)

    def test_success_clears_error_and_manual_updates_poll_timer(self):
        self.cache.return_value = None
        self.fetch.side_effect = [status(None, "HTTP 503"), status(20)]
        tray._refresh_now_impl(None)
        tray._refresh_now_impl(None)
        self.assertIsNone(tray._claude_error)
        self.assertEqual(tray._state["status"].session.percent, 20)
        tray._fetch_claude()
        self.assertEqual(self.fetch.call_count, 2)


class ClaudeStatuslineCacheTests(unittest.TestCase):
    def test_statusline_writer_saves_rate_limits_and_skips_empty_startup(self):
        with tempfile.TemporaryDirectory() as td:
            cache_file = Path(td) / "claude_code_usage.json"
            future_5h = int((datetime.now(timezone.utc) + timedelta(hours=3, minutes=20)).timestamp())
            future_7d = int((datetime.now(timezone.utc) + timedelta(days=5)).timestamp())
            with patch.object(claude_statusline, "_tray_cache_path", return_value=cache_file):
                # 초기 빈 세션은 파일을 덮어쓰지 않아야 함
                claude_statusline.write_tray_cache({"model": {"display_name": "Opus"}})
                self.assertFalse(cache_file.exists())

                claude_statusline.write_tray_cache({
                    "model": {"display_name": "Opus"},
                    "rate_limits": {
                        "five_hour": {"used_percentage": 24.4, "resets_at": future_5h},
                        "seven_day": {"used_percentage": 41.2, "resets_at": future_7d},
                    },
                })
                self.assertTrue(cache_file.exists())
                # 이후 다른 터미널에서 빈 세션이 켜져도 기존 값 유지
                claude_statusline.write_tray_cache({"rate_limits": {}})

            with patch.object(desktop_cache, "STATUSLINE_CACHE_PATH", cache_file), \
                 patch.object(desktop_cache, "RUNCAT_CACHE_PATH", Path(td) / "missing-runcat.json"), \
                 patch.object(desktop_cache, "CACHE_PATH", Path(td) / "missing-desktop.json"), \
                 patch.object(desktop_cache.claude_plan, "read_plan", return_value="Max"):
                loaded = desktop_cache.read_latest()
        self.assertIsNotNone(loaded)
        st, age = loaded
        self.assertLess(age, 10)
        self.assertEqual((st.session.percent, st.weekly.percent, st.plan), (24, 41, "Max"))
        self.assertIsNotNone(st.session.resets_at)
        self.assertIsNotNone(st.weekly.resets_at)

        with patch.object(tray, "_current_service", return_value="claude"), \
             patch.dict(tray._state, {"status": st}):
            self.assertIn("시간", tray._mi_session(None))
            self.assertIn("일", tray._mi_weekly(None))
            self.assertIn("리셋:", tray._tooltip())

    def test_picks_newest_among_statusline_runcat_and_desktop(self):
        with tempfile.TemporaryDirectory() as td:
            sl_path = Path(td) / "claude_code_usage.json"
            rc_path = Path(td) / "runcat-usage.json"
            dt_path = Path(td) / "plan-usage-history.json"

            dt_path.write_text(json.dumps({
                "version": 2,
                "samples": [{"t": 1000 * 1000, "org": "org1", "u": {"fh": 10, "sd": 5}}],
            }), encoding="utf-8")
            rc_path.write_text(json.dumps({
                "lastUpdatedDate": "2026-11-29T10:00:00Z",
                "metrics": [
                    {"title": "5h", "normalizedValue": 0.33},
                    {"title": "7d", "normalizedValue": 0.12},
                ],
            }), encoding="utf-8")
            sl_path.write_text(json.dumps({
                "t": datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc).timestamp(),
                "five_hour": {"used_percentage": 55, "resets_at": None},
                "seven_day": {"used_percentage": 18, "resets_at": None},
            }), encoding="utf-8")

            with patch.object(desktop_cache, "STATUSLINE_CACHE_PATH", sl_path), \
                 patch.object(desktop_cache, "RUNCAT_CACHE_PATH", rc_path), \
                 patch.object(desktop_cache, "CACHE_PATH", dt_path), \
                 patch.object(desktop_cache.claude_plan, "read_plan", return_value="Pro"):
                st, _ = desktop_cache.read_latest()
                self.assertEqual((st.session.percent, st.weekly.percent), (55, 18))

                sl_path.unlink()
                st2, _ = desktop_cache.read_latest()
                self.assertEqual((st2.session.percent, st2.weekly.percent), (33, 12))


if __name__ == "__main__":
    unittest.main()
