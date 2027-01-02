import types
import unittest
from unittest.mock import patch

import config
import layered_panel
import taskbar
import taskbar_placement
import taskbar_render
from taskbar_placement import Rect, TaskbarInfo
from taskbar_render import RenderItem


class TaskbarRenderTests(unittest.TestCase):
    def test_all_style_mode_theme_and_service_count_combinations(self):
        sample_sets = [
            [RenderItem("claude", 81, 45)],
            [RenderItem("claude", 12, 80, "normal", "warning"), RenderItem("gemini", 96, 100, "critical", "critical")],
            [
                RenderItem("claude", 0, 5),
                RenderItem("gemini", None, 40, dim=True),
                RenderItem("codex", 75, 95, "warning", "critical"),
            ],
        ]
        for style in ("bar", "compact"):
            for mode in ("both", "session", "weekly"):
                for theme in ("dark", "light"):
                    for items in sample_sets:
                        img = taskbar_render.render_taskbar(
                            items,
                            bar_style=style,
                            display_mode=mode,
                            resolved_theme=theme,
                            dpi_scale=1.0,
                            crit_pct=95,
                        )
                        expected_tile_w = taskbar_render.tile_width_dip(style, mode)
                        expected_w = expected_tile_w * len(items) + taskbar_render.TILE_GAP * (len(items) - 1)
                        self.assertEqual(img.size, (expected_w, taskbar_render.LOGICAL_HEIGHT))
                        self.assertEqual(img.mode, "RGBA")
                        # 알파 채널이 완전히 비어 있지 않고, 외곽 모서리는 투명해야 함
                        alpha = img.getchannel("A")
                        lo, hi = alpha.getextrema()
                        self.assertEqual(lo, 0)
                        self.assertGreater(hi, 0)
                        # UpdateLayeredWindow용 Premultiplied BGRA 길이 검증
                        raw = taskbar_render.to_premultiplied_bgra(img)
                        self.assertEqual(len(raw), img.width * img.height * 4)

    def test_dpi_scaling_and_hangul_flash_text(self):
        for dpi_scale in (1.0, 1.25, 1.5, 2.0):
            img = taskbar_render.render_taskbar(
                [RenderItem("claude", 50, 20)],
                bar_style="bar",
                display_mode="both",
                resolved_theme="dark",
                dpi_scale=dpi_scale,
            )
            self.assertEqual(img.width, round(114 * dpi_scale))
            self.assertEqual(img.height, round(40 * dpi_scale))
            self.assertEqual(len(taskbar_render.to_premultiplied_bgra(img)), img.width * img.height * 4)

        for msg in ("로딩중…", "재로그인 필요", "갱신됨 ✓"):
            flash = taskbar_render.render_taskbar(
                [], resolved_theme="light", dpi_scale=1.25, flash_text=msg
            )
            self.assertGreaterEqual(flash.width, round(114 * 1.25))
            self.assertEqual(flash.height, round(40 * 1.25))
            self.assertEqual(len(taskbar_render.to_premultiplied_bgra(flash)), flash.width * flash.height * 4)

    def test_125_percent_dpi_right_border_not_clipped(self):
        # P2-5 회귀: 125% 배율에서 우측 테두리가 캔버스 밖으로 잘리지 않아야 함
        img = taskbar_render.render_taskbar(
            [RenderItem("claude", 50, 20)],
            bar_style="bar",
            display_mode="both",
            resolved_theme="dark",
            dpi_scale=1.25,
        )
        # 우측 끝 픽셀 열의 세로 중앙에 테두리 알파가 존재해야 함
        right_col_alphas = [img.getpixel((img.width - 1, y))[3] for y in range(10, img.height - 10)]
        self.assertGreater(max(right_col_alphas), 0)


