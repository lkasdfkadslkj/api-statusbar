# LLMUsage (Windows)

Windows 작업표시줄에 **Claude**, **Gemini**, **Codex**의 5시간 / 7일(주간) 사용률과 잔여 리셋 시간을 실시간으로 표시하는 위젯.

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

- **Claude / Gemini / Codex 지원:**
  - 우클릭 메뉴의 **'모델 전환하기'**에 커서를 올리면 열리는 하위 메뉴에서 `Claude`, `Gemini`, `Codex`를 바로 선택할 수 있습니다. 현재 선택된 서비스에는 표시가 붙습니다.
  - 전환 시 인메모리 캐시를 통해 0.002초 만에 깜빡임 없이 즉각 화면이 전환됩니다.
- **우클릭 메뉴 내 리셋 시간 확인:**
  - 우클릭 시 최상단에 현재 모델의 **5시간 및 7일(주간) 사용량과 남은 리셋 시간**이 실시간으로 표시됩니다. (예: `Claude 5시간: 100% (2시간 20분 후)`)
  - Claude, Gemini, Codex 모두 지원합니다. Claude 데스크톱 캐시에는 리셋 시각이 없어 해당 캐시를 표시할 때는 남은 시간을 생략합니다.
- **로컬 캐시 및 Language Server 연동 (API 호출 최소화):**
  - **Claude:** Claude 데스크톱 앱이 로컬에 남기는 사용량 캐시(`%APPDATA%\Claude\plan-usage-history.json`)를 우선 읽어 API 호출 0회로 동작하며, 앱 미실행 시에만 OAuth usage 엔드포인트로 폴백합니다. 이 엔드포인트만 실제 429(rate limit) 위험이 있어 `poll_seconds`(기본 15분, 최소 600초 권장)로 안전하게 스로틀합니다. 참고로 데스크톱 앱 자체도 이 엔드포인트를 15분 간격(벽시계 정렬)으로만 폴링하므로, 로컬 캐시를 아무리 자주 읽어도 원본 데이터가 15분보다 신선할 수는 없습니다.
  - **Gemini:** Google Antigravity의 로컬 `language_server.exe`(127.0.0.1)와 직접 통신합니다. 외부 API 호출이 아니라 429 위험이 없어 `fast_poll_seconds`(기본 60초)마다 갱신하며, 모델 전환 시에는 항상 즉시(`forceRefresh`) 동기화됩니다.
  - **Codex:** 공식 `codex app-server`를 로컬 subprocess로 띄워 `account/rateLimits/read`를 조회합니다. 이것도 로컬 호출이라 429 위험이 없어 `fast_poll_seconds`(기본 60초)마다 갱신하며, 수동 새로고침도 지원합니다. 실패하면 마지막 성공값을 흐리게 유지하고 60초 후 재시도합니다.
- **별도 로그인 화면 없음:**
  - Claude: 이미 로그인된 Claude 데스크톱 앱 또는 Claude Code CLI(`~/.claude/.credentials.json`)의 자격증명을 재사용합니다.
  - Gemini: Antigravity IDE가 로그인되어 있으면 실행 중인 로컬 언어 서버를 자동 감지해 즉시 연동됩니다.
  - Codex: 설치된 Codex의 ChatGPT 로그인 세션을 재사용합니다. 위젯은 인증 토큰을 직접 읽거나 저장하지 않습니다.
- **Windows 11 작업표시줄 완벽 대응:**
  - Win11에서 사라진 Deskband API 대신, 자체 topmost 오버레이 창을 작업표시줄 트레이 시계 왼쪽 좌표에 실시간 추적해 오차 없이 고정합니다. (듀얼 모니터 지원)

## 사용 전 준비

1. **Claude 사용 시:** Claude 데스크톱 앱(권장) 또는 Claude Code CLI(`claude`)에 먼저 로그인되어 있어야 합니다.
2. **Gemini 사용 시:** Google Antigravity IDE가 설치 및 로그인되어 실행 중이면 자동으로 감지됩니다.

