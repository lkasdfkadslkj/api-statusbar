"""tray.py - Claude / Gemini / ChatGPT Codex 사용량 트레이 앱 (macOS)

/usage 와 동일한 소스(Anthropic OAuth usage 엔드포인트)에서 계정 전체의
실제 5시간/주간 사용률을 가져와 macOS 메뉴바에 표시한다.
pystray 가 pyobjc(AppKit)를 통해 NSStatusItem 을 그린다.

실행:  python tray.py
빌드:  pyinstaller LLMUsage.spec
"""
from __future__ import annotations

import math
import logging
import subprocess
import threading
import time
from datetime import datetime
from typing import Any

import objc
import pystray

import config
import codex_api
import desktop_cache
import gemini_api
import gemini_cache
import models
import settings_window
import usage_api as api
from pill import fmt_pct, render_pill
from statusitem import WideIcon

SERVICES = ("claude", "gemini", "codex")
SERVICE_NAMES = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex"}
_fetch_guard = threading.Lock()
_fetch_context = threading.local()

_state: dict = {"status": None}   # models.Status (서비스별 하위 클래스)
_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()

# 서비스별 최신 상태 및 샘플 시각 독립 보관 (모델 전환 시 과거 캐시로 되돌아가는 현상 방지)
_service_status: dict[str, Any] = {service: None for service in SERVICES}
_service_sample_ts: dict[str, float] = {service: 0.0 for service in SERVICES}

# 데스크톱 캐시 우선, 오래됐을 때만 API 폴백.
# 폴백 주기 제한과 429 쿨다운은 모듈 전역으로 공유해 워커/수동 새로고침이
# 동시에 API 를 두들기지 않게 한다.
_last_fallback = 0.0
_retry_until = 0.0
_claude_error: str | None = None
_claude_error_ts = 0.0
# Gemini 연결 실패 시 점진적 백오프 및 자동 조회 간격 관리
_last_gemini_fetch = 0.0
_gemini_retry_until = 0.0
_gemini_backoff = 10.0
_gemini_error: str | None = None
_gemini_error_ts = 0.0
_STATUS_TYPES = {"claude": api.Status, "gemini": gemini_api.Status, "codex": codex_api.Status}

def _objc_pool():
    """백그라운드 스레드에서 AppKit/Core Graphics 를 쓰는 작업을 감싸는 autorelease pool.

    파이썬 threading 스레드에는 런루프가 없어 autorelease 된 Cocoa 객체가
    스레드가 끝날 때까지 해제되지 않는다. 앱 내내 도는 _worker 스레드에서는
    20초마다 그리는 아이콘 비트맵(CG Image)과 메뉴 객체가 그대로 쌓여
    하루 수백 MB씩 메모리가 늘었다. 한 번 갱신할 때마다 pool 을 비워 준다."""
    return objc.autorelease_pool()


def _theme_mode() -> str:
    """설정(config['theme']): 'auto' | 'light' | 'dark'."""
    theme = config.load().get("theme", "auto")
    return theme if theme in ("light", "dark") else "auto"


def _current_service() -> str:
    """설정(config['service']): 'claude' | 'gemini' | 'codex'."""
    svc = config.load().get("service", "claude")
    return svc if svc in SERVICES else "claude"


def _display_mode() -> str:
    """설정(config['menubar_display']): 'both' | 'session' | 'weekly'."""
    dm = config.load().get("menubar_display", "both")
    return dm if dm in ("both", "session", "weekly") else "both"


def _accept(status, sample_ts: float | None, service=None):
    """sample_ts 가 현재 서비스의 마지막 샘플보다 새 것일 때만 통과시킨다."""
    if status is None or sample_ts is None:
        return None
    service = service or getattr(_fetch_context, "service", None) or _current_service()
    # 워커 스레드와 메뉴(메인 스레드)가 함께 고치므로 비교와 기록을 한 번에 한다.
    with _lock:
        if sample_ts < _service_sample_ts.get(service, 0.0):
            return None
        _service_sample_ts[service] = sample_ts
        if status.ok:
            _service_status[service] = status
    return status


def _fetch_status():
    """선택된 서비스(Claude / Gemini / Codex)에 맞춰 사용량 상태 조회.
    refresh() 가 시작할 때 정한 서비스를 끝까지 쓴다(도중에 설정이 바뀌어도 섞이지 않게)."""
    service = getattr(_fetch_context, "service", None) or _current_service()
    if service == "codex":
        return _accept(codex_api.get_status(), time.time(), "codex")
    if service == "gemini":
        return _fetch_gemini()

    return _fetch_claude()


