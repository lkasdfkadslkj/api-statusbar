# LLMUsage (Windows 작업표시줄 사용량 오버레이)

**Claude · Gemini · ChatGPT Codex**의 **5시간 / 주간 사용량**과 리셋 남은 시간을 Windows 10/11 작업표시줄(트레이 시계 왼쪽)에 **완전 투명 픽셀 알파 오버레이**로 실시간 표시합니다.

> 최신 Windows 릴리즈: [`v2.0.0`](../../releases/tag/v2.0.0) (`LLMUsage.exe`) · macOS 메뉴바 버전: [`macos`](../../tree/macos) 브랜치 · 전체 안내: [`master`](../../tree/master)

---

## 주요 기능

- **투명 작업표시줄 오버레이 & 2가지 스타일**
  - Win32 `WS_EX_LAYERED` + `UpdateLayeredWindow` + Pillow 2x 슈퍼샘플링 렌더링으로 작업표시줄의 Mica/블러 배경과 자연스럽게 어우러집니다.
  - **막대바형(기본)**: `[로고] 5h [════] 81%` / `7d [══] 45%`
  - **컴팩트형**: `[로고] 81% / 45%` (여러 모델을 동시에 띄울 때 공간 절약)
  - 표시 항목 선택: `5시간 + 주간` / `5시간만` / `주간만`
  - Windows 시스템 작업표시줄 테마 자동 감지(`자동 / 라이트 / 다크`)
- **다중 모델 동시 표시 & Windows 11 스타일 상단 플라이아웃**
  - 좌클릭 또는 우클릭으로 작업표시줄 바로 위에 플라이아웃 카드를 엽니다.
  - **모델 선택 체크박스(`Claude`, `Gemini`, `Codex`)**와 **테마 전환(`자동/라이트/다크`)**은 클릭해도 팝업이 닫히지 않고 즉시 작업표시줄과 팝업을 함께 갱신합니다(최소 1개 선택 보장).
  - **더블클릭**: 단일 모델 표시 중에는 `Claude → Gemini → Codex` 순환, 복수 모델 표시 중에는 즉시 새로고침.
  - **호버 툴팁**: 마우스를 올리면 모델별 리셋 남은 시간, 구독 플랜, 마지막 갱신 시각을 요약해 보여줍니다.
- **전체화면 & 자동 숨김 작업표시줄 자동 대응**
  - 유튜브 전체화면(`F`), 게임, 영상 재생 등 실제 전체화면 앱 진입 시 오버레이와 열려 있던 팝업을 자동으로 숨기고 종료 시 즉시 복원합니다(일반 창 최대화 시에는 숨기지 않음).
  - 작업표시줄 자동 숨김 모드, 다중 모니터(Per-Monitor DPI v2), 500ms 위치 추적을 지원합니다.
- **통합 설정 GUI & Windows 로그인 시 자동 실행**
  - 플라이아웃의 `설정…`에서 표시 항목, 위젯 스타일, 대상 모니터(`모든/주/보조`), X/Y 오프셋, 위험 색상 `%`, `HKCU\...\Run` 로그인 자동 실행, 갱신 주기 3종을 한 번에 설정할 수 있습니다.

---

## 설치 및 실행 (`LLMUsage.exe`)

1. [Releases](../../releases)에서 `v`로 시작하는 최신 릴리즈(현재 [`v2.0.0`](../../releases/tag/v2.0.0))의 **`LLMUsage.exe`**를 다운로드합니다.
2. 기존 `LLMUsage.exe`가 실행 중이라면 먼저 종료한 뒤 새 `LLMUsage.exe`를 실행합니다.
3. 작업표시줄 시계 왼쪽에 오버레이가 표시되면 클릭해 표시할 모델과 테마, `설정…`에서 로그인 자동 실행 등을 원하는 대로 조정합니다.

---

## 서비스별 데이터 소스

