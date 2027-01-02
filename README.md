# LLMUsage (macOS)

macOS 메뉴바에 **Claude**, **Gemini**, **Codex**의 5시간 / 7일(주간) 사용률과 잔여 리셋 시간을 실시간으로 표시하는 네이티브 위젯.

```
✳ 15% 2%                   (단일 선택: Claude)
✳ 15% 2%  ✦ 13% 2%  ◎ 24% 41%  (복수 선택: 동시 직렬 표시)
```

> 최신 macOS 릴리즈: [`macos-v1.3.13`](../../releases/tag/macos-v1.3.13) (`LLMUsage-macos.zip`) · Windows 작업표시줄 버전: [`windows`](../../tree/windows) 브랜치 (`v2.0.0`) · 전체 안내: [`master`](../../tree/master)

메뉴바 배경색에 맞춰 아이콘 색이 자동(또는 수동)으로 반전되는 투명 배경 아이콘입니다. 좌측부터 브랜드 글리프(Claude 스파클 / Gemini 별 / Codex 로고), 5시간 사용률, 주간 사용률을 고정폭 시스템 폰트로 표시합니다.

## 특징

- **Claude / Gemini / Codex 단일·복수 동시 표시:**
  - **닫히지 않는 체크박스 서브메뉴 (`모델 선택`)**: 트레이 메뉴의 `모델 선택`에서 `Claude`, `Gemini`, `Codex` 중 원하는 만큼 복수 선택해 메뉴바에 가로로 나란히 표시할 수 있습니다(최소 1개 선택 보장, 클릭 시 메뉴가 닫히지 않음).
  - **아이콘 더블클릭**: 단일 모델 표시 중에는 `Claude → Gemini → Codex → Claude` 순으로 즉시 전환하고, 복수 모델 표시 중에는 선택 구성을 유지한 채 모든 선택 모델을 즉시 새로고침합니다(1회 클릭 시 상세 메뉴 표시).
- **메뉴에서 사용량, 리셋 시간, 플랜 확인:**
  - 메뉴 상단에 선택된 모델(단일 또는 모델별 섹션)의 **5시간 및 7일(주간) 사용량과 리셋까지 남은 시간**이 실시간으로 표시됩니다.
  - Claude 주간 사용량은 **전체 모델 합산 항목**을 표시합니다. 같은 응답에 포함된 모델별 주간 한도로 덮어쓰지 않으며, 전체 항목이 없으면 `seven_day` 값을 사용합니다.
  - 구독 플랜도 함께 표시됩니다: Claude는 `~/.claude.json`의 계정 메타데이터, Gemini는 `agy` `plan_tier` 또는 Antigravity `GetUserStatus`가 반환하는 구독 이름(예: `Google AI Pro`), Codex는 `ChatGPT 플랜: Plus` 형식으로 표시하며, 확인할 수 없으면 `확인 불가`로 표시합니다(이 경우에도 사용량 표시 자체는 유지됩니다).
- **로컬 캐시 및 로컬 서버 연동 (API 호출 최소화):**
  - **Claude:** Claude Code CLI의 실시간 `statusLine` 캐시(`claude_code_usage.json` / `~/.claude/runcat-usage.json`)와 Claude 데스크톱 앱의 로컬 캐시(`~/Library/Application Support/Claude/plan-usage-history.json`) 중 가장 최신 샘플을 우선 읽고(API 호출 0회), 10분 이상 갱신되지 않으면 OAuth usage 엔드포인트를 조회합니다(기본 15분 간격, 429 `Retry-After` 준수). Claude Code 사용 시 `~/.claude/settings.json`의 `statusLine`에 `claude_statusline.py`를 연결하면 매 응답마다 5시간/주간 사용률과 리셋 시간이 실시간 기록됩니다. 메뉴에 마지막 갱신 시각, 오래된 값 여부, 조회 실패를 표시하며 실패 시 마지막 성공값은 유지합니다.
  - **Gemini:** 공식 Antigravity CLI(`agy`)의 문서화된 `statusLine` JSON(`quota`, `plan_tier`, `email`)을 임시 세션(`--settings`)으로 조회해 프롬프트 전송·모델 토큰 소모 없이 실시간 5시간/주간 사용률을 가져옵니다(기본 5분 간격 자동 갱신, 수동 새로고침 및 모델 전환 시 즉시 갱신). 로그인 계정(`email` 해시) 변경을 감지해 계정 전환 시 이전 계정의 플랜·캐시가 섞이지 않으며, `agy` 미설치 환경에서는 기존 로컬 `language_server` RPC(`--csrf_token` 제공 시)로 폴백합니다. 메뉴와 툴팁에 마지막 갱신 시각, 오래된 값 여부(60분 경과), 조회 실패 사유 및 재시도 대기를 표시합니다.
  - **Codex:** 공식 `codex app-server`의 `account/rateLimits/read`로 계정 사용률을 조회합니다. 60초 메모리 캐시를 두며, 실패 시 최대 5분 간격으로 재시도합니다. 제공되지 않는 한도는 `--`로 표시합니다.