def _fetch_gemini(force=False):
    """수동/자동 Gemini 조회가 캐시, 오류, 백오프, 계정 전환을 함께 관리한다."""
    global _last_gemini_fetch, _gemini_retry_until, _gemini_backoff, _gemini_error, _gemini_error_ts
    now = time.time()
    cached = gemini_cache.load_cache()
    cached_ts = now - cached[1] if cached is not None else None
    with _lock:
        previous = _service_status.get("gemini")
    if cached is not None and (previous is None or cached_ts > _service_sample_ts.get("gemini", 0.0)):
        accepted = _accept(cached[0], cached_ts, "gemini")
        if accepted is not None and cached_ts > _gemini_error_ts:
            _gemini_error = None
        with _lock:
            previous = _service_status.get("gemini")

    poll = config.load().get("gemini_poll_seconds", 300)
    if not force:
        if now < _gemini_retry_until:
            if previous is not None:
                return previous
            if _gemini_error:
                return gemini_api.Status(
                    models.none_limit(), models.none_limit(),
                    ok=False, error=_gemini_error,
                )
            return None
        if previous is not None and now - _last_gemini_fetch < poll:
            return previous

    s = gemini_api.get_status()
    if s.ok:
        # 동일 계정에서 일시적으로 plan_tier만 늦게 온 경우 기존 플랜을 유지하되,
        # 계정이 바뀌었으면 이전 계정의 플랜을 절대 이어받지 않는다.
        if (
            s.plan is None
            and previous is not None
            and previous.plan
            and s.account
            and s.account == previous.account
        ):
            s.plan = previous.plan
        _last_gemini_fetch = now
        _gemini_error = None
        _gemini_retry_until = 0.0
        _gemini_backoff = 10.0  # 성공 시 백오프 초기화
        gemini_cache.save_cache(s)
        return _accept(s, now, "gemini")

    _gemini_error = s.error or "사용량 조회 실패"
    _gemini_error_ts = time.time()
    # 실패 시 점진적 백오프 (10s -> 20s -> 40s -> 80s -> 120s)
    _gemini_retry_until = _gemini_error_ts + _gemini_backoff
    _gemini_backoff = min(_gemini_backoff * 2, 120.0)
    # 마지막 성공값은 유지하되 오류와 데이터 시각을 별도로 표시한다.
    # 실패 시각으로 샘플 시각을 덮어쓰지 않아야 뒤늦게 도착한 캐시가 거부되지 않는다.
    return previous if previous is not None else s


def _fetch_claude(force=False):
    """수동/자동 조회가 캐시, 오류, 재시도 시각을 함께 관리한다."""
    global _last_fallback, _retry_until, _claude_error, _claude_error_ts
    now = time.time()
    cached = desktop_cache.read_latest()
    cached_ts = now - cached[1] if cached is not None else None
    accepted = _accept(cached[0], cached_ts, "claude") if cached else None
    if accepted is not None and cached_ts > _claude_error_ts:
        _claude_error = None
    with _lock:
        previous = _service_status.get("claude")

    fresh_after = MANUAL_FRESH_AFTER if force else desktop_cache.STALE_AFTER
    if cached is not None and cached[1] < fresh_after:
        return previous

    poll = config.load().get("poll_seconds", 900)
    if now < _retry_until or (not force and now - _last_fallback < poll):
        return previous

    _last_fallback = now
    s = api.get_status()
    if s.ok:
        _claude_error = None
        _retry_until = 0.0
        return _accept(s, now, "claude")
    _claude_error = s.error or "사용량 조회 실패"
    _claude_error_ts = time.time()
    if s.retry_after:
        _retry_until = _claude_error_ts + s.retry_after
    # 마지막 성공값은 유지하되 오류와 데이터 시각을 별도로 표시한다.
    # 실패 시각으로 샘플 시각을 덮어쓰면 뒤늦게 도착한 캐시가 거부된다.
    return previous if previous is not None else s


