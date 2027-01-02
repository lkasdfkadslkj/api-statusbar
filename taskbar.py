"""taskbar.py - Claude / Gemini / Codex 사용량 Windows 작업표시줄 오버레이 앱.

Win32 WS_EX_LAYERED + UpdateLayeredWindow 픽셀 알파 투명 오버레이 위에
Pillow 2x 슈퍼샘플링으로 막대바/컴팩트 타일을 렌더링하고,
작업표시줄 상단 플라이아웃 팝업·호버 툴팁·통합 설정 GUI·전체화면 자동 숨김을 제공한다.

실행:  python taskbar.py [--service claude|gemini|codex] [--dev]
빌드:  pyinstaller LLMUsage.spec
"""
from __future__ import annotations

import argparse
import ctypes
import logging
import math
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

import codex_api
import config
import desktop_cache
import gemini_api
import gemini_cache
import models
import taskbar_placement
import taskbar_render
import token_store
import usage_api as api
import win_theme

SERVICES = config.SERVICES
SERVICE_NAMES = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex"}
_STATUS_TYPES = {
    "claude": api.Status,
    "gemini": gemini_api.Status,
    "codex": codex_api.Status,
}
ERROR_ALREADY_EXISTS = 183


def _reset_text(limit: models.Limit, service: str) -> str | None:
    if service == "codex":
        return models.format_reset_compact(limit.resets_at)
    if limit.resets_at is not None:
        return models.format_reset_delta(limit.resets_at)
    return limit.reset_str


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
    return f"{max(1, math.ceil(remaining))}초 후 재시도"


