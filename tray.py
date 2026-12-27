"""tray.py - Claude / Gemini / ChatGPT Codex 사용량 트레이 앱 (macOS)

/usage 와 동일한 소스(Anthropic OAuth usage 엔드포인트)에서 계정 전체의
실제 5시간/주간 사용률을 가져와 macOS 메뉴바에 표시한다.
pystray 가 pyobjc(AppKit)를 통해 NSStatusItem 을 그린다.

실행:  python tray.py
빌드:  pyinstaller LLMUsage.spec
"""
from __future__ import annotations

import logging
import math
import subprocess
import threading
import time
from datetime import datetime
from typing import Any, Sequence

import objc
import pystray

import codex_api
import config
import desktop_cache
import gemini_api
import gemini_cache
import models
import settings_window
import usage_api as api
from pill import fmt_pct, render_pill, render_pills
from statusitem import WideIcon, _run_on_main, build_checkbox_submenu

SERVICES = ("claude", "gemini", "codex")
SERVICE_NAMES = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex"}
_fetch_guard = threading.Lock()
_fetch_context = threading.local()

_state: dict = {"status": None}   # 대표 서비스(models.Status, 하위 호환)
_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()

# 서비스별 최신 성공 상태, 화면 표시 상태(오류 포함), 샘플 시각 독립 보관
_service_status: dict[str, Any] = {service: None for service in SERVICES}
_service_display_status: dict[str, Any] = {service: None for service in SERVICES}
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
    """설정(config['service']): 대표 서비스('claude' | 'gemini' | 'codex')."""
    svc = config.load().get("service", "claude")
    return svc if svc in SERVICES else "claude"


def _selected_services() -> list[str]:
    """메뉴바에 표시할 선택된 서비스 목록(고정 순서: Claude -> Gemini -> Codex, 최소 1개)."""
    cfg = config.load()
    current = _current_service()
    raw = cfg.get("services")
    if isinstance(raw, (list, tuple)):
        picked = [s for s in SERVICES if s in raw]
        if picked and current in picked:
            return picked
    return [current]


def _display_mode() -> str:
    """설정(config['menubar_display']): 'both' | 'session' | 'weekly'."""
    dm = config.load().get("menubar_display", "both")
    return dm if dm in ("both", "session", "weekly") else "both"


def _accept(status, sample_ts: float | None, service=None):
    """sample_ts 가 해당 서비스의 마지막 샘플보다 새 것일 때만 통과시킨다."""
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


def _fetch_status(service: str | None = None):
    """지정된 서비스(Claude / Gemini / Codex)의 사용량 상태 조회.
    refresh() 가 시작할 때 정한 서비스를 끝까지 쓴다(도중에 설정이 바뀌어도 섞이지 않게)."""
    service = service or getattr(_fetch_context, "service", None) or _current_service()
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


def _get_service_status(service: str):
    """툴팁/드롭다운 메뉴에 표시할 해당 서비스의 최신 상태(성공 또는 오류)."""
    expected = _STATUS_TYPES.get(service)
    current = _current_service()
    with _lock:
        if service == current and _state["status"] is not None:
            st = _state["status"]
            if expected is None or isinstance(st, expected):
                return st
        st = _service_display_status.get(service)
        if st is not None and (expected is None or isinstance(st, expected)):
            return st
        return _service_status.get(service)


def _get_icon_status(service: str):
    """메뉴바 필 아이콘에 표시할 유효(ok) 상태. 실패 시 직전 성공 수치를 유지한다."""
    expected = _STATUS_TYPES.get(service)
    current = _current_service()
    with _lock:
        prev_ok = _service_status.get(service)
        if prev_ok is not None and prev_ok.ok:
            return prev_ok
        st = _service_display_status.get(service)
        if st is not None and st.ok and (expected is None or isinstance(st, expected)):
            return st
        if service == current and _state["status"] is not None:
            st = _state["status"]
            if st.ok and (expected is None or isinstance(st, expected)):
                return st
        return None


def _render_icon(icon: pystray.Icon | None) -> None:
    if icon is None:
        return

    def _apply() -> None:
        services = _selected_services()
        mode = _theme_mode()
        disp = _display_mode()
        items = []
        for svc in services:
            st = _get_icon_status(svc)
            if st and st.ok:
                items.append((svc, st.session.percent, st.weekly.percent))
            else:
                items.append((svc, None, None))
        # 표시할 값이 그대로면 아이콘을 다시 그리지 않는다(20초마다 비트맵·NSImage 를
        # 새로 만들 이유가 없다). render_pills 는 이 인자들만으로 결과가 정해진다.
        pill_key = (tuple(items), mode, disp)
        if getattr(icon, "_pill_key", None) != pill_key:
            icon.icon = render_pills(items, mode, disp)
            icon._pill_key = pill_key
        icon.title = _tooltip()
        icon.update_menu()

    _run_on_main(_apply)


