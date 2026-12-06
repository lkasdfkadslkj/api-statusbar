import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import config
import launch_agent
import pill
import settings_window
import tray


class ConfigAndLaunchAgentTests(unittest.TestCase):
    def test_existing_config_without_menubar_display_keeps_both_columns(self):
        # 기존 config.json에 남아 있는 Windows용 "primary": "session" 때문에
        # macOS 기본 2열(both) 표시가 깨지면 안 된다.
        legacy_raw = {
            "service": "gemini",
            "primary": "session",
            "desktop_cache_check": 20,
            "poll_seconds": 900,
            "widget_x": 123,
            "custom_future_key": "keep_me",
        }
        norm = config.normalize(legacy_raw)
        self.assertEqual(norm["menubar_display"], "both")
        self.assertEqual(norm["service"], "gemini")
        self.assertEqual(norm["widget_x"], 123)
        self.assertEqual(norm["custom_future_key"], "keep_me")

    def test_normalize_clamps_and_rejects_invalid_values(self):
        bad = {
            "service": "unknown",
            "theme": "neon",
            "menubar_display": "invalid",
            "desktop_cache_check": True,
            "gemini_poll_seconds": 5,
            "poll_seconds": 30,  # 429 방지를 위해 최소 600초로 클램핑되어야 함
        }
        norm = config.normalize(bad)
        self.assertEqual(norm["service"], "claude")
        self.assertEqual(norm["theme"], "auto")
        self.assertEqual(norm["menubar_display"], "both")
        self.assertEqual(norm["desktop_cache_check"], 20)
        self.assertEqual(norm["gemini_poll_seconds"], 60)
        self.assertEqual(norm["poll_seconds"], 600)

    @unittest.skipUnless(sys.platform == "darwin", "macOS LaunchAgent 전용 테스트")
    def test_launch_agent_enable_and_disable_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            plist_file = Path(td) / "com.hanjaekyeong.claudeusage.plist"
            with patch.object(launch_agent, "plist_path", return_value=plist_file), \
                 patch.object(launch_agent.subprocess, "run") as run_mock:
                self.assertFalse(launch_agent.is_enabled())

                launch_agent.set_enabled(True)
                self.assertTrue(plist_file.is_file())
                self.assertTrue(launch_agent.is_enabled())
                parsed = plistlib.loads(plist_file.read_bytes())
                self.assertEqual(parsed["Label"], launch_agent.LABEL)
                self.assertTrue(parsed["RunAtLoad"])
                self.assertFalse(parsed["KeepAlive"])
                self.assertTrue(parsed["ProgramArguments"])
                run_mock.assert_called_once()

                launch_agent.set_enabled(False)
                self.assertFalse(plist_file.exists())
                self.assertFalse(launch_agent.is_enabled())


class RenderPillDisplayModeTests(unittest.TestCase):
    def test_render_pill_modes_geometry_isolation_and_no_clipping(self):
        for service in ("claude", "gemini", "codex"):
            for theme in ("auto", "light", "dark"):
                for sess, week in ((None, None), (0, 0), (9, 83), (45, 12), (100, 99)):
                    both_default = tray.render_pill(sess, week, theme, service)
                    both_explicit = tray.render_pill(sess, week, theme, service, "both")
                    only_sess = tray.render_pill(sess, week, theme, service, "session")
                    only_week = tray.render_pill(sess, week, theme, service, "weekly")

                    self.assertEqual(both_default.size, both_explicit.size)
                    self.assertEqual(both_default.tobytes(), both_explicit.tobytes())
                    self.assertEqual(both_default.height, pill.PILL_H)
                    self.assertEqual(only_sess.height, pill.PILL_H)
                    self.assertEqual(only_week.height, pill.PILL_H)

                    # 단일 항목 모드는 2열 모드보다 반드시 좁아야 하며 알파 픽셀이 잘리지 않아야 한다.
                    self.assertLess(only_sess.width, both_default.width)
                    self.assertLess(only_week.width, both_default.width)
                    for img in (both_default, only_sess, only_week):
                        bbox = img.getchannel("A").getbbox()
                        self.assertIsNotNone(bbox)
                        self.assertGreaterEqual(bbox[0], 0)
                        self.assertLessEqual(bbox[2], img.width)

        # session 모드는 weekly 값과 무관하게 동일한 이미지를 그려야 한다.
        s1 = tray.render_pill(42, 5, "auto", "gemini", "session")
        s2 = tray.render_pill(42, 99, "auto", "gemini", "session")
        self.assertEqual(s1.tobytes(), s2.tobytes())

        # weekly 모드는 session 값과 무관하게 동일한 이미지를 그려야 한다.
        w1 = tray.render_pill(5, 17, "auto", "gemini", "weekly")
        w2 = tray.render_pill(100, 17, "auto", "gemini", "weekly")
        self.assertEqual(w1.tobytes(), w2.tobytes())

        # 잘못된 모드가 들어와도 깨지지 않고 both로 폴백해야 한다.
        fallback = tray.render_pill(42, 17, "auto", "gemini", "unexpected")
        expected = tray.render_pill(42, 17, "auto", "gemini", "both")
        self.assertEqual(fallback.tobytes(), expected.tobytes())


