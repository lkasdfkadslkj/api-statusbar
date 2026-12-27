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
                self.assertEqual(after["services"], ["gemini"])  # 복수 모델 목록 보존!
                self.assertEqual(after["theme"], "dark")         # 테마 설정 보존!
                self.assertEqual(after["widget_x"], 321)         # 숨겨진 키 보존!
                self.assertEqual(after["menubar_display"], "session")
                self.assertEqual(after["desktop_cache_check"], 20)
                self.assertEqual(after["gemini_poll_seconds"], 600)
                self.assertEqual(after["poll_seconds"], 900)
                set_autostart.assert_called_once_with(True)
                saved_cb.assert_called_once()


class MultiSelectTests(unittest.TestCase):
    def test_config_normalize_services_order_dedup_and_fallback(self):
        # 레거시 설정(services 없음)은 기존 service 단일 선택으로 마이그레이션
        legacy = config.normalize({"service": "codex"})
        self.assertEqual(legacy["service"], "codex")
        self.assertEqual(legacy["services"], ["codex"])

        # 임의 순서·중복·잘못된 값은 고정 순서(claude -> gemini -> codex)로 정규화
        multi = config.normalize({
            "service": "gemini",
            "services": ["codex", "invalid", "claude", "codex"],
        })
        self.assertEqual(multi["services"], ["claude", "codex"])
        self.assertEqual(multi["service"], "claude")

        # 빈 목록이나 잘못된 값만 있으면 fallback service 1개 유지
        empty = config.normalize({"service": "gemini", "services": []})
        self.assertEqual(empty["services"], ["gemini"])
        self.assertEqual(empty["service"], "gemini")

        # 설정 창 저장 시 복수 선택 services 보존
        merged = settings_window.apply_gui_changes(
            multi,
            menubar_display="session",
            desktop_cache_check=30,
            gemini_poll_seconds=600,
            poll_seconds=1200,
        )
        self.assertEqual(merged["services"], ["claude", "codex"])
        self.assertEqual(merged["menubar_display"], "session")

    def test_render_pills_inline_layout_and_single_parity(self):
        single = pill.render_pills([("codex", 12, 34)], "auto", "both")
        direct = pill.render_pill(12, 34, "auto", "codex", "both")
        self.assertEqual(single.size, direct.size)
        self.assertEqual(single.tobytes(), direct.tobytes())
        self.assertTrue(single.info["is_template"])

        two = pill.render_pills([("claude", 12, 34), ("codex", 0, 0)], "dark", "both")
        three = pill.render_pills(
            [("claude", 12, 34), ("gemini", 5, 83), ("codex", 0, 0)], "dark", "both"
        )
        three_sess = pill.render_pills(
            [("claude", 12, 34), ("gemini", 5, 83), ("codex", 0, 0)], "dark", "session"
        )
        self.assertEqual(two.height, pill.PILL_H)
        self.assertEqual(three.height, pill.PILL_H)
        self.assertEqual(three_sess.height, pill.PILL_H)
        self.assertFalse(three.info["is_template"])
        self.assertGreater(two.width, single.width)
        self.assertGreater(three.width, two.width)
        self.assertLess(three_sess.width, three.width)
        for im in (two, three, three_sess):
            bbox = im.getchannel("A").getbbox()
            self.assertIsNotNone(bbox)
            self.assertGreaterEqual(bbox[0], 0)
            self.assertLessEqual(bbox[2], im.width)

    def test_toggle_selection_keeps_at_least_one_and_builds_multi_menu(self):
        import codex_api
        import gemini_api
        import pystray
        import usage_api

        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            cfg_file.write_text(json.dumps({"service": "codex"}), encoding="utf-8")

            c_st = usage_api.Status(
                usage_api.Limit(12, "normal", None, True),
                usage_api.Limit(34, "normal", None, True),
                plan="Max",
            )
            g_st = gemini_api.Status(
                gemini_api.Limit(5, "normal", None, True),
                gemini_api.Limit(83, "warning", None, True),
                plan="Google AI Pro",
            )
            x_st = codex_api.Status(
                codex_api.Limit(0, "normal", None, True),
                codex_api.Limit(0, "normal", None, True),
                plan="team",
            )

            with patch.object(config, "config_path", return_value=cfg_file), \
                 patch.object(tray, "_service_status", {"claude": c_st, "gemini": g_st, "codex": x_st}), \
                 patch.object(tray, "_service_display_status", {"claude": c_st, "gemini": g_st, "codex": x_st}), \
                 patch.object(tray, "_state", {"status": x_st}):
                # 마지막 1개(codex) 해제는 무시되어야 함
                res = tray._set_service_enabled("codex", False, None)
                self.assertEqual(res, ["codex"])
                self.assertEqual(config.load()["services"], ["codex"])

                # claude 추가 -> 고정 순서 ["claude", "codex"]
                res = tray._set_service_enabled("claude", True, None)
                self.assertEqual(res, ["claude", "codex"])
                self.assertEqual(config.load()["services"], ["claude", "codex"])
                self.assertEqual(config.load()["service"], "claude")

                # 툴팁과 메뉴에 두 모델이 모두 포함됨
                tip = tray._tooltip()
                self.assertIn("Claude 사용량", tip)
                self.assertIn("Codex 사용량", tip)

                dummy = pystray.Menu()
                items = tray._build_menu_items(dummy, dummy)
                texts = [it.text for it in items if it is not pystray.Menu.SEPARATOR]
                self.assertIn("Claude · Max", texts)
                self.assertIn("Codex · Team", texts)

                # 복수 선택 상태에서는 더블클릭이 선택 구성을 유지하고 새로고침만 호출
                with patch.object(tray, "_do_refresh") as refresh_mock:
                    tray._toggle_service(None)
                    refresh_mock.assert_called_once()
                    self.assertEqual(config.load()["services"], ["claude", "codex"])

                # 선택 해제된 gemini 의 응답은 _apply_status 에서 무시되어야 함
                tray._apply_status(None, g_st, "gemini")
                self.assertEqual(config.load()["services"], ["claude", "codex"])

                # codex 해제 -> claude 단일 선택 복귀
                res = tray._set_service_enabled("codex", False, None)
                self.assertEqual(res, ["claude"])
                self.assertEqual(config.load()["services"], ["claude"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS AppKit 전용 테스트")
    def test_checkbox_submenu_stays_in_sync_and_locks_last_item(self):
        import AppKit
        import statusitem

        AppKit.NSApplication.sharedApplication()
        selected = ["codex"]

        def on_toggle(key, checked):
            if checked and key not in selected:
                selected.append(key)
            elif not checked and key in selected and len(selected) > 1:
                selected.remove(key)
            return [s for s in config.SERVICES if s in selected]

        submenu, ctrl = statusitem.build_checkbox_submenu(
            [("claude", "Claude"), ("gemini", "Gemini"), ("codex", "Codex")],
            selected,
            on_toggle,
        )
        self.assertEqual(submenu.numberOfItems(), 3)
        # 초기: codex 만 체크 + 마지막 1개이므로 비활성
        self.assertEqual(ctrl._buttons["codex"].state(), AppKit.NSControlStateValueOn)
        self.assertFalse(ctrl._buttons["codex"].isEnabled())
        self.assertTrue(ctrl._buttons["claude"].isEnabled())
        self.assertTrue(ctrl._buttons["gemini"].isEnabled())

        # Claude 체크 -> 2개 선택, 모든 체크박스 활성
        ctrl._buttons["claude"].performClick_(None)
        self.assertEqual(selected, ["codex", "claude"])
        self.assertTrue(ctrl._buttons["codex"].isEnabled())
        self.assertTrue(ctrl._buttons["claude"].isEnabled())

        # Codex 해제 -> Claude 만 남아 Claude 비활성
        ctrl._buttons["codex"].performClick_(None)
        self.assertEqual(selected, ["claude"])
        self.assertFalse(ctrl._buttons["claude"].isEnabled())
        self.assertTrue(ctrl._buttons["codex"].isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "macOS AppKit 전용 테스트")
    def test_wide_icon_custom_submenu_keeps_menu_callback_tags_aligned(self):
        import AppKit
        import pystray
        import statusitem

        AppKit.NSApplication.sharedApplication()
        called = []

        theme_menu = pystray.Menu(
            pystray.MenuItem("자동", lambda icon, item: called.append("auto")),
            pystray.MenuItem("다크", lambda icon, item: called.append("dark")),
        )
        fallback_model_menu = pystray.Menu(
            *(
                pystray.MenuItem(
                    tray.SERVICE_NAMES[svc],
                    tray._toggle_service_handler(svc),
                    checked=tray._service_checked(svc),
                )
                for svc in tray.SERVICES
            )
        )
        menu = pystray.Menu(
            pystray.MenuItem("정보", None, enabled=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("모델 선택", fallback_model_menu),
            pystray.MenuItem("테마", theme_menu),
            pystray.MenuItem("지금 새로고침", lambda icon, item: called.append("refresh")),
            pystray.MenuItem("종료", lambda icon, item: called.append("quit")),
        )

        icon = statusitem.WideIcon(
            "test_wide_icon",
            icon=pill.render_pill(0, 0, "auto", "claude"),
            menu=menu,
            custom_submenus={
                "모델 선택": lambda: statusitem.build_checkbox_submenu(
                    [("claude", "Claude"), ("gemini", "Gemini"), ("codex", "Codex")],
                    ["claude"],
                    lambda k, c: ["claude"],
                )
            },
        )
        try:
            icon._build_menu()
            nsmenu, callbacks, retainers = icon._menu_handle
            self.assertEqual(len(retainers), 1)
            # "모델 선택" 의 서브메뉴가 커스텀 NSView 체크박스 3개로 교체되었는지 확인
            model_item = nsmenu.itemWithTitle_("모델 선택")
            self.assertIsNotNone(model_item)
            self.assertEqual(model_item.submenu().numberOfItems(), 3)
            self.assertIsNotNone(model_item.submenu().itemAtIndex_(0).view())

            # 그 뒤에 오는 "지금 새로고침", "종료", "테마 > 다크" 의 tag -> callback 매핑이 정확한지 확인
            refresh_item = nsmenu.itemWithTitle_("지금 새로고침")
            quit_item = nsmenu.itemWithTitle_("종료")
            dark_item = nsmenu.itemWithTitle_("테마").submenu().itemWithTitle_("다크")

            icon._custom_delegate.activateMenuItem_(refresh_item)
            icon._custom_delegate.activateMenuItem_(dark_item)
            icon._custom_delegate.activateMenuItem_(quit_item)
            self.assertEqual(called, ["refresh", "dark", "quit"])
        finally:
            AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(icon._status_item)

    @unittest.skipUnless(sys.platform == "darwin", "macOS AppKit 전용 테스트")
    def test_wide_icon_dispatches_ui_updates_to_main_thread_from_worker(self):
        import threading
        import AppKit
        import statusitem

        AppKit.NSApplication.sharedApplication()
        icon = statusitem.WideIcon(
            "test_main_thread_dispatch",
            icon=pill.render_pill(0, 0, "auto", "claude"),
            title="initial",
        )
        try:
            dispatched = []
            errors = []

            def fake_add_block(block):
                dispatched.append(block)

            fake_queue = MagicMock()
            fake_queue.addOperationWithBlock_.side_effect = fake_add_block
            fake_ns_op_queue = MagicMock()
            fake_ns_op_queue.mainQueue.return_value = fake_queue

            with patch.object(
                statusitem.AppKit,
                "NSOperationQueue",
                fake_ns_op_queue,
            ):
                def worker():
                    try:
                        icon.title = "updated-from-worker"
                        icon.update_menu()
                        icon._show()
                        icon._hide()
                    except Exception as exc:
                        errors.append(exc)

                t = threading.Thread(target=worker)
                t.start()
                t.join(timeout=5)

            self.assertEqual(errors, [])
            # 워커 스레드에서는 setToolTip_ 이 직접 실행되지 않아 아직 반영 전이어야 함
            self.assertNotEqual(str(icon._status_item.button().toolTip() or ""), "updated-from-worker")
            self.assertGreaterEqual(len(dispatched), 4)

            # 워커가 큐잉한 블록 실행 전 메인 스레드에서 새 아이콘이 먼저 반영된 상황 시뮬레이션
            newer_img = pill.render_pills([("claude", 10, 20), ("codex", 30, 40)], "dark", "both")
            icon.icon = newer_img
            newer_nsimage = icon._icon_image

            # 뒤늦게 워커가 예약한 메인 큐 블록들이 실행되어도 최신 아이콘과 툴팁이 유지되어야 함
            for block in dispatched:
                self.assertIsNone(block())
            self.assertEqual(str(icon._status_item.button().toolTip()), "updated-from-worker")
            self.assertIs(icon._status_item.button().image(), newer_nsimage)
        finally:
            AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(icon._status_item)

    def test_refresh_skips_deselected_service_and_codex_error_visible_in_multi_menu(self):
        import codex_api
        import pystray
        import usage_api

        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            cfg_file.write_text(json.dumps({"service": "claude", "services": ["claude"]}), encoding="utf-8")

            with patch.object(config, "config_path", return_value=cfg_file), \
                 patch.object(tray.codex_api, "get_status") as codex_get:
                # 선택 해제된 codex 가 대상으로 넘어와도 즉시 스킵하고 프로세스를 띄우지 않아야 함
                tray._refresh_now_impl(None, ["codex"])
                codex_get.assert_not_called()

            # 복수 선택 시 codex 오류 상태가 드롭다운 메뉴에도 노출되는지 확인
            cfg_file.write_text(json.dumps({"service": "claude", "services": ["claude", "codex"]}), encoding="utf-8")
            c_st = usage_api.Status(usage_api.Limit(10, "normal", None, True), usage_api.Limit(20, "normal", None, True), plan="Max")
            x_err = codex_api.Status(codex_api.Limit(), codex_api.Limit(), ok=False, error="로그인 만료")
            with patch.object(config, "config_path", return_value=cfg_file), \
                 patch.object(tray, "_service_status", {"claude": c_st, "gemini": None, "codex": None}), \
                 patch.object(tray, "_service_display_status", {"claude": c_st, "gemini": None, "codex": x_err}), \
                 patch.object(tray, "_state", {"status": c_st}):
                dummy = pystray.Menu()
                items = tray._build_menu_items(dummy, dummy)
                texts = [it.text for it in items if it is not pystray.Menu.SEPARATOR]
                self.assertIn("오류: 로그인 만료", texts)


if __name__ == "__main__":
    unittest.main()