def _apply_status(icon: pystray.Icon | None, s, service: str | None = None) -> None:
    active_services = _selected_services()
    current = _current_service()
    svc = service or getattr(_fetch_context, "service", None) or current
    if svc not in active_services:
        return
    expected_type = _STATUS_TYPES.get(svc)
    if s is not None and expected_type is not None and not isinstance(s, expected_type):
        return
    with _lock:
        prev_s = _service_status.get(svc)
        # 실패(not s.ok) 시 이전의 유효한(ok) 상태가 이미 있다면 화면을 비우지 않고 수치 유지
        if (s is None or not s.ok) and (prev_s is not None and prev_s.ok):
            display_s = s if s is not None else prev_s
        else:
            display_s = s
            if s and s.ok:
                _service_status[svc] = s
        _service_display_status[svc] = display_s
        if svc == current:
            _state["status"] = display_s

    if icon is None:
        return
    _render_icon(icon)
    logging.info("%s | %s", SERVICE_NAMES[svc], _tooltip().replace("\n", " | "))


def refresh(icon: pystray.Icon | None = None):
    with _fetch_guard:
        for service in list(_selected_services()):
            if service not in _selected_services():
                continue
            _fetch_context.service = service
            try:
                s = _fetch_status(service)
                if s is not None and service in _selected_services():
                    _apply_status(icon, s, service)
            finally:
                if hasattr(_fetch_context, "service"):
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


def _update_text(service: str) -> str:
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


def _tooltip_for(service: str) -> str:
    s = _get_service_status(service)
    name = SERVICE_NAMES[service]
    if s is None:
        return f"{name} 사용량 (로딩중…)"
    if not s.ok:
        if service in ("claude", "gemini"):
            return f"{name} 사용량\n오류: {s.error}\n{_update_text(service)}"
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
            f"{_update_text(service)}"
        )

    if service == "codex":
        rs = _reset_text(s.session, s.SERVICE)
        rw = _reset_text(s.weekly, s.SERVICE)
        r5 = f" (리셋: {rs})" if rs else ""
        r7 = f" (리셋: {rw})" if rw else ""
        return (
            f"{name} 사용량\n"
            f"5시간:  {fmt_pct(s.session.percent)}{r5}\n"
            f"주간:   {fmt_pct(s.weekly.percent)}{r7}"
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
        f"{_update_text(service)}"
    )


def _tooltip() -> str:
    services = _selected_services()
    return "\n\n".join(_tooltip_for(svc) for svc in services)


# ---- 메뉴 (동적 텍스트) ----
def _session_text(service: str) -> str:
    s = _get_service_status(service)
    if not s or not s.ok:
        return "5시간: -"
    rs = _reset_text(s.session, s.SERVICE)
    r = f" ({rs})" if rs else ""
    return f"5시간 제한: {fmt_pct(s.session.percent)}{r}"


def _weekly_text(service: str) -> str:
    s = _get_service_status(service)
    if not s or not s.ok:
        return "주간: -"
    rw = _reset_text(s.weekly, s.SERVICE)
    r = f" ({rw})" if rw else ""
    return f"주간·전체: {fmt_pct(s.weekly.percent)}{r}"


def _plan_text(service: str) -> str:
    s = _get_service_status(service)
    if service == "codex":
        return f"ChatGPT 플랜: {s.plan.title() or '확인 불가'}" if s and s.ok else "Codex · 로그인 상태 확인"
    if service == "gemini":
        return f"Gemini 플랜: {s.plan or '확인 불가'}" if s and s.ok else "Gemini 플랜: 확인 불가"
    if not s or not s.ok:
        return "Claude 플랜: 확인 불가"
    return f"Claude 플랜: {s.plan or '확인 불가'}"


def _header_text(service: str) -> str:
    """복수 선택 시 드롭다운 메뉴의 모델별 섹션 제목."""
    s = _get_service_status(service)
    name = SERVICE_NAMES[service]
    if s and s.ok and s.plan:
        plan = s.plan.title() if service == "codex" else s.plan
        return f"{name} · {plan}"
    return name


def _mi_update(_):
    return _update_text(_current_service())