3. **Codex 사용 시:** Codex 데스크톱 앱 또는 CLI를 설치하고 ChatGPT 계정으로 로그인하세요. 로그인이 인식되지 않으면 터미널에서 `codex login`을 실행하세요. API 키 전용 로그인은 구독 사용량 조회 대상이 아닙니다.
   - PATH의 `codex.exe`, Windows 데스크톱 설치 경로, npm 설치본 순으로 자동 탐색합니다.
   - `CODEX_HOME`을 지정했다면 해당 환경의 로그인 세션을 사용합니다.
   - 기본 `codex` 한도의 **사용한 비율**을 표시합니다. 서버가 5시간/7일 창을 제공하지 않으면 해당 줄은 `--`로 표시하며, 다른 기간이나 모델별 한도를 대신 표시하지 않습니다.

## 실행 및 조작

1. [Releases](../../releases)에서 최신 릴리즈의 `LLMUsage.exe` 다운로드
2. 실행 시 작업표시줄 시계 왼쪽에 자동으로 배치됩니다.
3. **우클릭 메뉴 기능:**
   - **사용량 및 리셋 시간 확인**: 5시간 / 7일 리셋까지 남은 시간 확인
   - **모델 전환하기**: 커서를 올려 `Claude` / `Gemini` / `Codex` 중 직접 선택
   - **지금 새로고침**: 실시간 최신 사용량 강제 갱신
     - Claude: 데스크톱 앱 캐시가 신선하면(60분 이내) 그 로컬 파일만 다시 읽습니다(API 호출 0회, 429 무관). 캐시가 없거나 오래됐을 때만 `/usage`를 직접 호출하며, 시작·모델 전환·자동·수동 조회가 같은 락과 호출 제한을 공유합니다. 설정된 API 호출 간격이나 429 쿨다운이 남아 있으면 호출을 건너뛰고 "대기중 N분"만 표시합니다.
     - Gemini/Codex: 로컬 프로세스/로컬 서버 호출이라 429 위험이 없습니다.
   - **설정 파일 열기**: `%APPDATA%\claude-usage-tray\config.json` 편집
   - **종료**: 위젯 종료

## 설정 (`config.json`)

`%APPDATA%\claude-usage-tray\config.json`에서 아래 설정을 변경할 수 있습니다:
- `"service"`: 기본 서비스 (`"claude"`, `"gemini"`, `"codex"`)
- `"taskbar_x_offset"` / `"taskbar_y_offset"`: 작업표시줄 위젯 미세 위치 조정
- `"monitor"`: `"all"` (모든 모니터), `"primary"`, `"secondary"`
- `"crit_pct"`: 위험(빨간색) 임계값 (%)

## 파일 구성

- `taskbar.py` — 메인. 작업표시줄 오버레이 UI, 메뉴 및 모델 전환
- `codex_api.py` — Codex App Server 조회 및 별도 사용량 캐시(`last_codex_usage.json`)
- `gemini_api.py` — Gemini 언어 서버 자동 탐색 및 Quota RPC 클라이언트
- `gemini_cache.py` — Gemini 사용량 로컬 디스크 캐시
- `desktop_cache.py` — Claude 데스크톱 앱 로컬 캐시 파서
- `usage_api.py` — Claude OAuth usage API 폴백 클라이언트
- `config.py` — 설정 로드/저장 및 캐시 관리
- `widget.py`, `tray.py` — 대체 UI(플로팅 위젯 / 트레이 아이콘)

## 소스 실행 및 검증

```powershell
python -m pip install -r requirements.txt
python taskbar.py
python -m unittest discover -s tests -v
```

실행 파일 빌드(빌드 도구: `python -m pip install pyinstaller`):

```powershell
python -m PyInstaller --onefile --noconsole --name LLMUsage taskbar.py
```

결과는 `dist/LLMUsage.exe`입니다. 기존 실행 파일을 종료한 뒤 새 파일을 실행하고 우클릭 → **모델 전환하기**로 Codex를 선택하세요.

Codex 연동 규격: [공식 App Server 문서](https://learn.chatgpt.com/docs/app-server).
