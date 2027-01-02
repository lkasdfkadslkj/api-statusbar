import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import codex_api
import config
import gemini_api
import models
import taskbar
import usage_api


class CodexParsingAndBackoffTests(unittest.TestCase):
    def setUp(self):
        codex_api._last_status = None
        codex_api._next_fetch = 0.0
        codex_api._backoff = 30.0

    def test_bucket_mapping_300m_and_10080m_only(self):
        payload = {
            "rateLimitsByLimitId": {
                "other": {"limitId": "other", "primary": {"windowDurationMins": 300, "usedPercent": 99}},
                "codex": {
                    "limitId": "codex",
                    "planType": "plus",
                    "primary": {"windowDurationMins": 10080, "usedPercent": 41.4, "resetsAt": 1800500000},
                    "secondary": {"windowDurationMins": 300, "usedPercent": 17.6, "resetsAt": 1800010000},
                },
            }
        }
        s = codex_api.parse_usage(payload)
        self.assertIsInstance(s, codex_api.Status)
        self.assertEqual(s.SERVICE, "codex")
        self.assertEqual(s.session.percent, 18)
        self.assertEqual(s.weekly.percent, 41)
        self.assertEqual(s.plan, "plus")

    def test_ignores_unknown_window_durations_and_rejects_bad_percent(self):
        payload = {
            "rateLimits": {
                "limitId": "codex",
                "primary": {"windowDurationMins": 60, "usedPercent": 88},
                "secondary": {"windowDurationMins": 1440, "usedPercent": 55},
            }
        }
        s = codex_api.parse_usage(payload)
        self.assertIsNone(s.session.percent)
        self.assertIsNone(s.weekly.percent)

        with self.assertRaises(codex_api.CodexError):
            codex_api.parse_usage(
                {"rateLimits": {"primary": {"windowDurationMins": 300, "usedPercent": True}}}
            )
        with self.assertRaises(codex_api.CodexError):
            codex_api.parse_usage(
                {"rateLimits": {"primary": {"windowDurationMins": 300, "usedPercent": math.nan}}}
            )

    def test_exponential_backoff_30_to_300_and_cache_roundtrip(self):
        now = 1000.0
        with tempfile.TemporaryDirectory() as td:
            cpath = Path(td) / "last_codex_usage.json"
            with patch.object(codex_api, "cache_path", return_value=cpath), \
                 patch.object(codex_api.time, "monotonic", side_effect=lambda: now), \
                 patch.object(codex_api, "fetch_usage", side_effect=codex_api.CodexError("실패")) as mock_fetch:
                s1 = codex_api.get_status()
                self.assertFalse(s1.ok)
                self.assertEqual(codex_api._backoff, 60.0)

                # 백오프(30초) 동안 force=True여도 오류 백오프 준수
                now += 10
                s2 = codex_api.get_status(force=True)
                self.assertFalse(s2.ok)
                self.assertEqual(mock_fetch.call_count, 1)

                # 30초 경과 후 재실패 → 백오프 60→120→240→300 상한
                for step in (31, 61, 121, 241):
                    now += step
                    codex_api.get_status()
                self.assertEqual(codex_api._backoff, 300.0)

            # 성공 및 디스크 캐시 저장/복원
            ok_payload = {
                "rateLimits": {
                    "limitId": "codex",
                    "planType": "pro",
                    "primary": {"windowDurationMins": 300, "usedPercent": 24, "resetsAt": 1800010000},
                    "secondary": {"windowDurationMins": 10080, "usedPercent": 52, "resetsAt": 1800500000},
                }
            }
            now += 301
            with patch.object(codex_api, "cache_path", return_value=cpath), \
                 patch.object(codex_api.time, "monotonic", side_effect=lambda: now), \
                 patch.object(codex_api, "fetch_usage", return_value=ok_payload):
                s_ok = codex_api.get_status()
                self.assertTrue(s_ok.ok)
                self.assertEqual(codex_api._backoff, 30.0)
                loaded, _ = codex_api.load_cache()
                self.assertEqual(loaded.session.percent, 24)
                self.assertEqual(loaded.weekly.percent, 52)
                self.assertEqual(loaded.plan, "pro")

    def test_late_cross_service_response_is_discarded(self):
        ctrl = taskbar.UsageController()
        cfg = dict(config.DEFAULTS, service="codex", services=["codex"])
        wrong_claude = usage_api.Status(models.Limit(88), models.Limit(77), ok=True)
        wrong_gemini = gemini_api.Status(models.Limit(66), models.Limit(55), ok=True)
        right_codex = codex_api.Status(models.Limit(12), models.Limit(34), ok=True, plan="plus")

        with patch.object(config, "load", return_value=cfg):
            # 잘못된 서비스 타입은 codex 슬롯에 들어갈 수 없다
            self.assertIsNone(ctrl.accept(wrong_claude, 1000.0, "codex"))
            ctrl.apply_status(wrong_claude, "codex")
            # 비활성화된 서비스(gemini)의 늦은 응답도 무시된다
            ctrl.apply_status(wrong_gemini, "gemini")
            self.assertIsNone(ctrl.get_icon_status("codex"))

            # 정상 codex 응답만 수락
            self.assertIsNotNone(ctrl.accept(right_codex, 1001.0, "codex"))
            ctrl.apply_status(right_codex, "codex")
            self.assertEqual(ctrl.get_icon_status("codex").session.percent, 12)
            self.assertEqual(ctrl.plan_text("codex"), "ChatGPT 플랜: Plus")

    def test_codex_failure_dims_tile_and_preserves_sample_timestamp(self):
        # P1-5 회귀: Codex 조회 실패 시 흐림(dim=True) 유지 및 샘플 시각 미갱신
        ctrl = taskbar.UsageController()
        cfg = dict(config.DEFAULTS, service="codex", services=["codex"])
        old_ts = 100000.0
        old = codex_api.Status(models.Limit(40), models.Limit(50), ok=True, plan="plus")
        failed = codex_api.Status(models.none_limit(), models.none_limit(), ok=False, error="조회 실패")

        with patch.object(config, "load", return_value=cfg), \
             patch.object(taskbar.time, "time", return_value=old_ts + 5 * 86400), \
             patch.object(codex_api, "get_status", return_value=failed):
            ctrl.accept(old, old_ts, "codex")
            ctrl.apply_status(old, "codex")
            self.assertTrue(ctrl.render_items()[0].dim)

            ctrl.refresh_services(["codex"], force=False)
            item = ctrl.render_items()[0]
            self.assertTrue(item.dim)
            self.assertEqual(item.session_pct, 40)
            self.assertEqual(ctrl._service_sample_ts["codex"], old_ts)

        # 신선한 상태였더라도 조회 실패 직후에는 dim=True로 전환되어야 함
        ctrl2 = taskbar.UsageController()
        with patch.object(config, "load", return_value=cfg), \
             patch.object(taskbar.time, "time", return_value=old_ts + 10), \
             patch.object(codex_api, "get_status", return_value=failed):
            ctrl2.accept(old, old_ts, "codex")
            ctrl2.apply_status(old, "codex")
            self.assertFalse(ctrl2.render_items()[0].dim)
            ctrl2.refresh_services(["codex"], force=False)
            self.assertTrue(ctrl2.render_items()[0].dim)
            self.assertEqual(ctrl2._service_sample_ts["codex"], old_ts)

    def test_find_codex_discovers_windows_store_msix_via_registry(self):
        # Windows Store(MSIX) OpenAI.Codex_* 패키지를 HKCU 레지스트리에서 탐색하고 최신 mtime 선택
        with tempfile.TemporaryDirectory() as td:
            pkg_old = Path(td) / "OpenAI.Codex_1.0.0_x64__abc"
            pkg_new = Path(td) / "OpenAI.Codex_1.1.0_x64__abc"
            exe_old = pkg_old / "app" / "resources" / "codex.exe"
            exe_new = pkg_new / "app" / "resources" / "codex.exe"
            exe_old.parent.mkdir(parents=True)
            exe_new.parent.mkdir(parents=True)
            exe_old.write_bytes(b"MZ")
            exe_new.write_bytes(b"MZ")
            os.utime(exe_old, (1000, 1000))
            os.utime(exe_new, (2000, 2000))

            packages = {
                "Other.App_1.0_x64__zzz": str(Path(td) / "other"),
                "OpenAI.Codex_1.0.0_x64__abc": str(pkg_old),
                "OpenAI.Codex_1.1.0_x64__abc": str(pkg_new),
            }
            keys = list(packages.keys())

            class FakeKey:
                def __init__(self, name):
                    self.name = name

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class FakeWinReg:
                HKEY_CURRENT_USER = 1

                def OpenKey(self, root, subkey):
                    return FakeKey(subkey)

                def EnumKey(self, key, idx):
                    if idx >= len(keys):
                        raise OSError("no more items")
                    return keys[idx]

                def QueryValueEx(self, key, name):
                    if name == "PackageRootFolder" and key.name in packages:
                        return packages[key.name], 1
                    raise FileNotFoundError(name)

            with patch.object(codex_api, "winreg", FakeWinReg()), \
                 patch.object(codex_api.shutil, "which", return_value=None), \
                 patch.dict(os.environ, {"CODEX_BINARY": "", "LOCALAPPDATA": td}, clear=False):
                self.assertEqual(codex_api.find_codex(), str(exe_new))

    def test_find_codex_windows_skips_npm_cmd_in_favor_of_native_exe(self):
        # R-2 회귀: Windows에서 shutil.which("codex")가 npm의 codex.cmd를 잡아버리지 않고
        # 네이티브 codex.exe 번들을 찾는지 검증
        with tempfile.TemporaryDirectory() as td:
            npm_dir = Path(td) / "npm"
            shim = npm_dir / "codex.cmd"
            native = npm_dir / "node_modules" / "@openai" / "codex-win32-x64" / "bin" / "codex.exe"
            native.parent.mkdir(parents=True)
            shim.write_text("@echo off\n", encoding="utf-8")
            native.write_bytes(b"MZ")

            def fake_which(name):
                if name in ("codex", "codex.cmd"):
                    return str(shim)
                return None

            with patch.object(codex_api.sys, "platform", "win32"), \
                 patch.object(codex_api, "winreg", None), \
                 patch.object(codex_api.shutil, "which", side_effect=fake_which), \
                 patch.dict(os.environ, {"CODEX_BINARY": "", "LOCALAPPDATA": td}, clear=False):
                self.assertEqual(codex_api.find_codex(), str(native))


if __name__ == "__main__":
    unittest.main()