class SettingsWindowControllerTests(unittest.TestCase):
    def test_custom_popup_choice_preserved(self):
        choices = settings_window.build_popup_choices(config.CLAUDE_POLL_OPTIONS, 1200)
        self.assertIn((1200, "20분 (사용자 지정)"), choices)

    @unittest.skipUnless(sys.platform == "darwin", "macOS AppKit 전용 테스트")
    def test_appkit_controller_preserves_service_theme_and_applies_changes(self):
        import AppKit
        AppKit.NSApplication.sharedApplication()

        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            initial = config.normalize({
                "service": "gemini",
                "theme": "dark",
                "menubar_display": "weekly",
                "desktop_cache_check": 30,
                "gemini_poll_seconds": 600,
                "poll_seconds": 1200,
                "widget_x": 321,
            })
            cfg_file.write_text(json.dumps(initial), encoding="utf-8")

            saved_cb = MagicMock()
            with patch.object(config, "config_path", return_value=cfg_file), \
                 patch.object(launch_agent, "is_enabled", return_value=True), \
                 patch.object(launch_agent, "set_enabled") as set_autostart:
                ctrl = settings_window.SettingsController.alloc().init()
                self.assertIsNotNone(ctrl)
                ctrl._on_saved = saved_cb
                ctrl._populate_values(config.load(), launch_agent.is_enabled())

                # 초기 로드 검증 (weekly = index 2, 사용자 지정 1200초 유지)
                self.assertEqual(int(ctrl._display_seg.selectedSegment()), 2)
                self.assertIn("20분 (사용자 지정)", str(ctrl._claude_popup.titleOfSelectedItem()))

                # 기본값 복원 버튼은 저장 전까지 파일은 건드리지 않고 UI 값만 기본값으로 되돌린다.
                ctrl.onRestoreDefaults_(None)
                self.assertEqual(int(ctrl._display_seg.selectedSegment()), 0)
                self.assertEqual(config.load()["menubar_display"], "weekly")

                # session(index 1), Gemini 10분(index 2 = 600s), 자동 실행 켜기로 변경 후 저장
                ctrl._display_seg.setSelectedSegment_(1)
                ctrl._gemini_popup.selectItemAtIndex_(2)
                ctrl._autostart_switch.setState_(AppKit.NSControlStateValueOn)
                ctrl.onSave_(None)

                after = config.load()
                self.assertEqual(after["service"], "gemini")     # 모델 설정 보존!
                self.assertEqual(after["theme"], "dark")         # 테마 설정 보존!
                self.assertEqual(after["widget_x"], 321)         # 숨겨진 키 보존!
                self.assertEqual(after["menubar_display"], "session")
                self.assertEqual(after["desktop_cache_check"], 20)
                self.assertEqual(after["gemini_poll_seconds"], 600)
                self.assertEqual(after["poll_seconds"], 900)
                set_autostart.assert_called_once_with(True)
                saved_cb.assert_called_once()


if __name__ == "__main__":
    unittest.main()
