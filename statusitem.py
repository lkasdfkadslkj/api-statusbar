"""statusitem.py - pystray 의 macOS 상태 아이템을 가로로 긴 필 아이콘, 더블클릭,
그리고 클릭해도 닫히지 않는 복수 선택 체크박스 서브메뉴에 맞게 확장한다."""
from __future__ import annotations

import io
from typing import Callable, Sequence

import AppKit
import Foundation
import objc
import pystray

from pill import SCALE

CHECKBOX_ROW_WIDTH = 152.0
CHECKBOX_ROW_HEIGHT = 26.0


def _run_on_main(fn: Callable[[], None]) -> None:
    """AppKit 뷰·윈도우·툴팁 조작은 반드시 메인 스레드에서 실행한다."""
    if Foundation.NSThread.isMainThread():
        fn()
    else:
        def _op() -> None:
            fn()
        AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(_op)


class CheckboxMenuRowView(AppKit.NSView):
    """NSMenuItem 안에 들어가 클릭해도 메뉴를 닫지 않는 네이티브 체크박스 행."""

    def initWithFrame_title_checked_enabled_tag_target_action_(
        self, frame, title, checked, enabled, tag, target, action
    ):
        self = objc.super(CheckboxMenuRowView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._hovered = False
        self._tracking_area = None

        btn = AppKit.NSButton.alloc().initWithFrame_(
            AppKit.NSMakeRect(12.0, 3.0, frame.size.width - 24.0, frame.size.height - 6.0)
        )
        btn.setButtonType_(AppKit.NSButtonTypeSwitch)
        btn.setTitle_(title)
        btn.setFont_(AppKit.NSFont.menuFontOfSize_(13.0))
        btn.setState_(
            AppKit.NSControlStateValueOn if checked else AppKit.NSControlStateValueOff
        )
        btn.setEnabled_(bool(enabled))
        btn.setTag_(int(tag))
        btn.setTarget_(target)
        btn.setAction_(action)
        self.addSubview_(btn)
        self._button = btn
        return self

    @objc.python_method
    def button(self):
        return self._button

    def updateTrackingAreas(self):
        objc.super(CheckboxMenuRowView, self).updateTrackingAreas()
        if self._tracking_area is not None:
            self.removeTrackingArea_(self._tracking_area)
        opts = (
            AppKit.NSTrackingMouseEnteredAndExited
            | AppKit.NSTrackingActiveAlways
            | AppKit.NSTrackingInVisibleRect
        )
        self._tracking_area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), opts, self, None
        )
        self.addTrackingArea_(self._tracking_area)

    def viewWillMoveToWindow_(self, new_window):
        objc.super(CheckboxMenuRowView, self).viewWillMoveToWindow_(new_window)
        if new_window is None and self._hovered:
            self._hovered = False
            self.setNeedsDisplay_(True)

    def mouseEntered_(self, event):
        self._hovered = True
        self.setNeedsDisplay_(True)

    def mouseExited_(self, event):
        self._hovered = False
        self.setNeedsDisplay_(True)

    def mouseDown_(self, event):
        # 행 좌우 여백이나 마지막 1개(비활성) 행을 눌러도 NSMenu 로 이벤트가
        # 전파되어 메뉴가 닫히지 않도록 직접 이벤트를 소비한다.
        if self._button is not None and self._button.isEnabled():
            self._button.performClick_(None)

    def mouseUp_(self, event):
        pass

    def drawRect_(self, dirty_rect):
        if self._hovered and self._button is not None and self._button.isEnabled():
            rect = AppKit.NSInsetRect(self.bounds(), 6.0, 1.0)
            path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                rect, 5.0, 5.0
            )
            AppKit.NSColor.labelColor().colorWithAlphaComponent_(0.10).setFill()
            path.fill()


