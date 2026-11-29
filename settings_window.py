"""settings_window.py - macOS 네이티브 AppKit 설정 창.

트레이 메뉴의 '설정…' 클릭 시 열리는 네이티브 설정 패널을 제공한다.
모델 선택과 테마는 트레이 메뉴에서 직관적으로 전환하므로 이 창에서는 건드리지 않고,
메뉴바 표시 항목, 로그인 시 자동 실행, 갱신 주기 3종만 직관적으로 제어한다.
"""
from __future__ import annotations

import sys
from typing import Callable

import config
import launch_agent

DISPLAY_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("both", "5시간 + 주간"),
    ("session", "5시간만"),
    ("weekly", "주간만"),
)


def format_duration(seconds: int) -> str:
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{seconds // 3600}시간"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60}분"
    return f"{seconds}초"


def build_popup_choices(
    presets: tuple[tuple[int, str], ...], current_value: int
) -> list[tuple[int, str]]:
    """프리셋 목록에 현재 설정값이 없으면 '(사용자 지정)' 항목을 동적으로 포함해 손실을 막는다."""
    choices = list(presets)
    preset_values = {v for v, _ in choices}
    if current_value not in preset_values:
        choices.append((current_value, f"{format_duration(current_value)} (사용자 지정)"))
        choices.sort(key=lambda item: item[0])
    return choices


def apply_gui_changes(
    base_cfg: dict,
    *,
    menubar_display: str,
    desktop_cache_check: int,
    gemini_poll_seconds: int,
    poll_seconds: int,
) -> dict:
    """service, theme 및 숨겨진 호환 키는 그대로 보존한 채 설정 창 항목만 반영한다."""
    merged = dict(base_cfg)
    merged["menubar_display"] = menubar_display
    merged["desktop_cache_check"] = desktop_cache_check
    merged["gemini_poll_seconds"] = gemini_poll_seconds
    merged["poll_seconds"] = poll_seconds
    return config.normalize(merged)


if sys.platform == "darwin":
    import AppKit
    import Foundation
    import objc

    class FlippedView(AppKit.NSView):
        def isFlipped(self):
            return True

    class SettingsWindow(AppKit.NSWindow):
        def performKeyEquivalent_(self, event):
            flags = event.modifierFlags() & AppKit.NSEventModifierFlagDeviceIndependentFlagsMask
            if flags == AppKit.NSEventModifierFlagCommand:
                chars = (event.charactersIgnoringModifiers() or "").lower()
                if chars == "w":
                    self.performClose_(None)
                    return True
            return objc.super(SettingsWindow, self).performKeyEquivalent_(event)

        def cancelOperation_(self, sender):
            self.close()

    def _make_label(
        text: str,
        frame: tuple[float, float, float, float],
        *,
        size: float = 13.0,
        weight: float | None = None,
        secondary: bool = False,
        wrap: bool = False,
    ):
        tf = AppKit.NSTextField.alloc().initWithFrame_(AppKit.NSMakeRect(*frame))
        tf.setStringValue_(text)
        tf.setEditable_(False)
        tf.setSelectable_(False)
        tf.setBezeled_(False)
        tf.setDrawsBackground_(False)
        font_weight = weight if weight is not None else AppKit.NSFontWeightRegular
        tf.setFont_(AppKit.NSFont.systemFontOfSize_weight_(size, font_weight))
        tf.setTextColor_(
            AppKit.NSColor.secondaryLabelColor()
            if secondary
            else AppKit.NSColor.labelColor()
        )
        if wrap:
            tf.setUsesSingleLineMode_(False)
            tf.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        return tf

    def _make_card(frame: tuple[float, float, float, float]):
        box = AppKit.NSBox.alloc().initWithFrame_(AppKit.NSMakeRect(*frame))
        box.setBoxType_(AppKit.NSBoxCustom)
        box.setBorderWidth_(1.0)
        box.setCornerRadius_(10.0)
        box.setBorderColor_(AppKit.NSColor.separatorColor())
        box.setFillColor_(AppKit.NSColor.controlBackgroundColor())
        box.setContentViewMargins_(AppKit.NSMakeSize(0, 0))
        inner = FlippedView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, frame[2], frame[3])
        )
        box.setContentView_(inner)
        return box, inner

    def _make_divider(x: float, y: float, w: float):
        sep = AppKit.NSBox.alloc().initWithFrame_(AppKit.NSMakeRect(x, y, w, 1))
        sep.setBoxType_(AppKit.NSBoxSeparator)
        return sep

    class SettingsController(Foundation.NSObject):
        def init(self):
            self = objc.super(SettingsController, self).init()
            if self is None:
                return None
            self._on_saved = None
            self._on_open_json = None
            self._cache_choices = []
            self._gemini_choices = []
            self._claude_choices = []
            self._window = None
            self._positioned = False
            self._build_ui()
            return self

        @objc.python_method
        def _build_ui(self):
            w, h = 468, 438
            style = AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
            win = SettingsWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                AppKit.NSMakeRect(0, 0, w, h),
                style,
                AppKit.NSBackingStoreBuffered,
                False,
            )
            win.setTitle_("LLMUsage 설정")
            win.setReleasedWhenClosed_(False)

            root = FlippedView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, w, h))
            win.setContentView_(root)

            margin = 24
            card_w = w - margin * 2  # 420

            # ---- 섹션 1: 표시 및 실행 ----
            root.addSubview_(
                _make_label(
                    "표시 및 실행",
                    (margin + 2, 18, card_w, 18),
                    size=13.0,
                    weight=AppKit.NSFontWeightSemibold,
                )
            )
            card1, inner1 = _make_card((margin, 42, card_w, 120))
            root.addSubview_(card1)

            inner1.addSubview_(_make_label("메뉴바 표시 항목", (16, 15, 140, 20)))
            seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(
                AppKit.NSMakeRect(166, 12, 238, 25)
            )
            seg.setSegmentCount_(len(DISPLAY_SEGMENTS))
            seg.setTrackingMode_(AppKit.NSSegmentSwitchTrackingSelectOne)
            seg.setSegmentStyle_(AppKit.NSSegmentStyleAutomatic)
            for idx, (_, label) in enumerate(DISPLAY_SEGMENTS):
                seg.setLabel_forSegment_(label, idx)
                seg.setWidth_forSegment_(77, idx)
            inner1.addSubview_(seg)
            self._display_seg = seg

            inner1.addSubview_(
                _make_label(
                    "메뉴를 클릭하면 항상 5시간·주간 전체 사용량을 함께 볼 수 있습니다.",
                    (16, 42, card_w - 32, 16),
                    size=11.0,
                    secondary=True,
                )
            )
            inner1.addSubview_(_make_divider(16, 66, card_w - 32))

            inner1.addSubview_(_make_label("로그인 시 자동 실행", (16, 76, 260, 20)))
            inner1.addSubview_(
                _make_label(
                    "맥에 로그인할 때 메뉴바 앱을 자동으로 실행합니다.",
                    (16, 96, 320, 16),
                    size=11.0,
                    secondary=True,
                )
            )
            if hasattr(AppKit, "NSSwitch"):
                sw = AppKit.NSSwitch.alloc().initWithFrame_(
                    AppKit.NSMakeRect(card_w - 56, 80, 40, 24)
                )
            else:
                sw = AppKit.NSButton.alloc().initWithFrame_(
                    AppKit.NSMakeRect(card_w - 42, 82, 24, 24)
                )
                sw.setButtonType_(AppKit.NSButtonTypeSwitch)
                sw.setTitle_("")
            inner1.addSubview_(sw)
            self._autostart_switch = sw

            # ---- 섹션 2: 갱신 주기 ----
            root.addSubview_(
                _make_label(
                    "갱신 주기",
                    (margin + 2, 178, card_w, 18),
                    size=13.0,
                    weight=AppKit.NSFontWeightSemibold,
                )
            )
            card2, inner2 = _make_card((margin, 202, card_w, 168))
            root.addSubview_(card2)

            inner2.addSubview_(_make_label("로컬 캐시 확인 주기", (16, 16, 190, 20)))
            pop_cache = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
                AppKit.NSMakeRect(224, 12, 180, 26), False
            )
            inner2.addSubview_(pop_cache)
            self._cache_popup = pop_cache

            inner2.addSubview_(_make_divider(16, 48, card_w - 32))

            inner2.addSubview_(_make_label("Gemini 자동 조회 주기", (16, 60, 190, 20)))
            pop_gemini = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
                AppKit.NSMakeRect(224, 56, 180, 26), False
            )
            inner2.addSubview_(pop_gemini)
            self._gemini_popup = pop_gemini

            inner2.addSubview_(_make_divider(16, 92, card_w - 32))

            inner2.addSubview_(_make_label("Claude API 폴백 주기", (16, 104, 190, 20)))
            pop_claude = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
                AppKit.NSMakeRect(224, 100, 180, 26), False
            )
            inner2.addSubview_(pop_claude)
            self._claude_popup = pop_claude

            inner2.addSubview_(
                _make_label(
                    "로컬 캐시가 멈췄을 때만 호출됩니다. 429 제한 방지를 위해 15분 이상을 권장합니다.",
                    (16, 134, card_w - 32, 24),
                    size=11.0,
                    secondary=True,
                    wrap=True,
                )
            )

            # ---- 하단 액션 버튼 바 ----
            btn_y = 390
            btn_reset = self._make_button(
                "기본값 복원", (margin, btn_y, 96, 28), b"onRestoreDefaults:"
            )
            btn_json = self._make_button(
                "JSON 파일 열기", (margin + 102, btn_y, 114, 28), b"onOpenJson:"
            )
            btn_cancel = self._make_button(
                "취소", (w - margin - 154, btn_y, 72, 28), b"onCancel:"
            )
            btn_cancel.setKeyEquivalent_("\x1b")

            btn_save = self._make_button(
                "저장", (w - margin - 76, btn_y, 76, 28), b"onSave:"
            )
            btn_save.setKeyEquivalent_("\r")

            for b in (btn_reset, btn_json, btn_cancel, btn_save):
                root.addSubview_(b)
            win.setDefaultButtonCell_(btn_save.cell())

            self._window = win

        @objc.python_method
        def _make_button(self, title: str, frame: tuple[float, float, float, float], action: bytes):
            btn = AppKit.NSButton.alloc().initWithFrame_(AppKit.NSMakeRect(*frame))
            btn.setTitle_(title)
            btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
            btn.setFont_(AppKit.NSFont.systemFontOfSize_(13.0))
            btn.setTarget_(self)
            btn.setAction_(action)
            return btn

        @objc.python_method
        def _fill_popup(self, popup, presets: tuple[tuple[int, str], ...], current: int) -> list[tuple[int, str]]:
            choices = build_popup_choices(presets, current)
            popup.removeAllItems()
            selected_idx = 0
            for idx, (val, label) in enumerate(choices):
                popup.addItemWithTitle_(label)
                if val == current:
                    selected_idx = idx
            popup.selectItemAtIndex_(selected_idx)
            return choices

        @objc.python_method
        def _populate_values(self, cfg: dict, autostart: bool):
            mode = cfg.get("menubar_display", "both")
            seg_idx = next(
                (i for i, (k, _) in enumerate(DISPLAY_SEGMENTS) if k == mode), 0
            )
            self._display_seg.setSelectedSegment_(seg_idx)
            self._autostart_switch.setState_(
                AppKit.NSControlStateValueOn if autostart else AppKit.NSControlStateValueOff
            )
            self._cache_choices = self._fill_popup(
                self._cache_popup,
                config.CACHE_CHECK_OPTIONS,
                int(cfg.get("desktop_cache_check", 20)),
            )
            self._gemini_choices = self._fill_popup(
                self._gemini_popup,
                config.GEMINI_POLL_OPTIONS,
                int(cfg.get("gemini_poll_seconds", 300)),
            )
            self._claude_choices = self._fill_popup(
                self._claude_popup,
                config.CLAUDE_POLL_OPTIONS,
                int(cfg.get("poll_seconds", 900)),
            )

        @objc.python_method
        def show(
            self,
            on_saved: Callable[[], None] | None = None,
            on_open_json: Callable[[], None] | None = None,
        ):
            self._on_saved = on_saved
            self._on_open_json = on_open_json
            self._populate_values(config.load(), launch_agent.is_enabled())
            if not self._positioned:
                self._window.center()
                self._positioned = True
            AppKit.NSApp.activateIgnoringOtherApps_(True)
            self._window.makeKeyAndOrderFront_(None)
            self._window.orderFrontRegardless()

        @objc.typedSelector(b"v@:@")
        def onRestoreDefaults_(self, sender):
            self._populate_values(dict(config.GUI_DEFAULTS), False)

        @objc.typedSelector(b"v@:@")
        def onOpenJson_(self, sender):
            if self._on_open_json is not None:
                self._on_open_json()

        @objc.typedSelector(b"v@:@")
        def onCancel_(self, sender):
            self._window.close()

        @objc.typedSelector(b"v@:@")
        def onSave_(self, sender):
            seg_idx = int(self._display_seg.selectedSegment())
            display_mode = (
                DISPLAY_SEGMENTS[seg_idx][0]
                if 0 <= seg_idx < len(DISPLAY_SEGMENTS)
                else "both"
            )
            cache_idx = int(self._cache_popup.indexOfSelectedItem())
            cache_sec = (
                self._cache_choices[cache_idx][0]
                if 0 <= cache_idx < len(self._cache_choices)
                else config.DEFAULTS["desktop_cache_check"]
            )
            gemini_idx = int(self._gemini_popup.indexOfSelectedItem())
            gemini_sec = (
                self._gemini_choices[gemini_idx][0]
                if 0 <= gemini_idx < len(self._gemini_choices)
                else config.DEFAULTS["gemini_poll_seconds"]
            )
            claude_idx = int(self._claude_popup.indexOfSelectedItem())
            claude_sec = (
                self._claude_choices[claude_idx][0]
                if 0 <= claude_idx < len(self._claude_choices)
                else config.DEFAULTS["poll_seconds"]
            )
            autostart = (
                int(self._autostart_switch.state()) == AppKit.NSControlStateValueOn
            )

            updated = apply_gui_changes(
                config.load(),
                menubar_display=display_mode,
                desktop_cache_check=cache_sec,
                gemini_poll_seconds=gemini_sec,
                poll_seconds=claude_sec,
            )
            config.save(updated)
            launch_agent.set_enabled(autostart)
            self._window.close()
            if self._on_saved is not None:
                self._on_saved()

    _controller: SettingsController | None = None

    def show_settings(
        on_saved: Callable[[], None] | None = None,
        on_open_json: Callable[[], None] | None = None,
    ) -> None:
        def _open_on_main():
            global _controller
            if _controller is None:
                _controller = SettingsController.alloc().init()
            _controller.show(on_saved=on_saved, on_open_json=on_open_json)

        if Foundation.NSThread.isMainThread():
            _open_on_main()
        else:
            AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(_open_on_main)
else:
    def show_settings(
        on_saved: Callable[[], None] | None = None,
        on_open_json: Callable[[], None] | None = None,
    ) -> None:
        if on_open_json is not None:
            on_open_json()
