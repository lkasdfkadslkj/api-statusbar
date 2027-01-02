import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import claude_statusline
import config
import desktop_cache
import taskbar
import usage_api as api


def _claude_status(percent=0, error=None, retry_after=None, plan="Max"):
    limit = api.Limit(percent, "normal", None, percent is not None)
    return api.Status(
        limit, limit, 0, 0, ok=error is None, error=error, retry_after=retry_after, plan=plan
    )


class ClaudeStatuslineAndCacheTests(unittest.TestCase):
    def test_statusline_windows_appdata_path_and_atomic_write(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(claude_statusline.sys, "platform", "win32"), \
                 patch.dict(os.environ, {"APPDATA": td}, clear=False):
                expected = Path(td) / "claude-usage-tray" / "claude_code_usage.json"
                self.assertEqual(claude_statusline._tray_cache_path(), expected)
                claude_statusline.write_tray_cache(
                    {
                        "rate_limits": {
                            "five_hour": {"used_percentage": 41.6, "resets_at": 1800003600},
                            "seven_day": {"used_percentage": 22.1, "resets_at": "2027-01-08T00:00:00Z"},
                        }
                    }
                )
                self.assertTrue(expected.exists())
                saved = json.loads(expected.read_text(encoding="utf-8"))
                self.assertAlmostEqual(saved["five_hour"]["used_percentage"], 41.6)
                self.assertAlmostEqual(saved["seven_day"]["used_percentage"], 22.1)

    def test_statusline_cp949_subprocess_handles_korean_paths(self):
        # P1-2 회귀: 한국어 Windows(CP949) 환경에서 한글 경로 UTF-8 JSON 기록
        payload = {
            "cwd": r"C:\Users\사용자\문서\프로젝트",
            "model": {"display_name": "Opus"},
            "rate_limits": {
                "five_hour": {"used_percentage": 42, "resets_at": 1900000000},
                "seven_day": {"used_percentage": 10},
            },
        }
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with tempfile.TemporaryDirectory() as td:
            env = dict(
                os.environ,
                HOME=td,
                APPDATA=td,
                XDG_CONFIG_HOME=td,
                PYTHONIOENCODING="cp949",
            )
            script = str(Path(claude_statusline.__file__).resolve())
            proc = subprocess.run(
                [sys.executable, script],
                input=raw,
                capture_output=True,
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0)
            written = list(Path(td).rglob("claude_code_usage.json"))
            self.assertEqual(len(written), 1)
            saved = json.loads(written[0].read_text(encoding="utf-8"))
            self.assertEqual(saved["five_hour"]["used_percentage"], 42)
            self.assertEqual(saved["seven_day"]["used_percentage"], 10)

    def test_three_source_cache_picks_newest_timestamp(self):
        now = 1800000000.0
        with tempfile.TemporaryDirectory() as td:
            sl_path = Path(td) / "claude_code_usage.json"
            rc_path = Path(td) / "runcat-usage.json"
            dk_path = Path(td) / "plan-usage-history.json"

            # Desktop: oldest (now - 600)
            dk_path.write_text(
                json.dumps({"samples": [{"t": int((now - 600) * 1000), "org": "org1", "u": {"fh": 10, "sd": 20}}]}),
                encoding="utf-8",
            )
            # RunCat: middle (now - 300)
            rc_dt = datetime.fromtimestamp(now - 300, tz=timezone.utc).isoformat()
            rc_path.write_text(
                json.dumps(
                    {
                        "lastUpdatedDate": rc_dt,
                        "metrics": [
                            {"title": "5h", "normalizedValue": 0.35},
                            {"title": "7d", "normalizedValue": 0.50},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            # StatusLine: newest (now - 30)
            sl_path.write_text(
                json.dumps(
                    {
                        "t": now - 30,
                        "five_hour": {"used_percentage": 64, "resets_at": now + 3600},
                        "seven_day": {"used_percentage": 77, "resets_at": now + 86400},
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(desktop_cache, "STATUSLINE_CACHE_PATH", sl_path), \
                 patch.object(desktop_cache, "RUNCAT_CACHE_PATH", rc_path), \
                 patch.object(desktop_cache, "CACHE_PATH", dk_path), \
                 patch.object(desktop_cache, "_msix_desktop_cache_paths", return_value=[]), \
                 patch.object(desktop_cache.time, "time", return_value=now), \
                 patch.object(desktop_cache.claude_plan, "read_plan", return_value="Pro"):
                s, age = desktop_cache.read_latest()
                self.assertEqual(s.session.percent, 64)
                self.assertEqual(s.weekly.percent, 77)
                self.assertAlmostEqual(age, 30.0)
                self.assertIsNotNone(s.session.resets_at)

    def test_msix_claude_desktop_paths_discovered_and_newest_picked(self):
        # 최신 MSIX(%LOCALAPPDATA%\Claude-Data\anthropicpbc.claude_*) 및
        # 구 MSIX(%LOCALAPPDATA%\Packages\AnthropicPBC.Claude_*\LocalCache\Roaming\Claude) 탐색 검증
        now = 1800000000.0
        with tempfile.TemporaryDirectory() as td:
            local = Path(td) / "Local"
            missing = Path(td) / "missing.json"

            # 구 MSIX 캐시 (더 오래된 값: 5h=20, 7d=30)
            old_msix = (
                local
                / "Packages"
                / "AnthropicPBC.Claude_pzs8sxrjxfjjc"
                / "LocalCache"
                / "Roaming"
                / "Claude"
                / "plan-usage-history.json"
            )
            old_msix.parent.mkdir(parents=True)
            old_msix.write_text(
                json.dumps({"samples": [{"t": int((now - 600) * 1000), "org": "org1", "u": {"fh": 20, "sd": 30}}]}),
                encoding="utf-8",
            )

            # 최신 MSIX 캐시 (최신 값: 5h=50, 7d=55)
            new_msix = (
                local
                / "Claude-Data"
                / "anthropicpbc.claude_pzs8sxrjxfjjc"
                / "plan-usage-history.json"
            )
            new_msix.parent.mkdir(parents=True)
            new_msix.write_text(
                json.dumps({"samples": [{"t": int((now - 60) * 1000), "org": "org1", "u": {"fh": 50, "sd": 55}}]}),
                encoding="utf-8",
            )

            with patch.object(desktop_cache, "STATUSLINE_CACHE_PATH", missing), \
                 patch.object(desktop_cache, "RUNCAT_CACHE_PATH", missing), \
                 patch.object(desktop_cache, "CACHE_PATH", missing), \
                 patch.dict(os.environ, {"LOCALAPPDATA": str(local)}, clear=False), \
                 patch.object(desktop_cache.time, "time", return_value=now), \
                 patch.object(desktop_cache.claude_plan, "read_plan", return_value="Pro"):
                s, age = desktop_cache.read_latest()
                self.assertEqual(s.session.percent, 50)
                self.assertEqual(s.weekly.percent, 55)
                self.assertAlmostEqual(age, 60.0)
                self.assertEqual(s.plan, "Pro")

            # 최신 MSIX가 없을 때도 구 MSIX 경로만으로 정상 판독되는지 확인
            new_msix.unlink()
            with patch.object(desktop_cache, "STATUSLINE_CACHE_PATH", missing), \
                 patch.object(desktop_cache, "RUNCAT_CACHE_PATH", missing), \
                 patch.object(desktop_cache, "CACHE_PATH", missing), \
                 patch.dict(os.environ, {"LOCALAPPDATA": str(local)}, clear=False), \
                 patch.object(desktop_cache.time, "time", return_value=now), \
                 patch.object(desktop_cache.claude_plan, "read_plan", return_value="Pro"):
                s2, age2 = desktop_cache.read_latest()
                self.assertEqual(s2.session.percent, 20)
                self.assertEqual(s2.weekly.percent, 30)
                self.assertAlmostEqual(age2, 600.0)


class ClaudeRefreshTests(unittest.TestCase):
    def setUp(self):
        self.ctrl = taskbar.UsageController()
        self.cfg = dict(config.DEFAULTS, service="claude", services=["claude"], poll_seconds=900)
        patches = [
            patch.object(config, "load", return_value=self.cfg),
            patch.object(config, "save_cache"),
            patch.object(taskbar.token_store, "has_credentials", return_value=True),
            patch.object(taskbar.time, "time", return_value=100000.0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.cache = patch.object(taskbar.desktop_cache, "read_latest").start()
        self.fetch = patch.object(taskbar.api, "get_status").start()
        self.addCleanup(patch.stopall)

    def test_fresh_cache_avoids_api_on_auto(self):
        self.cache.return_value = (_claude_status(12), 300)
        s = self.ctrl.fetch_claude(force=False)
        self.assertEqual(s.session.percent, 12)
        self.fetch.assert_not_called()

    def test_ten_minute_cache_fetches_and_keeps_newer_api_value(self):
        self.cache.return_value = (_claude_status(0), 600)
        self.fetch.return_value = _claude_status(25)
        self.assertEqual(self.ctrl.fetch_claude(force=False).session.percent, 25)
        self.assertEqual(self.ctrl.fetch_claude(force=False).session.percent, 25)
        self.assertEqual(self.fetch.call_count, 1)

    def test_manual_refresh_bypasses_fresh_cache_but_respects_429_cooldown(self):
        self.cache.return_value = (_claude_status(15), 30)
        self.fetch.return_value = _claude_status(None, error="HTTP 429", retry_after=None)
        s1 = self.ctrl.fetch_claude(force=True)
        # 실패해도 직전 유효값(15%) 유지
        self.assertEqual(s1.session.percent, 15)
        self.assertEqual(self.fetch.call_count, 1)
        # Retry-After 없는 429도 poll_seconds 쿨다운 적용 → 재수동 새로고침 차단
        s2 = self.ctrl.fetch_claude(force=True)
        self.assertEqual(s2.session.percent, 15)
        self.assertEqual(self.fetch.call_count, 1)

    def test_manual_failure_preserves_old_value_and_exposes_error_and_age(self):
        self.cache.return_value = (_claude_status(7), 4 * 3600)
        self.fetch.return_value = _claude_status(None, error="로그인 필요")
        self.ctrl.refresh_services(["claude"], force=True)
        self.assertEqual(self.ctrl.get_icon_status("claude").session.percent, 7)
        tip = self.ctrl.tooltip()
        self.assertIn("오래된 값", tip)
        self.assertIn("로그인 필요", tip)
        self.assertIn("마지막 갱신:", tip)

    def test_desktop_only_user_without_cli_credentials_skips_auto_api_and_avoids_dim(self):
        # Claude Desktop 단독 사용자(CLI 토큰 없음)는 자동 폴링과 수동 새로고침 모두
        # 로컬 캐시를 유지하며 API 오류/dim으로 고착되지 않아야 함
        self.cache.return_value = (_claude_status(50, plan="Pro"), 20 * 60)
        with patch.object(taskbar.token_store, "has_credentials", return_value=False):
            s = self.ctrl.fetch_claude(force=False)
            self.ctrl.apply_status(s, "claude")
            self.fetch.assert_not_called()
            self.assertIsNone(self.ctrl._claude_error)
            self.assertEqual(s.session.percent, 50)
            self.assertFalse(self.ctrl.render_items()[0].dim)

            # 수동 새로고침(force=True) 시에도 동일 로컬 캐시면 API 미호출 + "로컬 캐시 표시" 플래시 + dim 없음
            s2 = self.ctrl.fetch_claude(force=True)
            self.ctrl.apply_status(s2, "claude")
            self.fetch.assert_not_called()
            self.assertIsNone(self.ctrl._claude_error)
            self.assertFalse(self.ctrl.render_items()[0].dim)
            self.assertEqual(self.ctrl.current_flash(), "로컬 캐시 표시")

            # Desktop 앱이 더 최신 샘플을 쓴 뒤 수동 새로고침하면 "갱신됨 ✓" 플래시
            self.cache.return_value = (_claude_status(55, plan="Pro"), 10)
            s3 = self.ctrl.fetch_claude(force=True)
            self.ctrl.apply_status(s3, "claude")
            self.fetch.assert_not_called()
            self.assertEqual(s3.session.percent, 55)
            self.assertEqual(self.ctrl.current_flash(), "갱신됨 ✓")

        # 반대로 로컬 캐시도 없고 CLI 토큰도 없는(previous is None) 경우에는 기존대로 안내 표시
        ctrl_empty = taskbar.UsageController()
        self.cache.return_value = None
        self.fetch.return_value = _claude_status(None, error="토큰 없음 · claude auth login 필요")
        with patch.object(taskbar.token_store, "has_credentials", return_value=False):
            ctrl_empty.fetch_claude(force=True)
            self.assertEqual(self.fetch.call_count, 1)
            self.assertIn("claude auth login 필요", ctrl_empty._claude_error)

        # R-3 회귀: 메모리에 오래된 previous(예: last_usage.json)만 있고 실제 로컬 캐시(desktop_cache)가 없으면
        # "로컬 캐시 표시"로 덮어쓰지 않고 로그인 안내를 표시해야 함
        ctrl_stale_disk = taskbar.UsageController()
        ctrl_stale_disk.accept(_claude_status(40, plan="Pro"), 90000.0, "claude")
        self.cache.return_value = None
        with patch.object(taskbar.token_store, "has_credentials", return_value=False):
            ctrl_stale_disk.fetch_claude(force=True)
            self.assertEqual(self.fetch.call_count, 2)
            self.assertIn("claude auth login 필요", ctrl_stale_disk._claude_error)

    def test_update_text_stale_threshold_separated_from_10m_fallback(self):
        # R-1 회귀: 15분 정상 주기(예: 12분 전)에서는 "오래된 값" 미표시, 20분 이상 경과 시 표시
        self.ctrl._service_sample_ts["claude"] = 100000.0 - 12 * 60
        self.assertNotIn("오래된 값", self.ctrl.update_text("claude"))
        self.ctrl._service_sample_ts["claude"] = 100000.0 - 21 * 60
        self.assertIn("오래된 값", self.ctrl.update_text("claude"))

    def test_manual_refresh_during_auto_poll_clears_flash_promptly(self):
        # R-4 회귀: 자동 조회가 서비스 락을 쥐고 있을 때 수동 새로고침이 끝나면 "새로고침…" 문구 즉시 제거
        lock = self.ctrl._service_locks["claude"]
        lock.acquire()
        try:
            started = self.ctrl.refresh_async(["claude"], force=True)
            self.assertTrue(started)
            deadline = time.monotonic() + 1.0
            while self.ctrl._manual_refresh_lock.locked() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIsNone(self.ctrl.current_flash())
        finally:
            lock.release()

    def test_update_text_handles_windows_msvcrt_small_timestamp_error(self):
        # Windows MSVCRT는 작은 타임스탬프에 fromtimestamp OSError를 던질 수 있으므로 안전 폴백
        self.ctrl._service_sample_ts["claude"] = 85600.0
        with patch.object(taskbar, "datetime") as mock_dt:
            mock_dt.fromtimestamp.side_effect = OSError(22, "Invalid argument")
            txt = self.ctrl.update_text("claude")
            self.assertIn("마지막 갱신: --/-- --:--", txt)

    def test_sleep_resume_resets_poll_timer_but_keeps_429_cooldown(self):
        self.ctrl._last_fallback = 50000.0
        self.ctrl._retry_until = 100500.0
        resumed = self.ctrl.handle_sleep_resume(elapsed=400.0, check=20)
        self.assertTrue(resumed)
        self.assertEqual(self.ctrl._last_fallback, 0.0)
        self.assertEqual(self.ctrl._retry_until, 100500.0)

    def test_repeated_manual_refresh_drops_duplicates(self):
        # P1-3 회귀: 연속 강제 새로고침 5회 시 /usage API 호출은 1회만 실행
        self.cache.return_value = None
        calls = []

        def slow_get():
            calls.append(1)
            time.sleep(0.15)
            return _claude_status(21)

        self.fetch.side_effect = slow_get
        accepted = [self.ctrl.refresh_async(force=True) for _ in range(5)]
        self.assertEqual(sum(1 for ok in accepted if ok), 1)
        # 백그라운드 스레드 완료 대기
        deadline = time.monotonic() + 2.0
        while self.ctrl._manual_refresh_lock.locked() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(calls), 1)

    def test_redraw_pending_resets_on_schedule_failure(self):
        # P2-6 회귀: root.after 실패 시 _redraw_pending이 영구 True로 고착되지 않아야 함
        app = object.__new__(taskbar.TaskbarApp)
        app._redraw_pending = False
        app.controller = self.ctrl

        class BrokenRoot:
            def after(self, *args):
                raise RuntimeError("main thread is not in main loop")

        app.root = BrokenRoot()
        app._request_redraw()
        self.assertFalse(app._redraw_pending)


if __name__ == "__main__":
    unittest.main()
