# LLMUsage (Windows 작업표시줄 사용량 오버레이)

Claude · Gemini · ChatGPT Codex의 **5시간 / 주간 사용량**을 Windows 10/11 작업표시줄(트레이 시계 왼쪽)에 **완전 투명 픽셀 알파 오버레이**로 실시간 표시합니다.

> macOS 메뉴바 버전은 [`macos`](../../tree/macos) 브랜치를 참고하세요.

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
  - **호버 툴팁**: 마우스를 올리면 모델별 리셋 남은 시간, 플랜, 마지막 갱신 시각을 요약해 보여줍니다.
- **전체화면 & 자동 숨김 작업표시줄 자동 대응**
  - 유튜브 전체화면(`F`), 게임, 영상 재생 등 실제 전체화면 앱 진입 시 오버레이를 자동으로 숨기고 종료 시 즉시 복원합니다(일반 창 최대화 시에는 숨기지 않음).
  - 다중 모니터(Per-Monitor DPI v2) 및 500ms 위치 추적을 지원합니다.
- **통합 설정 GUI & Windows 로그인 시 자동 실행**
  - 플라이아웃의 `설정…`에서 표시 항목, 위젯 스타일, 대상 모니터(`모든/주/보조`), X/Y 오프셋, 위험 색상 `%`, `HKCU\...\Run` 로그인 자동 실행, 갱신 주기 3종을 한 번에 설정할 수 있습니다.

---

## 서비스별 데이터 소스

| 서비스 | 1순위 조회 경로 | 폴백 / 캐시 |
| :--- | :--- | :--- |
| **Claude** | `claude_statusline.py` 실시간 캐시(`%APPDATA%\claude-usage-tray\claude_code_usage.json`), RunCat 캐시(`~/.claude/runcat-usage.json`), Claude 데스크톱 캐시(클래식 `%APPDATA%\Claude\`, 최신 MSIX `%LOCALAPPDATA%\Claude-Data\anthropicpbc.claude_*\`, 구 MSIX `%LOCALAPPDATA%\Packages\AnthropicPBC.Claude_*\LocalCache\Roaming\Claude\`) 중 최신값 (API 호출 0회) | 10분 경과 또는 수동 새로고침 시 Anthropic OAuth `/api/oauth/usage` 조회 (429 쿨다운 준수, `last_usage.json` 복원) |
| **Gemini** | 공식 Antigravity CLI(`agy`, `irm https://antigravity.google/cli/install.ps1 \| iex` 설치 후 1회 로그인) `statusLine` JSON을 Windows 내장 ConPTY(`win_conpty.py`)로 콘솔 창 없이 조회 (토큰 소모 0, 이메일 해시로 계정 분리) | `agy` 미설치 시 구버전 로컬 `language_server` Connect RPC 폴백 + `last_gemini_usage.json` 캐시 |
| **Codex** | `codex app-server` JSON-RPC(`account/rateLimits/read`, 숨김 창 실행) | 60초 메모리 캐시 + 실패 시 지수 백오프(30s→300s) + `last_codex_usage.json` 캐시 |

### Claude Code `statusLine` 실시간 연동 (권장)

`%USERPROFILE%\.claude\settings.json`에 `claude_statusline.py`를 등록하면 Claude Code가 응답할 때마다 API 추가 호출 없이 즉시 최신 5h/7d 사용률과 리셋 시각이 작업표시줄에 반영됩니다.

```json
{
  "statusLine": {
    "type": "command",
    "command": "python \"C:\\path\\to\\claude_statusline.py\""
  }
}
```

---

## 실행 및 단일 EXE 빌드

### 개발 환경 실행

```powershell
pip install -r requirements.txt
python taskbar.py
# 특정 서비스로 바로 시작:
python taskbar.py --service gemini
```

### Windows 단일 실행 파일(`LLMUsage.exe`) 빌드

```powershell
pip install -r requirements.txt pyinstaller
pyinstaller LLMUsage.spec
```

빌드가 완료되면 `dist\LLMUsage.exe` 단일 파일이 생성됩니다(콘솔 창 없음, `combined_icon.ico` 및 브랜드 아이콘 내장).

---

## 테스트 실행

Win32 의존부는 플랫폼 가드와 순수 기하학/로직 모듈로 분리되어 있어 Windows와 macOS 양쪽에서 전체 단위 테스트를 실행할 수 있습니다.

```bash
python -m unittest discover -s tests -v
```