def _apply_status(icon: pystray.Icon | None, s) -> None:
    service = _current_service()
    if getattr(_fetch_context, "service", service) != service:
        return
    expected_type = _STATUS_TYPES.get(service)
    if s is not None and expected_type is not None and not isinstance(s, expected_type):
        return
    with _lock:
        prev_s = _service_status.get(service)
        # 실패(not s.ok) 시 이전의 유효한(ok) 상태가 이미 있다면 화면을 비우지 않고 수치 유지
        if (s is None or not s.ok) and (prev_s is not None and prev_s.ok):
            icon_status = prev_s
            _state["status"] = s if s is not None else prev_s
        else:
            icon_status = s
            _state["status"] = s
            if s and s.ok:
                _service_status[service] = s

    if icon is None:
        return
    mode = _theme_mode()
    disp = _display_mode()
    if icon_status and icon_status.ok:
        pcts = (icon_status.session.percent, icon_status.weekly.percent)
    else:
        pcts = (None, None)
    # 표시할 값이 그대로면 아이콘을 다시 그리지 않는다(20초마다 비트맵·NSImage 를
    # 새로 만들 이유가 없다). render_pill 은 이 인자들만으로 결과가 정해진다.
    pill_key = (*pcts, mode, service, disp)
    if getattr(icon, "_pill_key", None) != pill_key:
        icon.icon = render_pill(*pcts, mode, service, disp)
        icon._pill_key = pill_key
    icon.title = _tooltip()
    icon.update_menu()
    logging.info("%s | %s", SERVICE_NAMES[service], icon.title.replace("\n", " | "))


def refresh(icon: pystray.Icon | None = None):
    with _fetch_guard:
        service = _current_service()
        _fetch_context.service = service
        try:
            s = _fetch_status()
            if s is not None and service == _current_service():
                _apply_status(icon, s)
        finally:
            del _fetch_context.service


def _reset_text(limit: models.Limit, service: str) -> str | None:
    """한도의 리셋까지 남은 시간 문구. 표시 형식은 서비스마다 다르다."""
    if service == "codex":
        return models.format_reset_compact(limit.resets_at)
    if limit.resets_at is not None:
        return models.format_reset_delta(limit.resets_at)
    return limit.reset_str   # 리셋 시각을 모를 때 캐시에 남아 있던 문구


def _format_age(age: float) -> str:
    minutes = int(max(0, age) // 60)
    if minutes < 60:
        return f"{minutes}분 전"
    hours, rem_minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}시간 {rem_minutes}분 전" if rem_minutes else f"{hours}시간 전"
    days, rem_hours = divmod(hours, 24)
    return f"{days}일 {rem_hours}시간 전" if rem_hours else f"{days}일 전"


def _format_retry_wait(remaining: float) -> str:
    if remaining >= 60:
        return f"{math.ceil(remaining / 60)}분 후 재시도"
    return f"{math.ceil(remaining)}초 후 재시도"


def _tooltip() -> str:
    with _lock:
        s = _state["status"]
    service = _current_service()
    name = SERVICE_NAMES[service]
    if s is None:
        return f"{name} 사용량 (로딩중…)"
    if not s.ok:
        if service in ("claude", "gemini"):
            return f"{name} 사용량\n오류: {s.error}\n{_mi_update(None)}"
        return f"{name} 사용량\n오류: {s.error}"

    if service == "gemini":
        rs = _reset_text(s.session, s.SERVICE)
        rw = _reset_text(s.weekly, s.SERVICE)
        r5 = f" (리셋: {rs})" if rs else ""
        r7 = f" (리셋: {rw})" if rw else ""
        return (
            f"{name} 사용량\n"
            f"5시간:  {fmt_pct(s.session.percent)}{r5}\n"
            f"주간:   {fmt_pct(s.weekly.percent)}{r7}\n"
            f"Gemini 플랜: {s.plan or '확인 불가'}\n"
            f"{_mi_update(None)}"
        )

    if service == "codex":
        rs = _reset_text(s.session, s.SERVICE)
        rw = _reset_text(s.weekly, s.SERVICE)
        r5 = f" (리셋: {rs})" if rs else ""
        rw = f" (리셋: {rw})" if rw else ""
        return (
            f"{name} 사용량\n"
            f"5시간:  {fmt_pct(s.session.percent)}{r5}\n"
            f"주간:   {fmt_pct(s.weekly.percent)}{rw}"
        )

    rs = _reset_text(s.session, s.SERVICE)
    rw = _reset_text(s.weekly, s.SERVICE)
    r5 = f" (리셋: {rs})" if rs else ""
    r7 = f" (리셋: {rw})" if rw else ""
    return (
        "Claude 사용량\n"
        f"5시간:  {fmt_pct(s.session.percent)}{r5}\n"
        f"주간:   {fmt_pct(s.weekly.percent)}{r7}\n"
        f"Claude 플랜: {s.plan or '확인 불가'}\n"
        f"{_mi_update(None)}"
    )


