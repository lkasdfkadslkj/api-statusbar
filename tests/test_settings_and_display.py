import os
import tempfile
import tkinter as tk
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import fileio
import settings_window
import startup_win
import taskbar
import win_theme


class _FakeRegKey:
    def __init__(self, store: dict):
        self._store = store

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinReg:
    HKEY_CURRENT_USER = 1
    KEY_READ = 2
    KEY_SET_VALUE = 4
    REG_SZ = 1

    def __init__(self):
        self.values: dict[str, str] = {}

    def OpenKey(self, root, subkey, reserved=0, access=0):
        return _FakeRegKey(self.values)

    def CreateKeyEx(self, root, subkey, reserved=0, access=0):
        return _FakeRegKey(self.values)

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, rtype, value):
        self.values[name] = value

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


class ConfigAndSettingsTests(unittest.TestCase):
    def test_config_normalize_clamping_order_and_legacy_migration(self):
        # 레거시 단일 service + menubar_display 마이그레이션
        c1 = config.normalize({"service": "gemini", "menubar_display": "session", "custom_flag": 123})
        self.assertEqual(c1["services"], ["gemini"])
        self.assertEqual(c1["display_mode"], "session")
        self.assertEqual(c1["custom_flag"], 123)

        # services 고정 순서 정렬(claude -> gemini -> codex), 빈 목록 방지, 범위 클램핑
        c2 = config.normalize(
            {
                "service": "invalid",
                "services": ["codex", "unknown", "claude"],
                "bar_style": "bogus",
                "theme": "rainbow",
                "monitor": "third",
                "taskbar_x_offset": 99999,
                "taskbar_y_offset": -99999,
                "crit_pct": 10,
                "desktop_cache_check": 1,
                "gemini_poll_seconds": 10,
                "poll_seconds": 100,
            }
        )
        self.assertEqual(c2["services"], ["claude", "codex"])
        self.assertEqual(c2["service"], "claude")
        self.assertEqual(c2["bar_style"], "bar")
        self.assertEqual(c2["theme"], "auto")
        self.assertEqual(c2["monitor"], "all")
        self.assertEqual(c2["taskbar_x_offset"], 4000)
        self.assertEqual(c2["taskbar_y_offset"], -4000)
        self.assertEqual(c2["crit_pct"], 50)
        self.assertEqual(c2["desktop_cache_check"], 5)
        self.assertEqual(c2["gemini_poll_seconds"], 60)
        self.assertEqual(c2["poll_seconds"], 600)

        # 빈 services 목록은 대표 서비스 1개로 폴백
        c3 = config.normalize({"service": "codex", "services": []})
        self.assertEqual(c3["services"], ["codex"])

    def test_startup_win_registry_mock_and_command_resolution(self):
        fake = _FakeWinReg()
        with patch.object(startup_win, "winreg", fake):
            self.assertFalse(startup_win.is_enabled())
            startup_win.set_enabled(True)
            self.assertTrue(startup_win.is_enabled())
            self.assertIn("taskbar.py", fake.values[startup_win.VALUE_NAME])

            startup_win.set_enabled(False)
            self.assertFalse(startup_win.is_enabled())
            # 이미 삭제된 상태에서 다시 해제해도 예외 없음
            startup_win.set_enabled(False)

        # PyInstaller frozen 실행 파일 경로 판별
        with patch.object(startup_win.sys, "frozen", True, create=True), \
             patch.object(startup_win.sys, "executable", "/opt/LLMUsage.exe"):
            self.assertEqual(
                startup_win.resolve_command(),
                f'"{os.path.abspath("/opt/LLMUsage.exe")}"',
            )

    def test_settings_custom_interval_preservation_and_apply_gui_changes(self):
        choices = settings_window.build_popup_choices(config.CACHE_CHECK_OPTIONS, 45)
        vals = [v for v, _ in choices]
        self.assertIn(45, vals)
        self.assertEqual(vals, sorted(vals))
        custom_label = dict(choices)[45]
        self.assertIn("사용자 지정", custom_label)

        base = config.normalize(
            {
                "service": "gemini",
                "services": ["gemini", "codex"],
                "theme": "light",
                "extra_user_key": "keep-me",
            }
        )
        updated = settings_window.apply_gui_changes(
            base,
            display_mode="weekly",
            bar_style="compact",
            monitor="primary",
            taskbar_x_offset=-12,
            taskbar_y_offset=4,
            crit_pct=90,
            desktop_cache_check=45,
            gemini_poll_seconds=180,
            poll_seconds=1200,
        )
        self.assertEqual(updated["services"], ["gemini", "codex"])
        self.assertEqual(updated["theme"], "light")
        self.assertEqual(updated["extra_user_key"], "keep-me")
        self.assertEqual(updated["display_mode"], "weekly")
        self.assertEqual(updated["bar_style"], "compact")
        self.assertEqual(updated["monitor"], "primary")
        self.assertEqual(updated["taskbar_x_offset"], -12)
        self.assertEqual(updated["crit_pct"], 90)
        self.assertEqual(updated["desktop_cache_check"], 45)

    def test_multi_select_minimum_one_and_double_click_behavior(self):
        stored = dict(config.DEFAULTS, service="claude", services=["claude"])
        ctrl = taskbar.UsageController()

        def fake_save(c):
            stored.clear()
            stored.update(config.normalize(c))

        with patch.object(config, "load", side_effect=lambda: dict(stored)), \
             patch.object(config, "save", side_effect=fake_save), \
             patch.object(ctrl, "prime_service_cache"), \
             patch.object(ctrl, "refresh_services"), \
             patch.object(ctrl, "refresh_async") as mock_refresh_async, \
             patch.object(taskbar.threading, "Thread", return_value=types.SimpleNamespace(start=lambda: None)):
            # 1개 남았을 때는 해제 불가
            self.assertEqual(ctrl.set_service_enabled("claude", False), ["claude"])
            # 단일 선택 더블클릭 → claude -> gemini 순환
            ctrl.on_double_click()
            self.assertEqual(stored["services"], ["gemini"])
            mock_refresh_async.assert_not_called()

            # 복수 선택(gemini + codex) → 더블클릭 시 순환 대신 즉시 새로고침
            self.assertEqual(ctrl.set_service_enabled("codex", True), ["gemini", "codex"])
            ctrl.on_double_click()
            self.assertEqual(stored["services"], ["gemini", "codex"])
            mock_refresh_async.assert_called_once_with(force=True)

    def test_dark_theme_combobox_readonly_colors_mapped(self):
        # P1-6 회귀: clam 테마 readonly 콤보박스 배경/글자색 매핑 검증
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError:
            self.skipTest("Tk 디스플레이 없음")
        try:
            pal = win_theme.PALETTES["dark"]
            style = settings_window._configure_combobox_style(root, pal)
            bg = style.lookup("Settings.TCombobox", "fieldbackground", ["readonly"])
            fg = style.lookup("Settings.TCombobox", "foreground", ["readonly"])
            self.assertEqual(bg, pal["ui_input_bg"])
            self.assertEqual(fg, pal["ui_fg"])
        finally:
            root.destroy()

    def test_config_reads_utf8_bom_and_keeps_last_good_on_corruption(self):
        # P2-7 회귀: UTF-8 BOM 허용 및 일시 손상 시 마지막 정상 설정 유지
        fileio._json_cache.clear()
        config._last_good_cfg = None
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            with patch.object(config, "config_path", return_value=p):
                p.write_bytes(b'\xef\xbb\xbf{"service":"gemini","services":["gemini","codex"],"bar_style":"compact"}')
                loaded = config.load()
                self.assertEqual(loaded["services"], ["gemini", "codex"])
                self.assertEqual(loaded["bar_style"], "compact")

                # 파일이 일시적으로 깨져도 마지막 정상 설정을 유지
                fileio._json_cache.clear()
                p.write_text("{corrupt json", encoding="utf-8")
                fallback = config.load()
                self.assertEqual(fallback["services"], ["gemini", "codex"])
                self.assertEqual(fallback["bar_style"], "compact")


if __name__ == "__main__":
    unittest.main()