def _mi_session(_):
    return _session_text(_current_service())


def _mi_weekly(_):
    return _weekly_text(_current_service())


def _mi_plan(_):
    return _plan_text(_current_service())


def _open_config(icon, item):
    subprocess.Popen(["open", str(config.ensure_file())])


def _on_settings_saved(icon: pystray.Icon | None):
    _render_icon(icon)
    _wake.set()


def _open_settings(icon, item):
    settings_window.show_settings(
        on_saved=lambda: _on_settings_saved(icon),
        on_open_json=lambda: _open_config(icon, None),
    )


MANUAL_FRESH_AFTER = 120  # 수동 새로고침에서 "캐시가 신선하다"고 볼 기준(초)


def _refresh_now_impl(icon, services: Sequence[str] | None = None):
    """수동 새로고침."""
    targets = list(services) if services is not None else list(_selected_services())
    for service in targets:
        if service not in _selected_services():
            continue
        _fetch_context.service = service
        try:
            if service == "codex":
                s = codex_api.get_status(force=True)
                _accept(s, time.time(), "codex")
                if "codex" in _selected_services():
                    _apply_status(icon, s, "codex")
            elif service == "gemini":
                _apply_status(icon, _fetch_gemini(force=True), "gemini")
            else:
                _apply_status(icon, _fetch_claude(force=True), "claude")
        finally:
            if hasattr(_fetch_context, "service"):
                del _fetch_context.service


def _refresh_now(icon, services: Sequence[str] | None = None):
    with _fetch_guard, _objc_pool():
        _refresh_now_impl(icon, services)


def _do_refresh(icon, item):
    threading.Thread(target=_refresh_now, args=(icon,), daemon=True).start()


def _prime_service_cache(service: str) -> None:
    """메모리에 값이 없을 때 로컬 디스크 캐시에서 즉시 초기값을 읽어온다."""
    current = _current_service()
    with _lock:
        mem_s = _service_status.get(service)
    if mem_s is not None and mem_s.ok:
        with _lock:
            if _service_display_status.get(service) is None:
                _service_display_status[service] = mem_s
            if service == current:
                _state["status"] = mem_s
        return

    cached = None
    if service == "gemini":
        cached = gemini_cache.load_cache()
    elif service == "claude":
        cached = desktop_cache.read_latest()

    if cached is not None:
        with _lock:
            _service_sample_ts[service] = time.time() - cached[1]
            _service_status[service] = cached[0]
            _service_display_status[service] = cached[0]
            if service == current:
                _state["status"] = cached[0]
    else:
        with _lock:
            if service == current:
                _state["status"] = _service_display_status.get(service)


def _set_service_enabled(name: str, enabled: bool, icon: pystray.Icon | None = None) -> list[str]:
    """복수 선택 체크박스 토글: 선택 상태를 갱신하고 최소 1개 선택을 보장한다."""
    cfg = config.load()
    selected = list(_selected_services())
    if enabled:
        if name not in selected:
            selected.append(name)
    else:
        if name in selected and len(selected) > 1:
            selected.remove(name)
        else:
            return selected

    ordered = [s for s in SERVICES if s in selected]
    cfg["services"] = ordered
    cfg["service"] = ordered[0]
    config.save(cfg)

    with _lock:
        primary = ordered[0]
        _state["status"] = _service_display_status.get(primary) or _service_status.get(primary)

    if enabled:
        if name == "gemini":
            global _gemini_retry_until, _gemini_backoff
            _gemini_retry_until = 0.0
            _gemini_backoff = 10.0
        _prime_service_cache(name)

    _render_icon(icon)

    if enabled and icon is not None:
        threading.Thread(target=_refresh_now, args=(icon, [name]), daemon=True).start()
    return ordered


