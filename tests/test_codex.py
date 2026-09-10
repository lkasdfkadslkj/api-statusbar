import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import codex_api
import taskbar


def payload(primary=23, weekly=61):
    return {"rateLimits": {"limitId": "codex", "primary": {
        "usedPercent": primary, "windowDurationMins": 300, "resetsAt": 1900000000},
        "secondary": {"usedPercent": weekly, "windowDurationMins": 10080,
                      "resetsAt": 1900600000}}}


class ParsingTests(unittest.TestCase):
    def test_used_percent_and_utc_reset(self):
        s = codex_api.parse_usage(payload())
        self.assertEqual((s.session.percent, s.weekly.percent), (23, 61))
        self.assertEqual(s.session.resets_at.timestamp(), 1900000000)
        self.assertIsNotNone(s.session.resets_at.tzinfo)

    def test_named_codex_bucket_takes_precedence(self):
        data = payload(99, 99)
        data["rateLimitsByLimitId"] = {"codex": payload(10, 20)["rateLimits"]}
        self.assertEqual(codex_api.parse_usage(data).session.percent, 10)

    def test_windows_are_identified_by_duration(self):
        data = payload()
        snapshot = data["rateLimits"]
        snapshot["primary"], snapshot["secondary"] = snapshot["secondary"], None
        s = codex_api.parse_usage(data)
        self.assertIsNone(s.session.percent)
        self.assertEqual(s.weekly.percent, 61)
        snapshot["primary"]["windowDurationMins"] = 60
        self.assertIsNone(codex_api.parse_usage(data).weekly.percent)

    def test_invalid_percent_is_not_zero(self):
        for value in (None, "20", True, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertIsNone(codex_api.parse_usage(payload(value)).session.percent)
        self.assertEqual(codex_api.parse_usage(payload(0)).session.percent, 0)

    def test_wrong_bucket_not_shown_as_codex(self):
        data = payload()
        data["rateLimits"]["limitId"] = "codex_other"
        with self.assertRaises(codex_api.CodexError):
            codex_api.parse_usage(data)

    def test_cache_roundtrip_and_corruption(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / "cache.json"
            with patch.object(codex_api, "cache_path", return_value=path):
                self.assertIsNone(codex_api.load_cache())
                codex_api.save_cache(codex_api.parse_usage(payload()))
                s, age = codex_api.load_cache()
                self.assertEqual(s.weekly.percent, 61)
                self.assertLess(age, 5)
                self.assertEqual(s.session.resets_at.timestamp(), 1900000000)
                path.write_text('{"ts": 0, "data": null}')
                self.assertIsNone(codex_api.load_cache())
                path.write_text('invalid')
                self.assertIsNone(codex_api.load_cache())


class ProtocolTests(unittest.TestCase):
    def process(self, messages):
        proc = Mock()
        proc.stdout = io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n")
        proc.stdin = Mock()
        proc.poll.return_value = None
        return proc

    def test_handshake_notifications_and_cleanup(self):
        proc = self.process([{"id": 1, "result": {}},
                             {"method": "account/updated", "params": {}},
                             {"id": 2, "result": payload()}])
        with patch.object(codex_api, "_command", return_value=["codex.exe", "app-server"]), \
             patch.object(codex_api.subprocess, "Popen", return_value=proc):
            result = codex_api.fetch_usage()
        self.assertEqual(result, payload())
        requests = [json.loads(c.args[0]) for c in proc.stdin.write.call_args_list]
        self.assertEqual([m["method"] for m in requests],
                         ["initialize", "initialized", "account/rateLimits/read"])
        proc.terminate.assert_called_once()
        proc.wait.assert_called()
        proc.stdin.close.assert_called_once()

    def test_rpc_error_redacted_and_process_closed(self):
        proc = self.process([{"id": 1, "error": {"message": "secret account data"}}])
        with patch.object(codex_api, "_command", return_value=["codex.exe"]), \
             patch.object(codex_api.subprocess, "Popen", return_value=proc):
            s = codex_api.get_status()
        self.assertFalse(s.ok)
        self.assertNotIn("secret", s.error)
        proc.terminate.assert_called_once()

    def test_timeout_cleans_up(self):
        proc = self.process([])
        with patch.object(codex_api, "_command", return_value=["codex.exe"]), \
             patch.object(codex_api.subprocess, "Popen", return_value=proc), \
             patch.object(codex_api, "TIMEOUT", 0):
            s = codex_api.get_status()
        self.assertFalse(s.ok)
        self.assertIn("시간 초과", s.error)
        proc.terminate.assert_called_once()


class WidgetTests(unittest.TestCase):
    def setUp(self):
        self.bar = taskbar.TaskbarBar.__new__(taskbar.TaskbarBar)
        b = self.bar
        b._service = "codex"
        b.cfg = {"poll_seconds": 900}
        b._lock = threading.Lock()
        b._codex_fetch_lock = threading.Lock()
        b._codex_next_fetch = 0
        b._service_status = dict.fromkeys(taskbar.SERVICES)
        b._service_sample_ts = dict.fromkeys(taskbar.SERVICES, 0.0)
        b._good = None
        b._stale = False
        b._err = None
        b.root = Mock()
        b.model_menu = Mock()
        b.model_var = Mock()
        b._redraw = Mock()

    def test_cache_and_poll_throttle(self):
        s = codex_api.parse_usage(payload())
        with patch.object(codex_api, "get_status", return_value=s) as fetch, \
             patch.object(codex_api, "save_cache") as save, \
             patch.object(taskbar.config, "save_cache") as claude_cache:
            self.bar._fetch_codex()
            self.bar._fetch_codex()
        fetch.assert_called_once()
        save.assert_called_once_with(s)
        claude_cache.assert_not_called()
        self.assertIs(self.bar._good, s)

    def test_failed_refresh_retains_last_good(self):
        old = codex_api.parse_usage(payload())
        self.bar._good = old
        failure = codex_api.Status(codex_api._limit(None), codex_api._limit(None),
                                   0, 0, ok=False, error="offline")
        with patch.object(codex_api, "get_status", return_value=failure), \
             patch.object(codex_api, "save_cache") as save:
            self.bar._fetch_codex()
        self.assertIs(self.bar._good, old)
        self.assertTrue(self.bar._stale)
        self.assertEqual(self.bar._err, "offline")
        save.assert_not_called()

    def test_switch_during_request_does_not_overwrite_other_service(self):
        old = codex_api.parse_usage(payload(1, 2))
        self.bar._good = old
        def fetch():
            self.bar._service = "claude"
            return codex_api.parse_usage(payload())
        with patch.object(codex_api, "get_status", side_effect=fetch), \
             patch.object(codex_api, "save_cache"):
            self.bar._fetch_codex()
        self.assertIs(self.bar._good, old)
        self.assertEqual(self.bar._service_status["codex"].session.percent, 23)

    def test_direct_selection_and_old_cache_is_dimmed(self):
        b = self.bar
        b._service = "claude"
        for svc in taskbar.SERVICES:
            b._service_status[svc] = codex_api.parse_usage(payload())
            b._service_sample_ts[svc] = time.time() - 90000
        with patch.object(taskbar.threading, "Thread"):
            for expected in ("codex", "gemini", "claude"):
                b._select_model(expected)
                self.assertEqual(b._service, expected)
                self.assertEqual(b.cfg["service"], expected)
                self.assertTrue(b._stale)

    def test_current_or_unknown_selection_does_not_refetch(self):
        with patch.object(taskbar.threading, "Thread") as thread:
            self.bar._select_model("codex")
            self.bar._select_model("unknown")
        thread.assert_not_called()
        self.assertEqual(self.bar._service, "codex")

    def test_render_and_reset_menu_use_codex_labels(self):
        b = self.bar
        b._good = codex_api.parse_usage(payload())
        b.menu = Mock()
        b._update_menu()
        b.menu.add_cascade.assert_called_once_with(label="모델 전환하기", menu=b.model_menu)
        b.model_var.set.assert_called_once_with("codex")
        labels = [c.kwargs.get("label", "") for c in b.menu.add_command.call_args_list]
        self.assertTrue(labels[0].startswith("Codex 5시간: 23%"))
        self.assertTrue(labels[1].startswith("Codex 7일: 61%"))
        b._row = Mock()
        b._render(Mock(), b._good, False, None, None)
        self.assertEqual([c.args[2] for c in b._row.call_args_list], ["Codex 5h", "Codex 7d"])


if __name__ == "__main__":
    unittest.main()