class TaskbarPlacementTests(unittest.TestCase):
    def test_primary_horizontal_and_dpi_scaling(self):
        for scale in (1.0, 1.25, 1.5, 2.0):
            tb_h = round(48 * scale)
            tb = TaskbarInfo(
                hwnd=1,
                rect=Rect(0, 1080 - tb_h, 1920, 1080),
                tray_rect=Rect(1720, 1080 - tb_h, 1920, 1080),
                monitor_rect=Rect(0, 0, 1920, 1080),
                work_rect=Rect(0, 0, 1920, 1080 - tb_h),
                dpi_scale=scale,
                is_primary=True,
                visible=True,
            )
            pw, ph = round(114 * scale), round(40 * scale)
            pos = taskbar_placement.compute_panel_rect(tb, pw, ph)
            self.assertEqual(pos.right, 1720 - round(10 * scale))
            self.assertGreaterEqual(pos.top, tb.rect.top)
            self.assertLessEqual(pos.bottom, tb.rect.bottom)

    def test_negative_coordinate_secondary_monitor_without_tray_wnd(self):
        # 좌측 보조 모니터(-1920..0), Win11 구조로 TrayNotifyWnd 없음
        tb = TaskbarInfo(
            hwnd=2,
            rect=Rect(-1920, 1032, 0, 1080),
            tray_rect=None,
            monitor_rect=Rect(-1920, 0, 0, 1080),
            work_rect=Rect(-1920, 0, 0, 1032),
            dpi_scale=1.0,
            is_primary=False,
            visible=True,
        )
        pos = taskbar_placement.compute_panel_rect(tb, 114, 40)
        # 시계 영역(108px) + 마진(10px) 왼쪽
        self.assertEqual(pos.right, -118)
        self.assertEqual(pos.left, -232)
        self.assertGreaterEqual(pos.left, tb.rect.left)

    def test_vertical_taskbar_placement(self):
        tb = TaskbarInfo(
            hwnd=3,
            rect=Rect(0, 0, 80, 1080),
            tray_rect=Rect(0, 900, 80, 1080),
            monitor_rect=Rect(0, 0, 1920, 1080),
            work_rect=Rect(80, 0, 1920, 1080),
            dpi_scale=1.0,
            is_primary=True,
            visible=True,
        )
        pos = taskbar_placement.compute_panel_rect(tb, 62, 40)
        self.assertEqual(pos.left, 9)
        self.assertEqual(pos.bottom, 890)

    def test_maximized_window_not_hidden_vs_true_fullscreen_hidden(self):
        mon = Rect(0, 0, 1920, 1080)
        # 일반 최대화 창: 작업표시줄 위(1032)까지만 클라이언트 영역이 미침
        maximized_client = Rect(0, 0, 1920, 1032)
        self.assertFalse(taskbar_placement.is_fullscreen_client_rect(maximized_client, mon))

        # 실제 전체화면 앱(유튜브 F, 게임 등): 클라이언트 영역이 모니터 전체를 덮음
        fullscreen_client = Rect(0, 0, 1920, 1080)
        self.assertTrue(taskbar_placement.is_fullscreen_client_rect(fullscreen_client, mon))

    def test_auto_hide_taskbar_with_maximized_vs_fullscreen(self):
        # P1-4 회귀: 자동 숨김 작업표시줄(work_rect == monitor_rect)
        mon = Rect(0, 0, 1920, 1080)
        # 1) 자동 숨김 작업표시줄이 올라와 있고, 최대화 창(Chrome/VS Code)이 화면 전체를 덮은 경우 → 표시 유지
        tb_shown = TaskbarInfo(
            hwnd=1,
            rect=Rect(0, 1032, 1920, 1080),
            tray_rect=None,
            monitor_rect=mon,
            work_rect=mon,
            dpi_scale=1.0,
            is_primary=True,
            visible=True,
        )
        self.assertFalse(taskbar_placement.should_hide_panel(tb_shown, Rect(0, 0, 1920, 1080)))
        with patch.object(taskbar_placement, "is_foreground_fullscreen_on_monitor", return_value=True) as mock_fg:
            self.assertFalse(taskbar_placement.should_hide_for_taskbar(tb_shown))
            mock_fg.assert_not_called()

        # 2) 자동 숨김 작업표시줄이 내려가 있고 전체화면 앱 실행 중 → 숨김
        tb_hidden = TaskbarInfo(
            hwnd=1,
            rect=Rect(0, 1078, 1920, 1126),
            tray_rect=None,
            monitor_rect=mon,
            work_rect=mon,
            dpi_scale=1.0,
            is_primary=True,
            visible=True,
        )
        self.assertTrue(taskbar_placement.should_hide_panel(tb_hidden, Rect(0, 0, 1920, 1080)))
        self.assertTrue(taskbar_placement.should_hide_for_taskbar(tb_hidden))

        # 3) 일반(고정) 작업표시줄 + 진짜 전체화면 → 숨김, 최대화 → 표시
        tb_fixed = TaskbarInfo(
            hwnd=1,
            rect=Rect(0, 1032, 1920, 1080),
            tray_rect=None,
            monitor_rect=mon,
            work_rect=Rect(0, 0, 1920, 1032),
            dpi_scale=1.0,
            is_primary=True,
            visible=True,
        )
        self.assertFalse(taskbar_placement.should_hide_panel(tb_fixed, Rect(0, 0, 1920, 1032)))
        self.assertTrue(taskbar_placement.should_hide_panel(tb_fixed, Rect(0, 0, 1920, 1080)))

    def test_auto_hide_taskbar_detection(self):
        mon = Rect(0, 0, 1920, 1080)
        # 자동 숨김으로 화면 하단 2px만 걸친 상태
        slid_down = TaskbarInfo(
            hwnd=1,
            rect=Rect(0, 1078, 1920, 1126),
            tray_rect=None,
            monitor_rect=mon,
            work_rect=mon,
            dpi_scale=1.0,
            is_primary=True,
            visible=True,
        )
        self.assertTrue(taskbar_placement.is_taskbar_hidden(slid_down))

        # 정상 표시 상태
        normal = TaskbarInfo(
            hwnd=1,
            rect=Rect(0, 1032, 1920, 1080),
            tray_rect=None,
            monitor_rect=mon,
            work_rect=Rect(0, 0, 1920, 1032),
            dpi_scale=1.0,
            is_primary=True,
            visible=True,
        )
        self.assertFalse(taskbar_placement.is_taskbar_hidden(normal))

    def test_flyout_position_above_bottom_and_below_top_taskbar(self):
        work = Rect(0, 0, 1920, 1032)
        bottom_tb = Rect(0, 1032, 1920, 1080)
        anchor = Rect(1600, 1036, 1714, 1076)
        fx, fy = taskbar_placement.compute_flyout_position(anchor, bottom_tb, work, 300, 320, gap=8)
        self.assertEqual(fy, 1032 - 320 - 8)
        self.assertLessEqual(fx + 300, work.right)
        self.assertGreaterEqual(fx, work.left)

        top_work = Rect(0, 48, 1920, 1080)
        top_tb = Rect(0, 0, 1920, 48)
        top_anchor = Rect(1600, 4, 1714, 44)
        _, ty = taskbar_placement.compute_flyout_position(top_anchor, top_tb, top_work, 300, 320, gap=8)
        self.assertEqual(ty, 48 + 8)


