import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import config
import gemini_api
import gemini_cache
import models
import taskbar


def _gem_status(pct=10, plan="Google AI Pro", account="acct_aaa", ok=True, error=None):
    lim = models.Limit(pct, models.severity(pct), None, pct is not None)
    return gemini_api.Status(lim, lim, ok=ok, error=error, plan=plan, account=account)


class GeminiCacheTests(unittest.TestCase):
    def test_save_and_load_preserves_account_and_recomputes_reset_str(self):
        future = datetime.now(timezone.utc) + timedelta(hours=2, minutes=15)
        st = gemini_api.Status(
            session=models.Limit(35, "normal", future, True, reset_str="오래된 문구"),
            weekly=models.Limit(15, "normal", None, True, reset_str=None),
            ok=True,
            plan="Google AI Pro",
            account="abcdef0123456789",
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "last_gemini_usage.json"
            with patch.object(gemini_cache, "cache_path", return_value=p):
                gemini_cache.save_cache(st)
                loaded, age = gemini_cache.load_cache()
                self.assertEqual(loaded.account, "abcdef0123456789")
                self.assertEqual(loaded.plan, "Google AI Pro")
                self.assertEqual(loaded.session.percent, 35)
                self.assertIn("시간", loaded.session.reset_str)
                self.assertNotEqual(loaded.session.reset_str, "오래된 문구")
                self.assertGreaterEqual(age, 0.0)

    def test_load_legacy_windows_nested_cache_format(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "last_gemini_usage.json"
            p.write_text(
                json.dumps(
                    {
                        "t": 1700000000.0,
                        "data": {
                            "session": {"percent": 44, "severity": "normal", "resets_at": None},
                            "weekly": {"percent": 12, "severity": "normal", "resets_at": None},
                            "plan": "Google AI Pro",
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(gemini_cache, "cache_path", return_value=p):
                loaded, _ = gemini_cache.load_cache()
                self.assertEqual(loaded.session.percent, 44)
                self.assertEqual(loaded.weekly.percent, 12)
                self.assertEqual(loaded.plan, "Google AI Pro")


class GeminiRefreshTests(unittest.TestCase):
    def setUp(self):
        self.ctrl = taskbar.UsageController()
        self.cfg = dict(
            config.DEFAULTS,
            service="gemini",
            services=["gemini"],
            gemini_poll_seconds=300,
        )
        self.now = 200000.0
        patches = [
            patch.object(config, "load", return_value=self.cfg),
            patch.object(taskbar.time, "time", side_effect=lambda: self.now),
            patch.object(gemini_cache, "load_cache", return_value=None),
            patch.object(gemini_cache, "save_cache"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_agy_preferred_over_language_server(self):
        with patch.object(gemini_api, "find_agy", return_value="C:\\agy.cmd"), \
             patch.object(gemini_api, "fetch_agy_statusline", return_value={"quota": {"gemini_5h": {"remaining_fraction": 0.4}}}) as agy_fn, \
             patch.object(gemini_api, "_discover_language_server") as ls_fn:
            s = gemini_api.get_status()
            self.assertTrue(s.ok)
            self.assertEqual(s.session.percent, 60)
            agy_fn.assert_called_once()
            ls_fn.assert_not_called()

    def test_temp_dir_cleanup_permission_error_does_not_replace_success(self):
        # P1-1 회귀: 임시 폴더 정리가 PermissionError로 실패해도 성공 결과 유지
        real_rmtree = gemini_api.shutil.rmtree
        created_dirs = []

        def failing_rmtree(path, ignore_errors=False):
            created_dirs.append(path)
            if not ignore_errors:
                raise PermissionError(32, "in use")
            real_rmtree(path, ignore_errors=True)

        payload = {"quota": {"gemini-5h": {"remaining_fraction": 0.5}}, "plan_tier": "Pro"}
        with patch.object(gemini_api, "find_agy", return_value="/usr/local/bin/agy"), \
             patch.object(gemini_api, "_fetch_agy_posix", return_value=payload), \
             patch.object(gemini_api.win_conpty, "ConPtyProcess", return_value=object()), \
             patch.object(gemini_api, "_poll_agy_output", return_value=payload), \
             patch.object(gemini_api.shutil, "rmtree", side_effect=failing_rmtree), \
             patch.object(gemini_api.time, "sleep"):
            s = gemini_api.get_status()
        self.assertTrue(s.ok)
        self.assertEqual(s.session.percent, 50)
        self.assertEqual(s.plan, "Pro")
        self.assertTrue(created_dirs)

    def test_account_switch_does_not_leak_previous_plan(self):
        s_a = _gem_status(20, plan="Google AI Ultra", account="hash_account_a")
        s_b_no_plan = _gem_status(5, plan=None, account="hash_account_b")
        s_a_no_plan = _gem_status(25, plan=None, account="hash_account_a")

        with patch.object(gemini_api, "get_status", side_effect=[s_a, s_a_no_plan, s_b_no_plan]):
            r1 = self.ctrl.fetch_gemini(force=True)
            self.assertEqual(r1.plan, "Google AI Ultra")

            # 동일 계정에서 일시적으로 plan_tier 누락 → 기존 플랜 유지
            self.now += 10
            r2 = self.ctrl.fetch_gemini(force=True)
            self.assertEqual(r2.plan, "Google AI Ultra")

            # 다른 Google 계정으로 전환 시 이전 계정 플랜을 절대 이어받지 않음
            self.now += 10
            r3 = self.ctrl.fetch_gemini(force=True)
            self.assertIsNone(r3.plan)
            self.assertEqual(r3.account, "hash_account_b")

    def test_exponential_backoff_and_manual_reset(self):
        fail = _gem_status(None, plan=None, account=None, ok=False, error="연결 실패")
        ok_s = _gem_status(30, plan="Google AI Pro", account="acct1")
        with patch.object(gemini_api, "get_status", side_effect=[fail, fail, ok_s]) as mock_get:
            self.ctrl.fetch_gemini(force=False)
            self.assertEqual(mock_get.call_count, 1)
            self.assertEqual(self.ctrl._gemini_backoff, 20.0)

            # 백오프 기간(10초) 안에서는 자동 재조회 건너뜀
            self.now += 5
            self.ctrl.fetch_gemini(force=False)
            self.assertEqual(mock_get.call_count, 1)

            # 10초 경과 후 재실패 → 백오프 20→40
            self.now += 6
            self.ctrl.fetch_gemini(force=False)
            self.assertEqual(mock_get.call_count, 2)
            self.assertEqual(self.ctrl._gemini_backoff, 40.0)

            # 수동 새로고침은 백오프를 리셋하고 즉시 재시도
            self.now += 1
            res = self.ctrl.fetch_gemini(force=True)
            self.assertTrue(res.ok)
            self.assertEqual(res.session.percent, 30)
            self.assertEqual(self.ctrl._gemini_backoff, 10.0)


if __name__ == "__main__":
    unittest.main()