| 서비스 | 1순위 조회 경로 | 폴백 / 캐시 |
| :--- | :--- | :--- |
| **Claude** | `claude_statusline.py` 실시간 캐시(`%APPDATA%\claude-usage-tray\claude_code_usage.json`), RunCat 캐시(`~/.claude/runcat-usage.json`), Claude 데스크톱 캐시(클래식 `%APPDATA%\Claude\`, 최신 MSIX `%LOCALAPPDATA%\Claude-Data\anthropicpbc.claude_*\`, 구 MSIX `%LOCALAPPDATA%\Packages\AnthropicPBC.Claude_*\LocalCache\Roaming\Claude\`) 중 최신값 (API 호출 0회) | CLI 자격 증명이 있을 때 10분 경과 또는 수동 새로고침 시 Anthropic OAuth `/api/oauth/usage` 조회 (429 쿨다운 준수, `last_usage.json` 복원). Claude Desktop 단독 사용 시 불필요한 재로그인 오류·흐림 표시 방지 |
| **Gemini** | 공식 Antigravity CLI(`agy`, PowerShell에서 `irm https://antigravity.google/cli/install.ps1 \| iex` 설치 후 1회 `agy` 로그인) `statusLine` JSON을 Windows 내장 ConPTY(`win_conpty.py`)로 콘솔 창 없이 조회 (토큰 소모 0, 이메일 해시로 계정 분리) | `agy` 미설치 시 구버전 로컬 `language_server` Connect RPC 폴백 + `last_gemini_usage.json` 캐시 |
| **Codex** | `codex app-server` JSON-RPC(`account/rateLimits/read`, 숨김 창 실행). `CODEX_BINARY` → PATH `codex.exe` → 데스크톱 앱 → Windows Store(MSIX `OpenAI.Codex_*`) → npm 네이티브 `codex.exe` 순 자동 탐색 | 60초 메모리 캐시 + 실패 시 지수 백오프(30s→300s) + `last_codex_usage.json` 캐시 |

### Claude Code `statusLine` 실시간 연동 (권장)

`%USERPROFILE%\.claude\settings.json`에 `claude_statusline.py`를 등록하면 Claude Code가 응답할 때마다 API 추가 호출 없이 즉시 최신 5h/7d 사용률과 리셋 시각이 작업표시줄에 반영됩니다(한국어 CP949 콘솔 및 한글 경로 안전 지원).

```json
{
  "statusLine": {
    "type": "command",
    "command": "python \"C:\\path\\to\\claude_statusline.py\""
  }
}
```

---

## 설정 (`설정…` 창 및 `config.json`)

설정 파일 위치: `%APPDATA%\claude-usage-tray\config.json`

- `"services"` / `"service"`: 동시 표시할 서비스 목록(`["claude", "gemini", "codex"]`, 최소 1개)
- `"display_mode"`: 표시 항목 (`"both"` 5h+주간, `"session"` 5h만, `"weekly"` 주간만)
- `"bar_style"`: 위젯 스타일 (`"bar"` 막대바형, `"compact"` 컴팩트형)
- `"theme"`: 테마 (`"auto"` Windows 작업표시줄 테마 추종, `"light"`, `"dark"`)
- `"monitor"` / `"taskbar_x_offset"` / `"taskbar_y_offset"`: 대상 모니터(`"all"`, `"primary"`, `"secondary"`) 및 미세 좌표 오프셋
- `"crit_pct"`: 위험(빨강) 임계 퍼센트(기본 `95`)
- `"desktop_cache_check"` / `"gemini_poll_seconds"` / `"poll_seconds"`: 로컬 캐시 확인(20초) / Gemini 자동 조회(5분) / Claude API 폴백(15분) 주기

---

## 소스 실행, 빌드 및 자동 릴리즈

### 개발 환경 실행

```powershell
pip install -r requirements.txt
python taskbar.py
# 특정 서비스로 바로 시작:
python taskbar.py --service gemini
```

### Windows 단일 실행 파일(`LLMUsage.exe`) 로컬 빌드

```powershell
pip install -r requirements.txt pyinstaller
pyinstaller --clean LLMUsage.spec
```

빌드가 완료되면 `dist\LLMUsage.exe` 단일 파일이 생성됩니다(콘솔 창 없음, `combined_icon.ico` 및 브랜드 아이콘 내장).
또한 `.github/workflows/release-windows.yml`이 구성되어 있어 `v*` 태그를 푸시하면 GitHub Actions(`windows-latest`)가 단위 테스트(67개)와 `LLMUsage.exe` 빌드·릴리즈 첨부를 자동으로 수행합니다.

### 테스트 실행

Win32 의존부는 플랫폼 가드와 순수 로직 모듈로 분리되어 있어 Windows와 macOS 양쪽에서 전체 단위 테스트(67개)를 실행할 수 있습니다.

```bash
python -m unittest discover -s tests -v
```