class CheckboxSubmenuController(Foundation.NSObject):
    """모델 복수 선택 체크박스 서브메뉴의 상태와 최소 1개 선택 제약을 관리한다."""

    def initWithOptions_selected_onToggle_(self, options, selected, on_toggle):
        self = objc.super(CheckboxSubmenuController, self).init()
        if self is None:
            return None
        self._options = list(options)
        self._keys = [key for key, _ in self._options]
        self._on_toggle = on_toggle
        self._buttons = {}
        self._rows = []
        self._menu = self._build_submenu(list(selected))
        return self

    @objc.python_method
    def menu(self):
        return self._menu

    @objc.python_method
    def _build_submenu(self, selected: list[str]):
        submenu = AppKit.NSMenu.alloc().initWithTitle_("")
        submenu.setAutoenablesItems_(False)
        for idx, (key, label) in enumerate(self._options):
            checked = key in selected
            enabled = not (checked and len(selected) <= 1)
            row = CheckboxMenuRowView.alloc().initWithFrame_title_checked_enabled_tag_target_action_(
                AppKit.NSMakeRect(0.0, 0.0, CHECKBOX_ROW_WIDTH, CHECKBOX_ROW_HEIGHT),
                label,
                checked,
                enabled,
                idx,
                self,
                b"onToggleCheckbox:",
            )
            item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                label, None, ""
            )
            item.setView_(row)
            submenu.addItem_(item)
            self._rows.append(row)
            self._buttons[key] = row.button()
        return submenu

    @objc.python_method
    def sync_selected(self, selected: Sequence[str]):
        selected_set = set(selected)
        only_one = len(selected_set) <= 1
        for key, btn in self._buttons.items():
            checked = key in selected_set
            btn.setState_(
                AppKit.NSControlStateValueOn if checked else AppKit.NSControlStateValueOff
            )
            btn.setEnabled_(not (checked and only_one))

    @objc.typedSelector(b"v@:@")
    def onToggleCheckbox_(self, sender):
        idx = int(sender.tag())
        if not (0 <= idx < len(self._keys)):
            return
        key = self._keys[idx]
        checked = int(sender.state()) == AppKit.NSControlStateValueOn
        new_selected = self._on_toggle(key, checked)
        if new_selected is not None:
            self.sync_selected(new_selected)


def build_checkbox_submenu(
    options: Sequence[tuple[str, str]],
    selected: Sequence[str],
    on_toggle: Callable[[str, bool], Sequence[str] | None],
):
    """클릭해도 메뉴가 닫히지 않는 체크박스 서브메뉴와 컨트롤러(수명 유지용)를 반환한다."""
    ctrl = CheckboxSubmenuController.alloc().initWithOptions_selected_onToggle_(
        options, selected, on_toggle
    )
    return ctrl.menu(), ctrl


class WideIconDelegate(Foundation.NSObject):
    icon = objc.ivar()

    @objc.namedSelector(b"showMenuDelayed:")
    def showMenuDelayed_(self, sender):
        if self.icon is None:
            return
        # 메뉴는 여는 순간 최신 값으로 만든다(아래 WideIcon._update_menu 참고).
        self.icon._build_menu()
        if self.icon._nsmenu:
            self.icon._status_item.popUpStatusItemMenu_(self.icon._nsmenu)

    @objc.namedSelector(b"activateButton:")
    def activateButton_(self, sender):
        event = AppKit.NSApp.currentEvent()
        if not event:
            self.showMenuDelayed_(sender)
            return

        # 우클릭 또는 Control+클릭 시 딜레이 없이 즉시 메뉴 오픈
        if event.type() in (AppKit.NSEventTypeRightMouseDown, AppKit.NSEventTypeRightMouseUp) or (event.modifierFlags() & AppKit.NSEventModifierFlagControl):
            AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(
                self, b"showMenuDelayed:", None)
            self.showMenuDelayed_(sender)
            return

        count = event.clickCount()
        if count == 2:
            # 더블클릭 발생: 대기 중인 메뉴 팝업 취소하고 더블클릭 핸들러 실행
            AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(
                self, b"showMenuDelayed:", None)
            if hasattr(self.icon, "on_double_click") and self.icon.on_double_click:
                self.icon.on_double_click(self.icon)
        elif count == 1:
            # 1회 클릭: 더블클릭 입력 여부를 위해 0.25초 대기 후 메뉴 표시
            self.performSelector_withObject_afterDelay_(
                b"showMenuDelayed:", None, 0.25)

    @objc.namedSelector(b"activateMenuItem:")
    def activateMenuItem_(self, sender):
        if hasattr(self.icon, "_menu_handle") and self.icon._menu_handle:
            nsmenu, callbacks = self.icon._menu_handle[:2]
            idx = sender.tag()
            if 0 <= idx < len(callbacks):
                callbacks[idx](self.icon)