def _set_service(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["service"] = name
        cfg["services"] = [name]
        config.save(cfg)
        global _gemini_retry_until, _gemini_backoff
        _gemini_retry_until = 0.0
        _gemini_backoff = 10.0
        _prime_service_cache(name)
        _render_icon(icon)
        # 백그라운드 스레드에서 실시간 최신값 조회 (UI 프리징 완전 방지)
        threading.Thread(target=_refresh_now, args=(icon, [name]), daemon=True).start()
    return handler


def _toggle_service_handler(name: str):
    def handler(icon, item):
        _set_service_enabled(name, name not in _selected_services(), icon)
    return handler


def _service_checked(name: str):
    def checked(item):
        return name in _selected_services()
    return checked


def _set_theme(name: str):
    def handler(icon, item):
        cfg = config.load()
        cfg["theme"] = name
        config.save(cfg)
        _render_icon(icon)     # 네트워크 조회 없이 테마 즉시 반영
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
    with _objc_pool():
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
    selected = _selected_services()
    if len(selected) > 1:
        # 복수 선택 상태에서는 더블클릭 시 선택 구성을 깨지 않고 새로고침을 수행한다.
        _do_refresh(icon, None)
        return
    current = selected[0]
    next_svc = SERVICES[(SERVICES.index(current) + 1) % len(SERVICES)]
    _set_service(next_svc)(icon, None)


def _build_menu_items(model_menu: pystray.Menu, theme_menu: pystray.Menu):
    """현재 선택된 모델 수(단일/복수)에 맞춰 드롭다운 메뉴 항목을 구성한다."""
    services = _selected_services()
    items = []
    if len(services) == 1:
        svc = services[0]
        items.append(pystray.MenuItem(_session_text(svc), None, enabled=True))
        items.append(pystray.MenuItem(_weekly_text(svc), None, enabled=True))
        items.append(pystray.MenuItem(_plan_text(svc), None, enabled=True))
        if svc in ("claude", "gemini"):
            items.append(pystray.MenuItem(_update_text(svc), None, enabled=True))
    else:
        for idx, svc in enumerate(services):
            if idx > 0:
                items.append(pystray.Menu.SEPARATOR)
            items.append(pystray.MenuItem(_header_text(svc), None, enabled=True, default=True))
            items.append(pystray.MenuItem(_session_text(svc), None, enabled=True))
            items.append(pystray.MenuItem(_weekly_text(svc), None, enabled=True))
            if svc in ("claude", "gemini"):
                items.append(pystray.MenuItem(_update_text(svc), None, enabled=True))
            elif svc == "codex":
                st = _get_service_status("codex")
                if not st or not st.ok:
                    err_line = f"오류: {st.error}" if st and st.error else _plan_text("codex")
                    items.append(pystray.MenuItem(err_line, None, enabled=True))

    items.extend([
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("모델 선택", model_menu),
        pystray.MenuItem("테마", theme_menu),
        pystray.MenuItem("지금 새로고침", _do_refresh),
        pystray.MenuItem("설정…", _open_settings),
        pystray.MenuItem("종료", _quit),
    ])
    return items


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
        cfg["services"] = [args.service]
        config.save(cfg)

    for svc in _selected_services():
        _prime_service_cache(svc)

    # 폴백용 pystray 서브메뉴(실제 macOS 메뉴에서는 아래 custom_submenus 의
    # 체크박스 서브메뉴가 사용되어 클릭해도 메뉴가 닫히지 않는다).
    model_menu = pystray.Menu(
        *(
            pystray.MenuItem(
                SERVICE_NAMES[svc],
                _toggle_service_handler(svc),
                checked=_service_checked(svc),
            )
            for svc in SERVICES
        )
    )
    theme_menu = pystray.Menu(
        pystray.MenuItem("자동(시스템 설정 따름)", _set_theme("auto"),
                         checked=_theme_checked("auto"), radio=True),
        pystray.MenuItem("라이트", _set_theme("light"),
                         checked=_theme_checked("light"), radio=True),
        pystray.MenuItem("다크", _set_theme("dark"),
                         checked=_theme_checked("dark"), radio=True),
    )
    menu = pystray.Menu(lambda: _build_menu_items(model_menu, theme_menu))

    icon_holder: dict[str, WideIcon | None] = {"icon": None}

    def _build_model_submenu():
        options = [(svc, SERVICE_NAMES[svc]) for svc in SERVICES]
        return build_checkbox_submenu(
            options,
            _selected_services(),
            lambda svc, checked: _set_service_enabled(svc, checked, icon_holder["icon"]),
        )

    initial_items = []
    for svc in _selected_services():
        st = _get_icon_status(svc)
        if st and st.ok:
            initial_items.append((svc, st.session.percent, st.weekly.percent))
        else:
            initial_items.append((svc, None, None))

    icon = WideIcon(
        "api_statusbar",
        icon=render_pills(initial_items, _theme_mode(), _display_mode()),
        title=_tooltip(),
        menu=menu,
        on_double_click=_toggle_service,
        custom_submenus={"모델 선택": _build_model_submenu},
    )
    icon_holder["icon"] = icon
    threading.Thread(target=_worker, args=(icon,), daemon=True).start()
    icon.run()


if __name__ == "__main__":
    main()
