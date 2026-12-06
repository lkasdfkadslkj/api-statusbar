"""statusitem.py - pystray 의 macOS 상태 아이템을 가로로 긴 필 아이콘과 더블클릭에 맞게 고친 것."""
from __future__ import annotations

import io

import AppKit
import Foundation
import objc
import pystray

from pill import SCALE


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
            # 더블클릭 발생: 대기 중인 메뉴 팝업 취소하고 모델 전환 실행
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
            nsmenu, callbacks = self.icon._menu_handle
            idx = sender.tag()
            if 0 <= idx < len(callbacks):
                callbacks[idx](self.icon)


class WideIcon(pystray.Icon):
    """pystray 의 macOS 백엔드는 아이콘을 메뉴바 두께에 맞춰 정사각형으로
    강제 리사이즈한다(_darwin.Icon._assert_image). 우리 필 아이콘은 가로가
    긴 형태라 그 로직을 우회해 원본 비율 그대로 표시하며, 더블클릭 모델 전환을 지원한다."""

    def __init__(self, *args, on_double_click=None, **kwargs):
        super(WideIcon, self).__init__(*args, **kwargs)
        self.on_double_click = on_double_click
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

    def _update_menu(self):
        # 20초마다 오는 갱신에서 NSMenu 를 통째로 다시 만들면, PyObjC 가
        # Objective-C 객체를 만들 때마다 조금씩 남기는 메모리가 쌓인다.
        # 메뉴 문구(갱신 n분 전 등)는 열 때만 보이므로 여기선 만들지 않고,
        # 클릭해서 여는 순간 _build_menu() 로 만든다.
        # status_item 에 직접 setMenu_ 를 지정하면 AppKit 이 클릭 이벤트를 가로채므로
        # setMenu_(None)으로 두고 popUpStatusItemMenu_ 로 띄운다.
        self._status_item.setMenu_(None)

    def _build_menu(self):
        callbacks = []
        nsmenu = self._create_menu(self.menu, callbacks)
        self._nsmenu = nsmenu
        self._menu_handle = (nsmenu, callbacks) if nsmenu else None

    def _create_menu_item(self, descriptor, callbacks):
        item = super(WideIcon, self)._create_menu_item(descriptor, callbacks)
        if item:
            item.setTarget_(self._custom_delegate)
            item.setAction_(b"activateMenuItem:")
        return item

    def _assert_image(self):
        if (getattr(self, "_last_pil_icon", None) is self._icon
                and self._icon_image is not None):
            return
        b = io.BytesIO()
        self._icon.save(b, "png")
        data = Foundation.NSData(b.getvalue())
        image = AppKit.NSImage.alloc().initWithData_(data)
        image.setSize_(AppKit.NSMakeSize(
            self._icon.width / SCALE, self._icon.height / SCALE))
        image.setTemplate_(bool(self._icon.info.get("is_template", False)))
        self._icon_image = image
        self._last_pil_icon = self._icon
        # 워커 스레드에서 setImage_ 하면 AppKit 이 메뉴바 아이템 폭을 다시 계산하지
        # 않을 때가 있어, 값이 길어지면 그림이 옆 아이콘을 덮는다. 항상 메인 스레드에서.
        button = self._status_item.button()
        def _set_img():
            button.setImage_(image)
            button.setNeedsLayout_(True)
            button.setNeedsDisplay_(True)

        if Foundation.NSThread.isMainThread():
            _set_img()
        else:
            AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(_set_img)