class LayeredPanelQueueAndPopupLifecycleTests(unittest.TestCase):
    def setUp(self):
        layered_panel._events.clear()
        layered_panel._panels_by_hwnd.clear()

    def tearDown(self):
        layered_panel._events.clear()
        layered_panel._panels_by_hwnd.clear()

    def _make_panel(self, fake_root, callbacks):
        p = object.__new__(layered_panel.LayeredPanel)
        p.root = fake_root
        p.hwnd = 777
        p.tb_hwnd = 101
        p._on_click = callbacks.get("click")
        p._on_double_click = callbacks.get("dbl")
        p._on_hover_enter = callbacks.get("enter")
        p._on_hover_leave = callbacks.get("leave")
        p.x = p.y = 0
        p.width = p.height = 1
        p._visible = False
        p._destroyed = False
        p._tracking_hover = False
        p._ignore_next_lbutton_up = False
        p._click_timer = None
        p._hover_timer = None
        p._last_render_key = None
        layered_panel._panels_by_hwnd[p.hwnd] = p
        return p

    def test_wndproc_never_calls_tk_and_queue_dispatches_all_callbacks(self):
        # P0-1 & P2-1 회귀: _handle_message 동안 root.after/after_cancel 호출 0회
        scheduled = {}
        next_id = [1]
        tk_calls = []

        class FakeRoot:
            def after(self, ms, fn):
                tk_calls.append(("after", ms))
                tid = next_id[0]
                next_id[0] += 1
                scheduled[tid] = (ms, fn)
                return tid

            def after_cancel(self, tid):
                tk_calls.append(("after_cancel", tid))
                scheduled.pop(tid, None)

        fired = []
        panel = self._make_panel(
            FakeRoot(),
            {
                "click": lambda p: fired.append("click"),
                "dbl": lambda p: fired.append("dbl"),
                "enter": lambda p: fired.append("enter"),
                "leave": lambda p: fired.append("leave"),
            },
        )

        # WNDPROC 단계: 모든 마우스 메시지를 보내도 Tk 호출은 0회여야 함
        for msg in (
            layered_panel.WM_MOUSEMOVE,
            layered_panel.WM_MOUSELEAVE,
            layered_panel.WM_LBUTTONDOWN,
            layered_panel.WM_LBUTTONUP,
            layered_panel.WM_LBUTTONDBLCLK,
            layered_panel.WM_LBUTTONUP,
            layered_panel.WM_RBUTTONUP,
        ):
            panel._handle_message(msg, 0, 0)
        self.assertEqual(tk_calls, [])

        # 큐 소비 단계: 메인 스레드 폴링 시 콜백과 타이머가 정상 동작
        layered_panel.process_pending_events()
        # 더블클릭 1회 + 우클릭 1회 + 호버 이탈 1회 (더블클릭 뒤 LBUTTONUP은 무시됨)
        self.assertEqual(fired, ["leave", "dbl", "click"])
        self.assertEqual(scheduled, {})

        # 단일 좌클릭: 220ms 타이머 실행 시 click 발생
        fired.clear()
        panel._handle_message(layered_panel.WM_LBUTTONDOWN, 0, 0)
        panel._handle_message(layered_panel.WM_LBUTTONUP, 0, 0)
        layered_panel.process_pending_events()
        self.assertEqual(len(scheduled), 1)
        tid, (_, fn) = scheduled.popitem()
        fn()
        self.assertEqual(fired, ["click"])

        # P2-1: 더블클릭 후 창 밖에서 떼고(=LBUTTONUP 없음) 다시 클릭해도 다음 클릭이 살아 있어야 함
        fired.clear()
        panel._handle_message(layered_panel.WM_LBUTTONDBLCLK, 0, 0)
        panel._handle_message(layered_panel.WM_LBUTTONDOWN, 0, 0)
        panel._handle_message(layered_panel.WM_LBUTTONUP, 0, 0)
        layered_panel.process_pending_events()
        self.assertIn("dbl", fired)
        self.assertEqual(len(scheduled), 1)
        _, (_, fn2) = scheduled.popitem()
        fn2()
        self.assertEqual(fired, ["dbl", "click"])

        # 호버 진입 400ms 타이머 → enter
        fired.clear()
        panel._handle_message(layered_panel.WM_MOUSEMOVE, 0, 0)
        layered_panel.process_pending_events()
        self.assertEqual(len(scheduled), 1)
        _, (_, hfn) = scheduled.popitem()
        hfn()
        self.assertEqual(fired, ["enter"])

    def test_sync_panels_closes_popups_on_hide_and_destroy_only_for_owner(self):
        # P1-7 회귀: 숨김/파괴된 패널 소유 팝업만 닫고 다른 모니터 팝업은 유지
        class FakePanel:
            def __init__(self, tb_hwnd):
                self.tb_hwnd = tb_hwnd
                self.visible = True
                self.destroyed = False
                self._last_render_key = None
                self.width = 114
                self.height = 40

            def set_visible(self, v):
                self.visible = v

            def update_image(self, img, x, y):
                return True

            def move(self, x, y):
                pass

            def destroy(self):
                self.destroyed = True

        class FakePopup:
            def __init__(self, owner):
                self.owner_hwnd = owner
                self.closed = False

            def hide(self):
                self.closed = True
                self.owner_hwnd = None

            def close(self):
                self.closed = True
                self.owner_hwnd = None

        tb1 = TaskbarInfo(101, Rect(0, 1032, 1920, 1080), None, Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1032), 1.0, True)
        tb2 = TaskbarInfo(202, Rect(1920, 1032, 3840, 1080), None, Rect(1920, 0, 3840, 1080), Rect(1920, 0, 3840, 1032), 1.0, False)

        app = object.__new__(taskbar.TaskbarApp)
        app.is_dev = False
        app._own_pid = 1
        app.controller = taskbar.UsageController()
        app.panels = {101: FakePanel(101), 202: FakePanel(202)}
        app._tb_infos = {}
        app._last_panel_pos = {}
        app.tooltip = FakePopup(owner=101)
        app.flyout = FakePopup(owner=202)

        # 시나리오 1: tb1이 전체화면으로 숨겨짐 → tb1의 tooltip만 닫히고 tb2의 flyout은 유지
        with patch.object(config, "load", return_value=dict(config.DEFAULTS)), \
             patch.object(taskbar_placement, "enumerate_taskbars", return_value=[tb1, tb2]), \
             patch.object(taskbar_placement, "should_hide_for_taskbar", side_effect=lambda tb, own_pid=None: tb.hwnd == 101):
            app._sync_panels()
        self.assertTrue(app.tooltip.closed)
        self.assertFalse(app.flyout.closed)

        # 시나리오 2: tb2 모니터 연결 해제(제거) → tb2의 flyout도 닫힘
        with patch.object(config, "load", return_value=dict(config.DEFAULTS)), \
             patch.object(taskbar_placement, "enumerate_taskbars", return_value=[tb1]), \
             patch.object(taskbar_placement, "should_hide_for_taskbar", return_value=False):
            app._sync_panels()
        self.assertTrue(app.flyout.closed)
        self.assertNotIn(202, app.panels)


if __name__ == "__main__":
    unittest.main()
