import base64
import ctypes
import json
import os
import tempfile
import threading
import time
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

import gemini_api
import win_conpty


class GeminiPlanAndParsingTests(unittest.TestCase):
    def test_parse_statusline_quota_filters_third_party_and_1970_and_hashes_email(self):
        payload = {
            "email": "User@Example.COM ",
            "plan_tier": "Google AI Pro",
            "quota": {
                "claude_5h": {"remaining_fraction": 0.1, "reset_time": "2027-01-03T00:00:00Z"},
                "gemini_5h": {"remaining_fraction": 0.25, "reset_time": "2027-01-03T00:00:00Z"},
                "gemini_weekly": {"remaining_fraction": 1.0, "reset_time": "1970-01-01T00:00:00Z"},
            },
        }
        s = gemini_api.parse_statusline_quota(payload)
        self.assertTrue(s.ok)
        self.assertEqual(s.SERVICE, "gemini")
        self.assertEqual(s.session.percent, 75)
        self.assertIsNotNone(s.session.resets_at)
        self.assertEqual(s.weekly.percent, 0)
        # 1970-01-01 미사용 초기값은 리셋 시각에서 제외되어야 함
        self.assertIsNone(s.weekly.resets_at)
        self.assertEqual(s.plan, "Google AI Pro")
        self.assertEqual(s.account, gemini_api._hash_account("user@example.com"))
        self.assertEqual(len(s.account), 16)

    def test_parse_statusline_quota_rejects_non_gemini_only(self):
        s = gemini_api.parse_statusline_quota(
            {"quota": {"claude_5h": {"remaining_fraction": 0.5}}}
        )
        self.assertFalse(s.ok)
        self.assertIn("그룹 없음", s.error)

    def test_language_server_parse_plan_preference(self):
        self.assertEqual(
            gemini_api.parse_plan({"userStatus": {"userTier": {"name": "Google AI Ultra"}}}),
            "Google AI Ultra",
        )
        self.assertEqual(
            gemini_api.parse_plan(
                {"userStatus": {"planStatus": {"planInfo": {"planName": "Individual"}}}}
            ),
            "Individual",
        )
        self.assertIsNone(gemini_api.parse_plan({}))

    def test_discover_language_server_distinguishes_missing_csrf_token(self):
        # language_server 프로세스는 존재하지만 --csrf_token 인자가 없는 신버전 상황
        fake_ps = "12345::C:\\Antigravity\\language_server_windows_x64.exe --port 5000\n"
        with patch.object(gemini_api.subprocess, "check_output", return_value=fake_ps):
            csrf, port = gemini_api._discover_language_server()
            self.assertIsNone(csrf)
            self.assertIsNone(port)
            self.assertIn("--csrf_token 없음", gemini_api._last_discover_error)
            self.assertIn("agy CLI", gemini_api._last_discover_error)

    def test_discover_language_server_not_running(self):
        with patch.object(gemini_api.subprocess, "check_output", return_value=""):
            csrf, port = gemini_api._discover_language_server()
            self.assertIsNone(csrf)
            self.assertIsNone(port)
            self.assertNotIn("--csrf_token", gemini_api._last_discover_error)

    def test_win_conpty_wraps_cmd_and_leaves_exe_direct(self):
        cmd_line = win_conpty.build_command_line(
            [r"C:\Program Files\Antigravity\bin\agy.cmd", "--log-file", r"C:\tmp\a.log"]
        )
        self.assertTrue(cmd_line.startswith('cmd.exe /d /s /c "'))
        exe_line = win_conpty.build_command_line(
            [r"C:\Antigravity\agy.exe", "--log-file", r"C:\tmp\a.log"]
        )
        self.assertFalse(exe_line.startswith("cmd.exe"))

    def test_statusline_encoded_command_and_cmd_metachar_safety(self):
        # P0-2 회귀: -EncodedCommand Base64 UTF-16LE 왕복 검증 및 --settings 파일 경로 전달
        out_path = r"C:\Users\사용자\AppData\Local\Temp\agy&1^x\status.jsonl"
        with patch.object(gemini_api.sys, "platform", "win32"):
            cmd = gemini_api._statusline_command(out_path)
            expected_script = gemini_api._statusline_ps_script(out_path)
        self.assertIn("-EncodedCommand ", cmd)
        b64 = cmd.split("-EncodedCommand ", 1)[1].strip()
        decoded = base64.b64decode(b64).decode("utf-16-le")
        self.assertEqual(decoded, expected_script)
        self.assertTrue(decoded.startswith("$ProgressPreference='SilentlyContinue';"))
        self.assertIn("OpenStandardInput", decoded)

        # 경로에 & / ^가 있어도 cmd.exe 따옴표 밖에 메타문자가 노출되지 않아야 함
        settings_path = r"C:\Users\me\Temp\a&b^c\settings.json"
        cmd_line = win_conpty.build_command_line(
            [r"C:\x\agy.cmd", "--log-file", r"C:\Users\me\Temp\a&b^c\cli.log", "--settings", settings_path]
        )
        self.assertNotIn("statusLine", cmd_line)
        inner = cmd_line[len('cmd.exe /d /s /c "'):-1]
        in_quote = False
        unquoted = []
        for ch in inner:
            if ch == '"':
                in_quote = not in_quote
            elif not in_quote:
                unquoted.append(ch)
        self.assertEqual(set(unquoted) & set("&|<>^()%"), set())

    def test_fetch_agy_writes_settings_json_file_without_bom(self):
        # P0-2 회귀: --settings에 인라인 JSON 대신 UTF-8(BOM 없음) 파일 경로를 전달
        captured = {}

        def fake_posix(args, cwd, env, out_file, timeout):
            captured["args"] = list(args)
            idx = args.index("--settings") + 1
            settings_path = Path(args[idx])
            captured["exists"] = settings_path.is_file()
            captured["raw"] = settings_path.read_bytes()
            return {"quota": {"gemini_5h": {"remaining_fraction": 0.2}}, "plan_tier": "Pro"}

        with patch.object(gemini_api.sys, "platform", "darwin"), \
             patch.object(gemini_api, "find_agy", return_value="/usr/local/bin/agy"), \
             patch.object(gemini_api, "_fetch_agy_posix", side_effect=fake_posix):
            res = gemini_api.fetch_agy_statusline()
        self.assertEqual(res["plan_tier"], "Pro")
        self.assertTrue(captured["exists"])
        self.assertFalse(captured["raw"].startswith(b"\xef\xbb\xbf"))
        parsed = json.loads(captured["raw"].decode("utf-8"))
        self.assertIn("statusLine", parsed)
        # 명령줄 --settings 값에 JSON 문자열 자체가 아닌 파일 경로가 들어감
        settings_arg = captured["args"][captured["args"].index("--settings") + 1]
        self.assertTrue(settings_arg.endswith("settings.json"))

    def test_conpty_close_sends_ctrl_d_and_keeps_drain_alive_for_close_pseudo_console(self):
        # P0-3 회귀: Ctrl+D WriteFile 전송 + ClosePseudoConsole 시점 드레인 스레드 활성 확인
        proc = object.__new__(win_conpty.ConPtyProcess)

        class FakeK32:
            def __init__(self):
                self.log = []
                self.terminated = False
                self.conpty_closed = False

            def GetExitCodeProcess(self, h, ptr):
                ptr._obj.value = 1 if self.terminated else win_conpty.STILL_ACTIVE
                return 1

            def WriteFile(self, h, buf, length, written, ovl):
                self.log.append(("WriteFile", buf.value))
                return 1

            def WaitForSingleObject(self, h, ms):
                self.log.append(("Wait", ms))
                return win_conpty.WAIT_OBJECT_0 if self.terminated else 258

            def TerminateProcess(self, h, code):
                self.log.append(("Terminate", code))
                self.terminated = True
                return 1

            def ClosePseudoConsole(self, h):
                alive = proc._drain_thread is not None and proc._drain_thread.is_alive()
                self.log.append(("ClosePseudoConsole", alive))
                self.conpty_closed = True

            def CloseHandle(self, h):
                return 1

            def ReadFile(self, h, buf, n, rd, ovl):
                if self.conpty_closed:
                    rd._obj.value = 0
                    return 0
                time.sleep(0.02)
                rd._obj.value = 16
                return 1

        k32 = FakeK32()
        proc._k32 = k32
        proc._hpc = ctypes.c_void_p(5)
        proc._pty_in_write = wintypes.HANDLE(1)
        proc._pty_out_read = wintypes.HANDLE(2)
        proc._hprocess = wintypes.HANDLE(3)
        proc._hthread = wintypes.HANDLE(4)
        proc._closing = False
        proc._closed = False
        proc._drain_thread = threading.Thread(target=proc._drain_loop, daemon=True)
        proc._drain_thread.start()
        time.sleep(0.05)

        proc.close()

        self.assertIn(("WriteFile", b"\x04\x04"), k32.log)
        self.assertIn(("ClosePseudoConsole", True), k32.log)
        self.assertLess(
            k32.log.index(("WriteFile", b"\x04\x04")),
            k32.log.index(("ClosePseudoConsole", True)),
        )
        self.assertTrue(proc._closed)
        self.assertFalse(proc._drain_thread.is_alive())

    def test_conpty_constructor_failure_still_drains_during_close_pseudo_console(self):
        # P0-3 / R-5 / R-6 회귀: CreateProcessW 실패 경로에서 실제 드레인 스레드 활성 여부와
        # ReadFile 종료 후 출력 파이프 핸들 해제 순서를 검증
        events = []
        drain_entered = threading.Event()
        drain_exited = threading.Event()
        closed_handles = []

        class FailingK32:
            def __init__(self):
                self.conpty_closed = False
                self._pipe_id = 10
                self.out_read_handle = None

            def CreatePipe(self, r_ptr, w_ptr, sa, size):
                self._pipe_id += 2
                r_ptr._obj.value = self._pipe_id
                w_ptr._obj.value = self._pipe_id + 1
                # 두 번째 CreatePipe가 pty_out_read / pty_out_write
                if self._pipe_id == 14:
                    self.out_read_handle = self._pipe_id
                return 1

            def CreatePseudoConsole(self, coord, h_in, h_out, flags, hpc_ptr):
                hpc_ptr._obj.value = 99
                return 0

            def InitializeProcThreadAttributeList(self, ptr, count, flags, size_ptr):
                if ptr is None:
                    size_ptr._obj.value = 32
                    return 0
                return 1

            def UpdateProcThreadAttribute(self, *args):
                return 1

            def DeleteProcThreadAttributeList(self, ptr):
                return None

            def CreateProcessW(self, *args):
                si_ptr = args[8]
                si_obj = si_ptr._obj
                events.append(
                    (
                        "CreateProcessW",
                        si_obj.StartupInfo.dwFlags,
                        si_obj.StartupInfo.hStdInput,
                        si_obj.StartupInfo.hStdOutput,
                        si_obj.StartupInfo.hStdError,
                    )
                )
                return 0  # 실패 유도

            def ClosePseudoConsole(self, h):
                # 실제 드레인 스레드가 ReadFile에 진입해 살아있는지 검증 (하드코딩 True 금지)
                drain_entered.wait(timeout=0.5)
                actually_alive = drain_entered.is_set() and not drain_exited.is_set()
                events.append(("ClosePseudoConsole", actually_alive))
                self.conpty_closed = True

            def ReadFile(self, h, buf, n, rd, ovl):
                drain_entered.set()
                if self.conpty_closed:
                    rd._obj.value = 0
                    drain_exited.set()
                    events.append(("ReadFileEOF", True))
                    return 0
                events.append(("ReadFile", True))
                time.sleep(0.02)
                rd._obj.value = 8
                return 1

            def CloseHandle(self, h):
                val = h.value if hasattr(h, "value") else h
                closed_handles.append(val)
                if val == self.out_read_handle:
                    events.append(("CloseOutRead", drain_exited.is_set()))
                return 1

        fk = FailingK32()
        with patch.object(win_conpty, "_kernel32", return_value=fk), \
             patch.object(win_conpty.ctypes, "WinError", side_effect=OSError("spawn failed"), create=True), \
             patch.object(win_conpty.ctypes, "get_last_error", return_value=2, create=True):
            with self.assertRaises(OSError):
                win_conpty.ConPtyProcess([r"C:\missing\agy.exe"])
        self.assertIn(("ClosePseudoConsole", True), events)
        self.assertIn(("ReadFile", True), events)
        # R-5: 출력 파이프 핸들은 ReadFile EOF 이후에만 닫혀야 함
        self.assertIn(("CloseOutRead", True), events)
        self.assertIn(
            ("CreateProcessW", win_conpty.STARTF_USESTDHANDLES, None, None, None),
            events,
        )

    def test_find_agy_checks_env_and_windows_locations(self):
        with tempfile.TemporaryDirectory() as td:
            # 1) 공식 install.ps1 경로 (%LOCALAPPDATA%\agy\bin\agy.exe) 우선 탐지
            official_agy = Path(td) / "agy" / "bin" / "agy.exe"
            official_agy.parent.mkdir(parents=True)
            official_agy.write_bytes(b"MZ")
            # 2) Antigravity 번들 경로
            fake_agy = Path(td) / "Programs" / "Antigravity" / "bin" / "agy.cmd"
            fake_agy.parent.mkdir(parents=True)
            fake_agy.write_text("@echo off\n", encoding="utf-8")
            with patch.object(gemini_api.sys, "platform", "win32"), \
                 patch.object(gemini_api.shutil, "which", return_value=None), \
                 patch.dict(os.environ, {"AGY_BINARY": "", "LOCALAPPDATA": td, "APPDATA": td}, clear=False):
                self.assertEqual(gemini_api.find_agy(), str(official_agy))
                official_agy.unlink()
                self.assertEqual(gemini_api.find_agy(), str(fake_agy))


if __name__ == "__main__":
    unittest.main()
