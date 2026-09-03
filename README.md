# api-statusbar (Windows)

Windows 작업표시줄에 **Claude** 및 **Gemini**의 5시간 / 7일(주간) 사용률과 잔여 리셋 시간을 실시간으로 표시하는 위젯.

```
Claude 5h [====      ] 30%
Claude 7d [==        ]  4%
```
또는
```
Gemini 5h [==        ] 18%
Gemini 7d [=         ]  3%
```

## 특징

- **Claude & Gemini 듀얼 지원:**
  - 우클릭 메뉴의 **'모델 전환하기'**로 `Claude ↔ Gemini` 간에 즉시 전환할 수 있습니다.
  - 전환 시 인메모리 캐시를 통해 0.002초 만에 깜빡임 없이 즉각 화면이 전환됩니다.
- **우클릭 메뉴 내 리셋 시간 확인:**
  - 우클릭 시 최상단에 현재 모델의 **5시간 및 7일(주간) 사용량과 남은 리셋 시간**이 실시간으로 표시됩니다. (예: `Claude 5시간: 100% (2시간 20분 후)`)
  - Claude와 Gemini 모두 지원합니다.
- **로컬 캐시 및 Language Server 연동 (API 호출 최소화):**
  - **Claude:** Claude 데스크톱 앱이 로컬에 남기는 사용량 캐시(`%APPDATA%\Claude\plan-usage-history.json`)를 우선 읽어 API 호출 0회로 동작하며, 앱 미실행 시에만 OAuth usage 엔드포인트로 안전하게 폴백합니다.
  - **Gemini:** Google Antigravity의 로컬 `language_server.exe`와 직접 통신하며, 실시간 갱신(`forceRefresh`)을 통해 구글 백엔드로부터 최신 쿼터를 즉시 동기화합니다.
- **별도 로그인 화면 없음:**
  - Claude: 이미 로그인된 Claude 데스크톱 앱 또는 Claude Code CLI(`~/.claude/.credentials.json`)의 자격증명을 재사용합니다.
  - Gemini: Antigravity IDE가 로그인되어 있으면 실행 중인 로컬 언어 서버를 자동 감지해 즉시 연동됩니다.
- **Windows 11 작업표시줄 완벽 대응:**
  - Win11에서 사라진 Deskband API 대신, 자체 topmost 오버레이 창을 작업표시줄 트레이 시계 왼쪽 좌표에 실시간 추적해 오차 없이 고정합니다. (듀얼 모니터 지원)

## 사용 전 준비

1. **Claude 사용 시:** Claude 데스크톱 앱(권장) 또는 Claude Code CLI(`claude`)에 먼저 로그인되어 있어야 합니다.
2. **Gemini 사용 시:** Google Antigravity IDE가 설치 및 로그인되어 실행 중이면 자동으로 감지됩니다.

## 실행 및 조작

1. [Releases](../../releases)에서 최신 릴리즈의 `ClaudeTaskbar.exe` 다운로드
2. 실행 시 작업표시줄 시계 왼쪽에 자동으로 배치됩니다.
3. **우클릭 메뉴 기능:**
   - **사용량 및 리셋 시간 확인**: 5시간 / 7일 리셋까지 남은 시간 확인
   - **모델 전환하기**: `Claude ↔ Gemini` 즉시 전환
   - **지금 새로고침**: 실시간 최신 사용량 강제 갱신
   - **설정 파일 열기**: `%APPDATA%\claude-usage-tray\config.json` 편집
   - **종료**: 위젯 종료

## 설정 (`config.json`)

`%APPDATA%\claude-usage-tray\config.json`에서 아래 설정을 변경할 수 있습니다:
- `"service"`: 기본 서비스 (`"claude"` 또는 `"gemini"`)
- `"taskbar_x_offset"` / `"taskbar_y_offset"`: 작업표시줄 위젯 미세 위치 조정
- `"monitor"`: `"all"` (모든 모니터), `"primary"`, `"secondary"`
- `"crit_pct"`: 위험(빨간색) 임계값 (%)

## 파일 구성

- `taskbar.py` — 메인. 작업표시줄 오버레이 UI, 메뉴 및 모델 전환
- `gemini_api.py` — Gemini 언어 서버 자동 탐색 및 Quota RPC 클라이언트
- `gemini_cache.py` — Gemini 사용량 로컬 디스크 캐시
- `desktop_cache.py` — Claude 데스크톱 앱 로컬 캐시 파서
- `usage_api.py` — Claude OAuth usage API 폴백 클라이언트
- `config.py` — 설정 로드/저장 및 캐시 관리
- `widget.py`, `tray.py` — 대체 UI(플로팅 위젯 / 트레이 아이콘)