- **별도 로그인 화면 없음:**
  - Claude: 데스크톱 앱의 사용량 캐시를 읽으며, 직접 API 조회에는 Claude Code CLI의 자격증명(`~/.claude/.credentials.json` 또는 macOS 키체인)을 재사용합니다. 인증 갱신이 거부되면 `claude auth login`으로 다시 로그인한 뒤 위젯에서 새로고침하세요.
  - Gemini: Antigravity가 로그인되어 있으면 공식 `agy` CLI 또는 로컬 언어 서버를 자동 감지해 즉시 연동됩니다.
  - Codex: 설치된 Codex의 ChatGPT 로그인 세션을 재사용합니다. 인증과 갱신은 Codex에 위임하며, 위젯은 인증 토큰을 직접 읽거나 저장하지 않습니다.
- **네이티브 macOS 메뉴바 렌더링 & 안정성:**
  - pystray(pyobjc/AppKit) 기반 `NSStatusItem`에 고정폭(tabular) Core Text 시스템 폰트와 Retina 고해상도 알파 마스크로 그립니다.
  - 다크 모드 / 라이트 모드 자동 감지(`isTemplate` vibrancy 지원) 및 테마 고정(라이트/다크), AppKit 메인 스레드 직렬화 및 autorelease pool 메모리 누수 방지를 적용했습니다.

## 사용 전 준비

1. **Claude 사용 시:** Claude 데스크톱 앱(권장) 또는 Claude Code CLI(`claude`)에 먼저 로그인되어 있어야 합니다.
2. **Gemini 사용 시:** Google Antigravity에 로그인된 상태에서 공식 Antigravity CLI(`agy`)가 설치되어 있으면 자동으로 연동됩니다(`curl -fsSL https://antigravity.google/cli/install.sh | bash`, 필요 시 `AGY_BINARY`로 실행 파일 경로 지정 가능).
3. **Codex 사용 시:** Codex 앱 또는 CLI를 설치하고 ChatGPT 계정으로 로그인하세요. 로그인이 인식되지 않으면 터미널에서 `codex login`을 실행하세요. API 키 전용 로그인은 구독 사용량 조회 대상이 아닙니다.
   - PATH, `/Applications`, `~/Applications`의 Codex/ChatGPT 앱 순으로 자동 탐색합니다.
   - 필요하면 `CODEX_BINARY`에 실행 파일 경로를 직접 지정할 수 있습니다.
   - 기본 `codex` 한도의 **사용한 비율**을 표시합니다. 서버가 5시간/7일 창을 제공하지 않으면 다른 기간이나 모델별 한도로 대신 표시하지 않습니다.

## 실행 (macOS)

1. [Releases](../../releases)에서 태그가 `macos-v`로 시작하는 최신 릴리즈(현재 [`macos-v1.3.13`](../../releases/tag/macos-v1.3.13))의 **`LLMUsage-macos.zip`** 다운로드 후 압축 해제, `LLMUsage.app`을 Applications 폴더로 옮겨 실행하세요 — 메뉴바에 바로 뜹니다(Dock 아이콘 없음).
   - 최초 실행 시 서명되지 않은 앱 경고가 뜨면 `우클릭 → 열기`.
   - 이전 `ClaudeUsage.app`이 남아 있다면 중복 실행을 막기 위해 제거하세요.
2. **메뉴 기능:**
   - **사용량, 리셋 시간, 플랜 확인**: 메뉴 상단에서 선택된 모델별 실시간 표시
   - **모델 선택**: `Claude` / `Gemini` / `Codex` 체크박스로 단일 또는 복수 동시 선택(클릭해도 메뉴 유지, 단일 선택 시 아이콘 더블클릭으로 순환 전환)
   - **테마**: 자동(시스템 설정 따름) / 라이트 / 다크
   - **지금 새로고침**: 선택된 모든 서비스의 최신 사용량 강제 갱신
   - **설정…**: 네이티브 AppKit 설정 창 열기 (메뉴바 표시 항목 `5시간+주간`/`5시간만`/`주간만`, 로그인 시 자동 실행, 갱신 주기 3종, 기본값 복원, 원본 JSON 파일 열기 지원)
   - **종료**: 앱 종료