class UsageController:
    """GUI 프레임워크와 독립된 서비스 상태·조회·포맷 오케스트레이터.

    단위 테스트에서 Win32 창 없이 Claude/Gemini/Codex 갱신, 429 쿨다운,
    계정 전환, 복수 선택, 툴팁/플라이아웃 문구를 직접 검증할 수 있다.
    """

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self._on_change = on_change
        self._lock = threading.Lock()
        self._service_locks = {svc: threading.Lock() for svc in SERVICES}
        self._manual_refresh_lock = threading.Lock()
        self._claude_refresh_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()

        self._service_status: dict[str, Any] = {svc: None for svc in SERVICES}
        self._service_display_status: dict[str, Any] = {svc: None for svc in SERVICES}
        self._service_sample_ts: dict[str, float] = {svc: 0.0 for svc in SERVICES}

        self._last_fallback = 0.0
        self._retry_until = 0.0
        self._claude_error: str | None = None
        self._claude_error_ts = 0.0

        self._last_gemini_fetch = 0.0
        self._gemini_retry_until = 0.0
        self._gemini_backoff = 10.0
        self._gemini_error: str | None = None
        self._gemini_error_ts = 0.0

        self._flash_text: str | None = None
        self._flash_until = 0.0

    def _notify(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change()
            except Exception:
                pass

    def cfg(self) -> dict:
        return config.load()

    def current_service(self) -> str:
        svc = self.cfg().get("service", "claude")
        return svc if svc in SERVICES else "claude"

    def selected_services(self) -> list[str]:
        cfg = self.cfg()
        return config.normalize_services(cfg.get("services"), cfg.get("service", "claude"))

    def set_flash(self, text: str | None, secs: float = 4.0) -> None:
        with self._lock:
            self._flash_text = text
            self._flash_until = (time.time() + secs) if text else 0.0
        self._notify()

    def current_flash(self) -> str | None:
        with self._lock:
            if self._flash_text and time.time() < self._flash_until:
                return self._flash_text
            return None

    def accept(self, status, sample_ts: float | None, service: str) -> Any:
        """해당 서비스의 타입·성공 여부·단조 증가 타임스탬프를 검증한 뒤 통과시킨다.

        실패(status.ok=False) 상태는 샘플 시각을 덮어쓰지 않아야 오래된 값 판정과
        뒤늦게 도착한 정상 캐시 반영이 깨지지 않는다.
        """
        if status is None or sample_ts is None or not status.ok:
            return None
        expected = _STATUS_TYPES.get(service)
        if expected is not None and not isinstance(status, expected):
            return None
        with self._lock:
            if sample_ts < self._service_sample_ts.get(service, 0.0):
                return None
            self._service_sample_ts[service] = sample_ts
            self._service_status[service] = status
        return status

    def apply_status(self, status, service: str) -> None:
        """조회 결과를 표시 상태에 반영한다. 타 서비스/비활성 서비스 응답은 무시."""
        if service not in self.selected_services():
            return
        expected = _STATUS_TYPES.get(service)
        if status is not None and expected is not None and not isinstance(status, expected):
            return
        with self._lock:
            prev_ok = self._service_status.get(service)
            if status is not None and status.ok:
                self._service_status[service] = status
                self._service_display_status[service] = status
            elif prev_ok is not None and prev_ok.ok:
                # 실패 시 마지막 성공 수치는 유지하고 오류 정보만 display_status/오류 필드에 기록
                self._service_display_status[service] = status if status is not None else prev_ok
            else:
                self._service_display_status[service] = status
        self._notify()

    def get_service_status(self, service: str):
        """툴팁/플라이아웃에 표시할 최신 상태(성공 또는 오류)."""
        expected = _STATUS_TYPES.get(service)
        with self._lock:
            st = self._service_display_status.get(service)
            if st is not None and (expected is None or isinstance(st, expected)):
                return st
            return self._service_status.get(service)

    def get_icon_status(self, service: str):
        """작업표시줄 타일에 표시할 유효(ok) 상태. 실패 중에도 직전 성공 수치를 유지한다."""
        expected = _STATUS_TYPES.get(service)
        with self._lock:
            prev_ok = self._service_status.get(service)
            if prev_ok is not None and prev_ok.ok:
                return prev_ok
            st = self._service_display_status.get(service)
            if st is not None and st.ok and (expected is None or isinstance(st, expected)):
                return st
            return None

    def prime_service_cache(self, service: str) -> None:
        """앱 시작/모델 활성화 시 로컬 디스크 캐시에서 즉시 직전 수치를 복원한다."""
        with self._lock:
            mem = self._service_status.get(service)
        if mem is not None and mem.ok:
            with self._lock:
                if self._service_display_status.get(service) is None:
                    self._service_display_status[service] = mem
            return

        now = time.time()
        candidates: list[tuple[Any, float]] = []
        if service == "claude":
            saved = config.load_cache()
            if saved and isinstance(saved.get("data"), dict):
                try:
                    c_s = api.status_from_dict(saved["data"])
                    ts = float(saved.get("ts") or 0.0)
                    if ts > 0:
                        candidates.append((c_s, ts))
                except (KeyError, TypeError, ValueError):
                    pass
            d_cached = desktop_cache.read_latest()
            if d_cached and d_cached[0].ok:
                candidates.append((d_cached[0], now - d_cached[1]))
        elif service == "gemini":
            g_cached = gemini_cache.load_cache()
            if g_cached and g_cached[0].ok:
                candidates.append((g_cached[0], now - g_cached[1]))
        elif service == "codex":
            c_cached = codex_api.load_cache()
            if c_cached and c_cached[0].ok:
                candidates.append((c_cached[0], now - c_cached[1]))

        if candidates:
            best_status, best_ts = max(candidates, key=lambda pair: pair[1])
            accepted = self.accept(best_status, best_ts, service)
            if accepted is not None:
                with self._lock:
                    self._service_display_status[service] = accepted

    def prime_all_selected(self) -> None:
        for svc in self.selected_services():
            self.prime_service_cache(svc)

    # ---- 서비스별 조회 ----
    def fetch_claude(self, force: bool = False):
        """Claude 사용량 조회.

        - 자동 조회: 로컬 캐시(statusLine/runcat/desktop) 10분 미만이면 API 미호출.
        - 수동 새로고침(force=True): 로컬 캐시 신선도와 자동 폴백 간격을 건너뛰고 즉시
          /usage 조회하되, 중복 실행 락과 서버 429 _retry_until 쿨다운은 엄격히 준수.
        """
        if not self._claude_refresh_lock.acquire(blocking=False):
            with self._lock:
                return self._service_status.get("claude")
        try:
            now = time.time()
            with self._lock:
                prev_ts = self._service_sample_ts.get("claude", 0.0)
            cached = desktop_cache.read_latest()
            cached_ts = (now - cached[1]) if cached is not None else None
            updated_local = False
            if cached is not None:
                accepted = self.accept(cached[0], cached_ts, "claude")
                if accepted is not None and cached_ts is not None:
                    updated_local = cached_ts > prev_ts
                    if cached_ts > self._claude_error_ts:
                        self._claude_error = None

            with self._lock:
                previous = self._service_status.get("claude")

            if not force and cached is not None and cached[1] < desktop_cache.STALE_AFTER:
                return previous

            # Claude Desktop 단독 사용자(CLI 자격 증명 없음)는 실제 로컬 캐시(desktop_cache)가
            # 존재할 때만 API 폴백을 생략해 재로그인 오류·흐림 고착을 방지한다.
            # (로컬 캐시 없이 오래된 last_usage.json만 남은 경우에는 로그인 안내가 표시되어야 함)
            if cached is not None and previous is not None and not token_store.has_credentials():
                self._claude_error = None
                if force:
                    self.set_flash("갱신됨 ✓" if updated_local else "로컬 캐시 표시", 3)
                return previous

            poll = int(self.cfg().get("poll_seconds", 900))
            if now < self._retry_until:
                if force:
                    left = self._retry_until - now
                    self.set_flash(f"대기중 {math.ceil(left / 60)}분", 5)
                return previous
            if not force and (now - self._last_fallback < poll):
                return previous

            self._last_fallback = now
            s = api.get_status()
            if s.ok:
                self._claude_error = None
                self._retry_until = 0.0
                config.save_cache({"ts": now, "data": api.status_to_dict(s)})
                accepted = self.accept(s, now, "claude")
                if force:
                    self.set_flash("갱신됨 ✓", 3)
                with self._lock:
                    return self._service_status.get("claude") or accepted or s

            self._claude_error = s.error or "사용량 조회 실패"
            self._claude_error_ts = time.time()
            if s.error == "HTTP 429":
                s.retry_after = s.retry_after or poll
            if s.retry_after:
                self._retry_until = self._claude_error_ts + s.retry_after
            if force:
                if s.retry_after:
                    self.set_flash(f"한도 초과 · {math.ceil(s.retry_after / 60)}분 후", 5)
                else:
                    self.set_flash(f"실패: {self._claude_error[:22]}", 5)
            return previous if previous is not None else s
        finally:
            self._claude_refresh_lock.release()

    def fetch_gemini(self, force: bool = False):
        """Gemini 사용량 조회 (1순위 agy CLI, 2순위 language_server, 계정 전환·백오프 관리)."""
        now = time.time()
        cached = gemini_cache.load_cache()
        cached_ts = (now - cached[1]) if cached is not None else None
        with self._lock:
            previous = self._service_status.get("gemini")
        if cached is not None and (
            previous is None or (cached_ts or 0.0) > self._service_sample_ts.get("gemini", 0.0)
        ):
            accepted = self.accept(cached[0], cached_ts, "gemini")
            if accepted is not None and (cached_ts or 0.0) > self._gemini_error_ts:
                self._gemini_error = None
            with self._lock:
                previous = self._service_status.get("gemini")

        poll = int(self.cfg().get("gemini_poll_seconds", 300))
        if force:
            self._gemini_retry_until = 0.0
            self._gemini_backoff = 10.0
        else:
            if now < self._gemini_retry_until:
                if previous is not None:
                    return previous
                if self._gemini_error:
                    return gemini_api.Status(
                        models.none_limit(), models.none_limit(), ok=False, error=self._gemini_error
                    )
                return None
            if previous is not None and (now - self._last_gemini_fetch < poll):
                return previous

        s = gemini_api.get_status()
        if s.ok:
            # 동일 계정에서 일시적으로 plan_tier만 누락된 경우에만 기존 플랜 유지
            if (
                s.plan is None
                and previous is not None
                and previous.plan
                and s.account
                and s.account == previous.account
            ):
                s.plan = previous.plan
            self._last_gemini_fetch = now
            self._gemini_error = None
            self._gemini_retry_until = 0.0
            self._gemini_backoff = 10.0
            gemini_cache.save_cache(s)
            if force:
                self.set_flash("갱신됨 ✓", 3)
            return self.accept(s, now, "gemini")

        self._gemini_error = s.error or "사용량 조회 실패"
        self._gemini_error_ts = time.time()
        self._gemini_retry_until = self._gemini_error_ts + self._gemini_backoff
        self._gemini_backoff = min(self._gemini_backoff * 2, 120.0)
        if force:
            self.set_flash("Gemini 조회 실패", 5)
        return previous if previous is not None else s

    def fetch_codex(self, force: bool = False):
        """Codex 사용량 조회 (codex_api 내부 60초 캐시 및 지수 백오프 공유)."""
        s = codex_api.get_status(force=force)
        if s.ok:
            ts = codex_api.last_fetch_timestamp() or time.time()
            accepted = self.accept(s, ts, "codex")
            if force:
                self.set_flash("갱신됨 ✓", 4)
            return accepted if accepted is not None else s
        if force:
            self.set_flash("Codex 조회 실패", 4)
        return s

    def fetch_service(self, service: str, force: bool = False):
        if service == "codex":
            return self.fetch_codex(force=force)
        if service == "gemini":
            return self.fetch_gemini(force=force)
        return self.fetch_claude(force=force)

    def refresh_services(self, services: Sequence[str] | None = None, *, force: bool = False) -> None:
        targets = list(services) if services is not None else list(self.selected_services())
        for svc in targets:
            if svc not in self.selected_services():
                continue
            lock = self._service_locks.get(svc)
            if lock is None or not lock.acquire(blocking=False):
                # 이미 해당 서비스 조회가 진행 중이면 중복 호출을 버린다.
                continue
            try:
                s = self.fetch_service(svc, force=force)
                if s is not None and svc in self.selected_services():
                    self.apply_status(s, svc)
            finally:
                lock.release()

    def refresh_async(self, services: Sequence[str] | None = None, *, force: bool = True) -> bool:
        if force:
            if not self._manual_refresh_lock.acquire(blocking=False):
                # 연속 수동 새로고침이 이미 진행 중이면 중복 요청을 버린다.
                return False
            self.set_flash("새로고침…", 10)

        def _run():
            try:
                self.refresh_services(services=services, force=force)
            finally:
                if force:
                    clear_flash = False
                    with self._lock:
                        if self._flash_text == "새로고침…":
                            self._flash_text = None
                            self._flash_until = 0.0
                            clear_flash = True
                    if clear_flash:
                        self._notify()
                    self._manual_refresh_lock.release()

        threading.Thread(target=_run, daemon=True).start()
        return True

    # ---- 모델 선택 / 테마 / 더블클릭 ----
    def set_service_enabled(self, service: str, enabled: bool) -> list[str]:
        """복수 선택 체크박스 토글 (고정 순서 유지, 최소 1개 보장)."""
        if service not in SERVICES:
            return self.selected_services()
        cfg = self.cfg()
        selected = list(self.selected_services())
        if enabled:
            if service not in selected:
                selected.append(service)
        else:
            if service in selected and len(selected) > 1:
                selected.remove(service)
            else:
                return selected

        ordered = [s for s in SERVICES if s in selected]
        cfg["services"] = ordered
        cfg["service"] = ordered[0]
        config.save(cfg)

        if enabled:
            if service == "gemini":
                self._gemini_retry_until = 0.0
                self._gemini_backoff = 10.0
            self.prime_service_cache(service)
            threading.Thread(
                target=self.refresh_services,
                kwargs={"services": [service], "force": False},
                daemon=True,
            ).start()

        self._notify()
        self._wake.set()
        return ordered

    def set_single_service(self, service: str) -> None:
        if service not in SERVICES:
            return
        cfg = self.cfg()
        cfg["service"] = service
        cfg["services"] = [service]
        config.save(cfg)
        self.prime_service_cache(service)
        self._notify()
        self._wake.set()
        threading.Thread(
            target=self.refresh_services,
            kwargs={"services": [service], "force": False},
            daemon=True,
        ).start()

    def on_double_click(self) -> None:
        """단일 선택: 모델 순환(Claude→Gemini→Codex), 복수 선택: 즉시 새로고침."""
        selected = self.selected_services()
        if len(selected) > 1:
            self.refresh_async(force=True)
            return
        cur = selected[0]
        nxt = SERVICES[(SERVICES.index(cur) + 1) % len(SERVICES)]
        self.set_single_service(nxt)

    def set_theme(self, mode: str) -> None:
        if mode not in config.THEMES:
            return
        cfg = self.cfg()
        cfg["theme"] = mode
        config.save(cfg)
        self._notify()

    # ---- 텍스트 & 스냅샷 포매팅 ----
    def update_text(self, service: str) -> str:
        cfg = self.cfg()
        if service == "gemini":
            ts = self._service_sample_ts.get("gemini", 0.0)
            stale_after = max(
                gemini_cache.STALE_AFTER,
                int(cfg.get("gemini_poll_seconds", 300)) + 300,
            )
            error = self._gemini_error
            retry_until = self._gemini_retry_until
        else:
            ts = self._service_sample_ts.get("claude", 0.0)
            # API 폴백 기준(STALE_AFTER=10분)과 UI "오래된 값" 문구 기준을 분리한다.
            # Claude Desktop 자체 폴링과 기본 poll_seconds가 모두 15분이므로 최소 20분 이상 경과 시 표시.
            stale_after = max(20 * 60, int(cfg.get("poll_seconds", 900)) + 300)
            error = self._claude_error
            retry_until = self._retry_until

        now = time.time()
        if ts:
            age = max(0.0, now - ts)
            try:
                stamp = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%m/%d %H:%M")
            except (OSError, OverflowError, ValueError):
                stamp = "--/-- --:--"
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

    def session_text(self, service: str) -> str:
        s = self.get_icon_status(service) or self.get_service_status(service)
        if not s or not s.ok:
            return "5시간 제한: --"
        rs = _reset_text(s.session, s.SERVICE)
        r = f" ({rs})" if rs else ""
        return f"5시간 제한: {taskbar_render.fmt_pct(s.session.percent)}{r}"

    def weekly_text(self, service: str) -> str:
        s = self.get_icon_status(service) or self.get_service_status(service)
        if not s or not s.ok:
            return "주간·전체: --"
        rw = _reset_text(s.weekly, s.SERVICE)
        r = f" ({rw})" if rw else ""
        return f"주간·전체: {taskbar_render.fmt_pct(s.weekly.percent)}{r}"

    def plan_text(self, service: str) -> str:
        s = self.get_icon_status(service) or self.get_service_status(service)
        if service == "codex":
            if s and s.ok:
                plan = s.plan.title() if s.plan else "확인 불가"
                return f"ChatGPT 플랜: {plan}"
            return "Codex · 로그인 상태 확인"
        if service == "gemini":
            return f"Gemini 플랜: {s.plan or '확인 불가'}" if s and s.ok else "Gemini 플랜: 확인 불가"
        return f"Claude 플랜: {s.plan or '확인 불가'}" if s and s.ok else "Claude 플랜: 확인 불가"

    def header_text(self, service: str) -> str:
        s = self.get_icon_status(service) or self.get_service_status(service)
        name = SERVICE_NAMES[service]
        if s and s.ok and s.plan:
            plan = s.plan.title() if service == "codex" else s.plan
            return f"{name} · {plan}"
        return name

    def tooltip_for(self, service: str) -> str:
        disp = self.get_service_status(service)
        ok_s = self.get_icon_status(service)
        s = ok_s or disp
        name = SERVICE_NAMES[service]
        if s is None:
            return f"{name} 사용량 (로딩중…)"
        if not s.ok:
            if service in ("claude", "gemini"):
                return f"{name} 사용량\n오류: {s.error}\n{self.update_text(service)}"
            return f"{name} 사용량\n오류: {s.error}"

        rs = _reset_text(s.session, s.SERVICE)
        rw = _reset_text(s.weekly, s.SERVICE)
        r5 = f" (리셋: {rs})" if rs else ""
        r7 = f" (리셋: {rw})" if rw else ""
        lines = [
            f"{name} 사용량",
            f"5시간:  {taskbar_render.fmt_pct(s.session.percent)}{r5}",
            f"주간:   {taskbar_render.fmt_pct(s.weekly.percent)}{r7}",
        ]
        if service in ("claude", "gemini"):
            lines.append(self.plan_text(service))
            lines.append(self.update_text(service))
        else:
            if s.plan:
                lines.append(self.plan_text(service))
            if disp and not disp.ok and disp.error:
                lines.append(f"오류: {disp.error}")
        return "\n".join(lines)

    def tooltip(self) -> str:
        return "\n\n".join(self.tooltip_for(svc) for svc in self.selected_services())

    def flyout_snapshot(self) -> dict[str, Any]:
        cfg = self.cfg()
        services = self.selected_services()
        sections = []
        for svc in services:
            disp = self.get_service_status(svc)
            sec: dict[str, Any] = {
                "service": svc,
                "header_text": self.header_text(svc),
                "session_text": self.session_text(svc),
                "weekly_text": self.weekly_text(svc),
                "plan_text": self.plan_text(svc),
                "update_text": self.update_text(svc) if svc in ("claude", "gemini") else None,
                "error_text": (
                    f"오류: {disp.error}"
                    if svc == "codex" and disp is not None and not disp.ok and disp.error
                    else None
                ),
            }
            sections.append(sec)
        return {
            "theme": cfg.get("theme", "auto"),
            "services": services,
            "sections": sections,
        }

    def render_items(self) -> tuple[taskbar_render.RenderItem, ...]:
        now = time.time()
        items: list[taskbar_render.RenderItem] = []
        for svc in self.selected_services():
            st = self.get_icon_status(svc)
            ts = self._service_sample_ts.get(svc, 0.0)
            dim_after = (
                desktop_cache.DIM_AFTER
                if svc == "claude"
                else (gemini_cache.DIM_AFTER if svc == "gemini" else codex_api.DIM_AFTER)
            )
            disp = self._service_display_status.get(svc)
            has_err = (
                (svc == "claude" and self._claude_error is not None)
                or (svc == "gemini" and self._gemini_error is not None)
                or (svc == "codex" and disp is not None and not disp.ok)
            )
            age_dim = ts > 0 and (now - ts >= dim_after)
            if st and st.ok:
                items.append(
                    taskbar_render.RenderItem(
                        service=svc,
                        session_pct=st.session.percent,
                        weekly_pct=st.weekly.percent,
                        session_severity=st.session.severity,
                        weekly_severity=st.weekly.severity,
                        dim=bool(age_dim or has_err),
                    )
                )
            else:
                items.append(taskbar_render.RenderItem(svc, None, None, dim=True))
        return tuple(items)

    def handle_sleep_resume(self, elapsed: float, check: int) -> bool:
        """절전/최대절전 복귀 감지 시 자동 폴링 타이머 초기화 (429 _retry_until은 보존)."""
        if elapsed > check * 3 + 60:
            self._last_fallback = 0.0
            self._last_gemini_fetch = 0.0
            return True
        return False

    def worker_loop(self) -> None:
        seen = time.time()
        try:
            self.refresh_services(force=False)
        except Exception:
            pass
        while not self._stop.is_set():
            check = int(self.cfg().get("desktop_cache_check", 20))
            self._wake.wait(timeout=max(5, check))
            self._wake.clear()
            if self._stop.is_set():
                break
            now = time.time()
            self.handle_sleep_resume(now - seen, check)
            seen = now
            try:
                self.refresh_services(force=False)
            except Exception:
                pass


class TaskbarApp:
    """메인 GUI 스레드 오케스트레이터 (Win32 LayeredPanel + Flyout + Tooltip + Settings)."""

    def __init__(self, *, dev: bool = False) -> None:
        import tkinter as tk
        import flyout_menu
        import layered_panel
        import settings_window

        self.is_dev = dev
        self._own_pid = os.getpid()
        self._layered_mod = layered_panel

        self.root = tk.Tk()
        self.root.title("LLMUsage")
        self.root.withdraw()

        self.controller = UsageController(on_change=self._request_redraw)
        self.controller.prime_all_selected()

        self.panels: dict[int, Any] = {}
        self._tb_infos: dict[int, taskbar_placement.TaskbarInfo] = {}
        self._last_panel_pos: dict[int, tuple[int, int]] = {}
        self._redraw_pending = False

        self.tooltip = flyout_menu.HoverTooltip(self.root)
        self.flyout = flyout_menu.FlyoutMenu(
            self.root,
            get_snapshot=self.controller.flyout_snapshot,
            on_toggle_service=self._on_toggle_service,
            on_set_theme=self._on_set_theme,
            on_refresh=self._on_manual_refresh,
            on_open_settings=self._on_open_settings,
            on_quit=self._quit,
        )
        self.settings = settings_window.SettingsWindow(self.root)

        self._sync_panels()
        threading.Thread(target=self.controller.worker_loop, daemon=True).start()
        self._poll_panel_events()
        self._reposition_loop()

    def _poll_panel_events(self) -> None:
        if self.controller._stop.is_set():
            return
        try:
            self._layered_mod.process_pending_events()
        finally:
            if not self.controller._stop.is_set():
                try:
                    self.root.after(15, self._poll_panel_events)
                except Exception:
                    pass

    def _schedule_ui(self, fn: Callable[[], None]) -> bool:
        if self.controller._stop.is_set():
            return False
        try:
            self.root.after(0, fn)
            return True
        except Exception:
            return False

    def _request_redraw(self) -> None:
        def _do():
            self._redraw_pending = False
            self._sync_panels()
            if self.flyout.is_open:
                self.flyout.refresh_contents()

        if not self._redraw_pending:
            self._redraw_pending = True
            if not self._schedule_ui(_do):
                self._redraw_pending = False

    def _on_panel_click(self, panel) -> None:
        self.tooltip.hide()
        tb_info = self._tb_infos.get(panel.tb_hwnd)
        if tb_info is None:
            return
        anchor = taskbar_placement.Rect(
            panel.x, panel.y, panel.x + panel.width, panel.y + panel.height
        )
        self.flyout.toggle(anchor, tb_info)

    def _on_panel_double_click(self, _panel) -> None:
        self.tooltip.hide()
        self.flyout.close()
        self.controller.on_double_click()

    def _on_panel_hover_enter(self, panel) -> None:
        if self.flyout.is_open:
            return
        tb_info = self._tb_infos.get(panel.tb_hwnd)
        if tb_info is None:
            return
        anchor = taskbar_placement.Rect(
            panel.x, panel.y, panel.x + panel.width, panel.y + panel.height
        )
        self.tooltip.show(
            self.controller.tooltip(),
            anchor,
            tb_info,
            self.controller.cfg().get("theme", "auto"),
        )

    def _on_panel_hover_leave(self, _panel) -> None:
        self.tooltip.hide()

    def _on_toggle_service(self, svc: str, enabled: bool) -> None:
        self.controller.set_service_enabled(svc, enabled)
        self._sync_panels()

    def _on_set_theme(self, mode: str) -> None:
        self.controller.set_theme(mode)
        self._sync_panels()

    def _on_manual_refresh(self) -> None:
        self.controller.refresh_async(force=True)

    def _open_config_json(self) -> None:
        p = config.ensure_file()
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
        except Exception:
            try:
                subprocess.Popen(["notepad.exe", str(p)])
            except Exception:
                pass

    def _on_settings_saved(self) -> None:
        self._sync_panels()
        self.controller._wake.set()

    def _on_open_settings(self) -> None:
        self.settings.show(
            on_saved=self._on_settings_saved,
            on_open_json=self._open_config_json,
        )

    def _close_popups_for_panel(self, hwnd: int) -> None:
        if getattr(self.tooltip, "owner_hwnd", None) == hwnd:
            self.tooltip.hide()
        if getattr(self.flyout, "owner_hwnd", None) == hwnd:
            self.flyout.close()

    def _sync_panels(self) -> None:
        if self.controller._stop.is_set():
            return
        cfg = self.controller.cfg()
        monitor_mode = cfg.get("monitor", "all")
        bar_style = cfg.get("bar_style", "bar")
        display_mode = cfg.get("display_mode", "both")
        resolved_theme = win_theme.resolve_theme(cfg.get("theme", "auto"))
        crit_pct = int(cfg.get("crit_pct", 95))
        x_off = int(cfg.get("taskbar_x_offset", 0))
        y_off = int(cfg.get("taskbar_y_offset", 0))
        items = self.controller.render_items()
        flash = self.controller.current_flash()

        taskbars = taskbar_placement.enumerate_taskbars(monitor_mode)
        wanted = {tb.hwnd: tb for tb in taskbars}
        self._tb_infos = wanted

        for hwnd in list(self.panels):
            if hwnd not in wanted:
                self._close_popups_for_panel(hwnd)
                panel = self.panels.pop(hwnd)
                self._last_panel_pos.pop(hwnd, None)
                panel.destroy()

        for hwnd, tb in wanted.items():
            panel = self.panels.get(hwnd)
            if panel is None:
                panel = self._layered_mod.LayeredPanel(
                    self.root,
                    tb_hwnd=hwnd,
                    on_click=self._on_panel_click,
                    on_double_click=self._on_panel_double_click,
                    on_hover_enter=self._on_panel_hover_enter,
                    on_hover_leave=self._on_panel_hover_leave,
                )
                self.panels[hwnd] = panel

            if taskbar_placement.should_hide_for_taskbar(tb, own_pid=self._own_pid):
                self._close_popups_for_panel(hwnd)
                panel.set_visible(False)
                continue

            dpi_key = round(tb.dpi_scale, 3)
            render_key = (
                items,
                bar_style,
                display_mode,
                resolved_theme,
                dpi_key,
                crit_pct,
                flash,
            )
            extra_x = -round(140 * tb.dpi_scale) if self.is_dev else 0

            if panel._last_render_key != render_key:
                img = taskbar_render.render_taskbar(
                    items,
                    bar_style=bar_style,
                    display_mode=display_mode,
                    resolved_theme=resolved_theme,
                    dpi_scale=tb.dpi_scale,
                    crit_pct=crit_pct,
                    flash_text=flash,
                )
                rect = taskbar_placement.compute_panel_rect(
                    tb,
                    img.width,
                    img.height,
                    x_offset=x_off,
                    y_offset=y_off,
                    extra_x=extra_x,
                )
                if panel.update_image(img, rect.left, rect.top):
                    panel._last_render_key = render_key
                    self._last_panel_pos[hwnd] = (rect.left, rect.top)
                    panel.set_visible(True)
            else:
                rect = taskbar_placement.compute_panel_rect(
                    tb,
                    panel.width,
                    panel.height,
                    x_offset=x_off,
                    y_offset=y_off,
                    extra_x=extra_x,
                )
                pos = (rect.left, rect.top)
                if self._last_panel_pos.get(hwnd) != pos:
                    panel.move(rect.left, rect.top)
                    self._last_panel_pos[hwnd] = pos
                panel.set_visible(True)

    def _reposition_loop(self) -> None:
        if self.controller._stop.is_set():
            return
        try:
            self._sync_panels()
        except Exception:
            pass
        self.root.after(500, self._reposition_loop)

    def _quit(self) -> None:
        self.controller._stop.set()
        self.controller._wake.set()
        self.tooltip.hide()
        self.flyout.close()
        for panel in list(self.panels.values()):
            panel.destroy()
        self.panels.clear()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def _claim_single_instance(dev: bool = False):
    """이미 실행 중이면 None. 반환된 뮤텍스 핸들은 프로세스 수명 동안 유지한다."""
    if sys.platform != "win32":
        return True
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.GetLastError.restype = wintypes.DWORD
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    name = "ClaudeTaskbar_DevInstance_v1" if dev else "ClaudeTaskbar_SingleInstance_v1"
    handle = k32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if k32.GetLastError() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return None
    return handle


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description="AI 구독 사용량 Windows 작업표시줄 오버레이")
    parser.add_argument("--service", choices=SERVICES, help="시작 시 단일 선택할 서비스")
    parser.add_argument("--dev", action="store_true", help="개발용 별도 인스턴스/오프셋 실행")
    args = parser.parse_args(argv)

    mutex = _claim_single_instance(dev=args.dev)
    if not mutex:
        return

    taskbar_placement.attach_default_desktop()
    taskbar_placement.init_dpi_awareness()

    config.ensure_file()
    if args.service:
        cfg = config.load()
        cfg["service"] = args.service
        cfg["services"] = [args.service]
        config.save(cfg)

    app = TaskbarApp(dev=args.dev)
    app.run()


if __name__ == "__main__":
    main()