# ---- 메뉴 (동적 텍스트) ----
def _mi_update(_):
    service = _current_service()
    if service == "gemini":
        ts = _service_sample_ts.get("gemini", 0.0)
        stale_after = gemini_cache.STALE_AFTER
        error = _gemini_error
        retry_until = _gemini_retry_until
    else:
        ts = _service_sample_ts.get("claude", 0.0)
        stale_after = desktop_cache.STALE_AFTER
        error = _claude_error
        retry_until = _retry_until
    now = time.time()
    if ts:
        age = max(0, now - ts)
        stamp = datetime.fromtimestamp(ts).astimezone().strftime("%m/%d %H:%M")
        text = f"마지막 갱신: {stamp} · {_format_age(age)}"
        if age >= stale_after:
            text += " · 오래된 값"
    else:
        text = "사용량 갱신 대기 중"
    if error:
        text += f" · 조회 실패: {error}"
    if now < retry_until:
        text += f" · {_format_retry_wait(retry_until - now)}"
    return text


def _mi_session(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "5시간: -"
    rs = _reset_text(s.session, s.SERVICE)
    r = f" ({rs})" if rs else ""
    return f"5시간 제한: {fmt_pct(s.session.percent)}{r}"


def _mi_weekly(_):
    with _lock:
        s = _state["status"]
    if not s or not s.ok:
        return "주간: -"
    rw = _reset_text(s.weekly, s.SERVICE)
    r = f" ({rw})" if rw else ""
    return f"주간·전체: {fmt_pct(s.weekly.percent)}{r}"


def _mi_plan(_):
    with _lock:
        s = _state["status"]
    service = _current_service()
    if service == "codex":
        return f"ChatGPT 플랜: {s.plan.title() or '확인 불가'}" if s and s.ok else "Codex · 로그인 상태 확인"
    if service == "gemini":
        return f"Gemini 플랜: {s.plan or '확인 불가'}" if s and s.ok else "Gemini 플랜: 확인 불가"
    if not s or not s.ok:
        return "Claude 플랜: 확인 불가"
    return f"Claude 플랜: {s.plan or '확인 불가'}"


def _open_config(icon, item):
    subprocess.Popen(["open", str(config.ensure_file())])


def _on_settings_saved(icon: pystray.Icon | None):
    with _lock:
        status = _state["status"]
    _apply_status(icon, status)
    _wake.set()


def _open_settings(icon, item):
    settings_window.show_settings(
        on_saved=lambda: _on_settings_saved(icon),
        on_open_json=lambda: _open_config(icon, None),
    )


MANUAL_FRESH_AFTER = 120  # 수동 새로고침에서 "캐시가 신선하다"고 볼 기준(초)


def _refresh_now_impl(icon):
    """수동 새로고침."""
    service = _current_service()
    if service == "codex":
        s = codex_api.get_status(force=True)
        _accept(s, time.time(), "codex")
        if _current_service() == "codex":
            _apply_status(icon, s)
        return
    if service == "gemini":
        _apply_status(icon, _fetch_gemini(force=True))
        return

    _apply_status(icon, _fetch_claude(force=True))


def _refresh_now(icon):
    with _fetch_guard, _objc_pool():
        _fetch_context.service = _current_service()
        try:
            _refresh_now_impl(icon)
        finally:
            del _fetch_context.service


def _do_refresh(icon, item):
    threading.Thread(target=_refresh_now, args=(icon,), daemon=True).start()


def _set_service(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["service"] = name
        config.save(cfg)
        global _gemini_retry_until, _gemini_backoff
        _gemini_retry_until = 0.0
        _gemini_backoff = 10.0
        # 1순위: 메모리에 이미 보관 중인 해당 서비스의 최신 상태가 있으면 즉시 렌더링 (과거 캐시 점프 완전 방지)
        with _lock:
            mem_s = _service_status.get(name)
        if mem_s is not None and mem_s.ok:
            _apply_status(icon, mem_s)
        else:
            # 2순위: 최초 실행 등 메모리에 없으면 디스크 캐시 읽기
            _apply_status(icon, None)
            if name == "gemini":
                cached = gemini_cache.load_cache()
                if cached is not None:
                    with _lock:
                        _service_sample_ts["gemini"] = time.time() - cached[1]
                        _service_status["gemini"] = cached[0]
                    _apply_status(icon, cached[0])
            elif name == "claude":
                cached = desktop_cache.read_latest()
                if cached is not None:
                    with _lock:
                        _service_sample_ts["claude"] = time.time() - cached[1]
                        _service_status["claude"] = cached[0]
                    _apply_status(icon, cached[0])
        icon.update_menu()
        # 백그라운드 스레드에서 실시간 최신값 조회 (UI 프리징 완전 방지)
        threading.Thread(target=_refresh_now, args=(icon,), daemon=True).start()
    return handler


def _service_checked(name: str):
    def checked(item):
        return config.load().get("service", "claude") == name
    return checked


def _set_theme(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["theme"] = name
        config.save(cfg)
        with _lock:
            status = _state["status"]
        _apply_status(icon, status)  # 네트워크 조회 없이 테마 즉시 반영
        icon.update_menu()     # 체크 표시 즉시 반영
    return handler


def _theme_checked(name: str):
    def checked(item):
        return config.load().get("theme", "auto") == name
    return checked


def _quit(icon, item):
    _stop.set()
    _wake.set()
    icon.stop()


def _worker(icon: pystray.Icon):
    icon.visible = True
    # 앱을 막 켰을 때는 수동 새로고침과 동일한 기준으로 한 번 강제 확인한다.
    # passive 루프의 60분 기준(STALE_AFTER)을 그대로 쓰면, 직전에 수동
    # 새로고침으로 본 실시간 값(디스크에 저장 안 됨)은 재시작과 함께 사라지고
    # 데스크톱 캐시 파일의 예전 값이 다시 뜨는 것처럼 보인다.
    _refresh_now(icon)
    while not _stop.is_set():
        # 데스크톱 캐시 확인은 잦아도 공짜(파일 읽기)다. API 폴백 주기 제한은
        # _fetch_status() 안에서 poll_seconds 로 이미 따로 걸려 있다.
        check = config.load().get("desktop_cache_check", 20)
        _wake.wait(check)
        _wake.clear()
        if _stop.is_set():
            return
        with _objc_pool():
            refresh(icon)


def _toggle_service(icon):
    current = _current_service()
    next_svc = SERVICES[(SERVICES.index(current) + 1) % len(SERVICES)]
    _set_service(next_svc)(icon, None)


def main():
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description="AI 구독 사용량 메뉴바")
    parser.add_argument("--service", choices=SERVICES)
    args = parser.parse_args()
    config.ensure_file()
    if args.service:
        cfg = config.load()
        cfg["service"] = args.service
        config.save(cfg)
    model_menu = pystray.Menu(
        pystray.MenuItem("Claude", _set_service("claude"),
                         checked=_service_checked("claude"), radio=True),
        pystray.MenuItem("Gemini", _set_service("gemini"),
                         checked=_service_checked("gemini"), radio=True),
        pystray.MenuItem("Codex", _set_service("codex"),
                         checked=_service_checked("codex"), radio=True),
    )
    theme_menu = pystray.Menu(
        pystray.MenuItem("자동(시스템 설정 따름)", _set_theme("auto"),
                         checked=_theme_checked("auto"), radio=True),
        pystray.MenuItem("라이트", _set_theme("light"),
                         checked=_theme_checked("light"), radio=True),
        pystray.MenuItem("다크", _set_theme("dark"),
                         checked=_theme_checked("dark"), radio=True),
    )
    menu = pystray.Menu(
        # 순수 정보 표시용 줄이라 클릭 액션은 없지만(action=None → no-op),
        # enabled=False 로 두면 macOS 가 비활성(회색) 스타일로 그려서 일부러
        # enabled=True 로 흰 글씨를 유지한다.
        pystray.MenuItem(_mi_session, None, enabled=True),
        pystray.MenuItem(_mi_weekly, None, enabled=True),
        pystray.MenuItem(_mi_plan, None, enabled=True),
        pystray.MenuItem(_mi_update, None, enabled=True,
                         visible=lambda item: _current_service() in ("claude", "gemini")),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("모델 선택", model_menu),
        pystray.MenuItem("테마", theme_menu),
        pystray.MenuItem("지금 새로고침", _do_refresh),
        pystray.MenuItem("설정…", _open_settings),
        pystray.MenuItem("종료", _quit),
    )
    icon = WideIcon(
        "api_statusbar",
        icon=render_pill(None, None, _theme_mode(), _current_service(), _display_mode()),
        title=f"{SERVICE_NAMES[_current_service()]} 사용량 (로딩중…)",
        menu=menu,
        on_double_click=_toggle_service,
    )
    threading.Thread(target=_worker, args=(icon,), daemon=True).start()
    icon.run()


if __name__ == "__main__":
    main()