## 설정 (`설정…` 창 및 `config.json`)

트레이 메뉴의 **`설정…`** 창 또는 `~/Library/Application Support/claude-usage-tray/config.json`에서 아래 설정을 변경할 수 있습니다:
- `"services"` / `"service"`: 메뉴바에 표시할 서비스 목록(`["claude", "gemini", "codex"]`, 최소 1개) 및 대표 서비스 — 메뉴의 `모델 선택` 및 더블클릭으로 변경
- `"theme"`: 메뉴바 아이콘 색상 (`"auto"`, `"light"`, `"dark"`) — 메뉴의 `테마`에서 전환
- `"menubar_display"`: 메뉴바 수치 표시 형태 (`"both"` 5시간+주간 함께, `"session"` 5시간만, `"weekly"` 주간만)
- `"desktop_cache_check"` / `"poll_seconds"` / `"gemini_poll_seconds"`: 로컬 캐시 확인 주기 / Claude API 폴백 주기 / Gemini(`agy`) 자동 조회 주기(초)
- **로그인 시 자동 실행**: 설정 창에서 활성화 시 `~/Library/LaunchAgents/com.hanjaekyeong.claudeusage.plist`를 등록합니다.

## 파일 구성

- `tray.py` — 메인. 복수 서비스 조회·갱신 정책, 메뉴/툴팁 문구, 이벤트 처리
- `pill.py` — 메뉴바 필(pill) 아이콘 및 복수 모델 직렬 합성 렌더링(서비스 글리프 + 사용률)
- `statusitem.py` — pystray macOS 상태 아이템 확장(가로로 긴 아이콘, 더블클릭, 닫히지 않는 체크박스 서브메뉴, 메인 스레드 UI 직렬화)
- `settings_window.py` — 네이티브 AppKit 설정 창
- `launch_agent.py` — 로그인 시 자동 실행(LaunchAgent) 등록/해제
- `models.py` — 서비스 공용 사용량 모델(`Limit`/`Status`)과 리셋 시각·심각도 유틸
- `fileio.py` — 원자적 파일 쓰기(0600), 바뀐 때만 다시 읽는 JSON 캐시
- `claude_statusline.py` — Claude Code `statusLine`에서 실행되는 실시간 사용량 기록 스크립트(단독 실행용이라 앱 모듈에 의존하지 않음)
- `codex_api.py` — Codex App Server 조회 및 사용량 캐시
- `gemini_api.py` — Gemini 5시간/주간 쿼터 조회 (1순위 공식 `agy` CLI `statusLine` + 2순위 Antigravity 로컬 Language Server RPC 폴백)
- `gemini_cache.py` — Gemini 사용량 로컬 캐시 관리 (계정 해시 보존)
- `desktop_cache.py` — Claude Code `statusLine` · RunCat · Claude 데스크톱 앱 로컬 캐시 통합 판독
- `usage_api.py` — Claude OAuth usage API 폴백 클라이언트
- `claude_plan.py` — `~/.claude.json`에서 Claude 구독 플랜만 읽음 (인증 토큰 접근 없음)
- `token_store.py` — Claude 자격증명 기반 OAuth 토큰 관리
- `config.py` — 설정 로드/저장 및 정규화 관리
- `claude.svg` / `gemini.svg` / `openai.svg`, `sparkle_source.png` / `gemini_source.png` / `openai_source.png` — 메뉴바 렌더링용 브랜드 아이콘 원본 및 알파 마스크
- `combined_icon.icns` — macOS 앱 번들 아이콘
- `LLMUsage.spec` — PyInstaller 빌드 스펙

## 소스 실행 및 검증

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python tray.py --service codex   # --service 생략 시 기본값(claude)
.venv/bin/python -m unittest discover -s tests -v
```

`.app` 번들을 직접 빌드하려면(빌드 도구: `pip install pyinstaller`):

```bash
pyinstaller LLMUsage.spec
```

결과는 `dist/LLMUsage.app`입니다. `Info.plist`에 `LSUIElement: 1`이 설정돼 있어 Dock 아이콘 없이 메뉴바에만 표시됩니다.

Codex 연동 규격: [공식 App Server 문서](https://learn.chatgpt.com/docs/app-server#6-rate-limits-chatgpt).