class WideIcon(pystray.Icon):
    """pystray 의 macOS 백엔드는 아이콘을 메뉴바 두께에 맞춰 정사각형으로
    강제 리사이즈한다(_darwin.Icon._assert_image). 우리 필 아이콘은 가로가
    긴 형태라 그 로직을 우회해 원본 비율 그대로 표시하며, 더블클릭과
    커스텀 체크박스 서브메뉴를 지원한다."""

    def __init__(self, *args, on_double_click=None, custom_submenus=None, **kwargs):
        super(WideIcon, self).__init__(*args, **kwargs)
        self.on_double_click = on_double_click
        self._custom_submenus = dict(custom_submenus or {})
        self._building_retainers = []
        self._nsmenu = None

        self._custom_delegate = WideIconDelegate.alloc().init()
        self._custom_delegate.icon = self
        button = self._status_item.button()
        button.setTarget_(self._custom_delegate)
        button.setAction_(b"activateButton:")
        button.sendActionOn_(
            AppKit.NSEventMaskLeftMouseDown |
            AppKit.NSEventMaskRightMouseDown
        )

    def _update_title(self):
        # NSToolTipManager 는 마우스가 아이콘 위에 있을 때 즉시 툴팁 NSWindow 를
        # 갱신하므로 백그라운드 스레드에서 setToolTip_ 을 부르면 SIGTRAP 크래시가 난다.
        def _apply():
            button = self._status_item.button()
            if button is not None:
                button.setToolTip_(self.title)
        _run_on_main(_apply)

    def _show(self):
        self._assert_image()
        self._update_title()
        def _apply():
            button = self._status_item.button()
            if button is not None:
                button.setHidden_(False)
        _run_on_main(_apply)

    def _hide(self):
        def _apply():
            button = self._status_item.button()
            if button is not None:
                button.setHidden_(True)
        _run_on_main(_apply)

    def _update_menu(self):
        # 20초마다 오는 갱신에서 NSMenu 를 통째로 다시 만들면, PyObjC 가
        # Objective-C 객체를 만들 때마다 조금씩 남기는 메모리가 쌓인다.
        # 메뉴 문구(갱신 n분 전 등)는 열 때만 보이므로 여기선 만들지 않고,
        # 클릭해서 여는 순간 _build_menu() 로 만든다.
        # status_item 에 직접 setMenu_ 를 지정하면 AppKit 이 클릭 이벤트를 가로채므로
        # setMenu_(None)으로 두고 popUpStatusItemMenu_ 로 띄운다.
        def _apply():
            self._status_item.setMenu_(None)
        _run_on_main(_apply)

    def _build_menu(self):
        callbacks = []
        retainers = []
        self._building_retainers = retainers
        try:
            nsmenu = self._create_menu(self.menu, callbacks)
        finally:
            self._building_retainers = []
        self._nsmenu = nsmenu
        self._menu_handle = (nsmenu, callbacks, retainers) if nsmenu else None

    def _create_menu_item(self, descriptor, callbacks):
        if (
            descriptor is not pystray.Menu.SEPARATOR
            and descriptor.submenu
            and descriptor.text in self._custom_submenus
        ):
            menu_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                descriptor.text, None, ""
            )
            submenu, retainer = self._custom_submenus[descriptor.text]()
            menu_item.setSubmenu_(submenu)
            menu_item.setEnabled_(True)
            self._building_retainers.append(retainer)
            return menu_item

        item = super(WideIcon, self)._create_menu_item(descriptor, callbacks)
        if item:
            item.setTarget_(self._custom_delegate)
            item.setAction_(b"activateMenuItem:")
        return item

    def _assert_image(self):
        pil_icon = self._icon
        if pil_icon is None:
            return
        if (getattr(self, "_last_pil_icon", None) is pil_icon
                and self._icon_image is not None):
            return
        b = io.BytesIO()
        pil_icon.save(b, "png")
        data = Foundation.NSData(b.getvalue())
        image = AppKit.NSImage.alloc().initWithData_(data)
        image.setSize_(AppKit.NSMakeSize(
            pil_icon.width / SCALE, pil_icon.height / SCALE))
        image.setTemplate_(bool(pil_icon.info.get("is_template", False)))
        self._icon_image = image
        self._last_pil_icon = pil_icon
        # 워커 스레드에서 setImage_ 하면 AppKit 이 메뉴바 아이템 폭을 다시 계산하지
        # 않을 때가 있어, 값이 길어지면 그림이 옆 아이콘을 덮는다. 항상 메인 스레드에서
        # 최신 _icon_image 를 적용해 워커/메인 간 순서 역전으로 구버전이 덮어쓰이지 않게 한다.
        def _set_img():
            button = self._status_item.button()
            current = self._icon_image
            if button is not None and current is not None:
                button.setImage_(current)
                button.setNeedsLayout_(True)
                button.setNeedsDisplay_(True)

        _run_on_main(_set_img)
