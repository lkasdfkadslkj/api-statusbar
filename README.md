# api-statusbar

macOS 메뉴바에 **Claude / Gemini / ChatGPT(Codex)**의 5시간 / 주간 사용률을 실시간으로 표시하는 위젯.

```
✳ 15%  2%   (Claude 모드)
✦ 13%  2%   (Gemini 모드)
```

메뉴바 배경색에 맞춰 아이콘 색이 자동(또는 수동)으로 반전되는 투명 배경 아이콘. 좌측부터 브랜드 글리프(Claude 스파클 / Gemini 별), 5시간 사용률, 주간 사용률.

## 특징

- **Claude & Gemini 멀티 모델 지원**: 
  - **아이콘 더블클릭**: 상단 메뉴바 아이콘을 더블클릭하면 `Claude → Gemini → Codex → Claude`가 즉시 전환됩니다 (1회 클릭 시 상세 메뉴 표시).
  - 트레이 메뉴의 **"모델 선택"** 탭에서도 언제든 전환 가능.
- **Claude 플랜 사용량 추적**:
  - Pro / Max 구독자 사용 가능 (`/usage` 화면과 동일한 5시간/주간 사용률).
  - Claude 데스크톱 앱이 실행 중이면 로컬 캐시(`~/Library/Application Support/Claude/plan-usage-history.json`)를 읽어 API 호출 없이 0회 요청으로 동작.
  - 앱이 꺼져 캐시가 오래되면(기본 60분) 공식 OAuth usage 엔드포인트를 직접 조회하며 `Retry-After` 준수.
- **Gemini (Antigravity) 쿼터 사용량 추적**:
  - Antigravity 로컬 언어 서버(`LanguageServerService`)와 연동하여 5시간 및 주간 쿼터 사용량(%)을 실시간 표시.
  - 리셋까지 남은 시간(예: `3시간 45분 후`, `6일 22시간 후`)을 메뉴 툴팁 및 서브텍스트로 상세 안내.
  - 지수 백오프(Exponential Backoff) 및 다단계 로컬 캐싱을 적용해 통신 지연이나 일시 단절 시에도 깜빡임이나 UI 프리징 없이 안전하게 동작.
- **네이티브 macOS 메뉴바 렌더링**:
  - pystray(pyobjc/AppKit) 기반의 고정폭(Tabular) 시스템 폰트 및 Retina 고해상도 알파 마스크 렌더링.
  - 다크 모드 / 라이트 모드 자동 감지(vibrancy 지원) 및 테마 고정(라이트/다크) 지원.

## 사용 전 준비

### Claude 모드
1. **Claude 데스크톱 앱** 설치 및 로그인 (권장: 로컬 캐시 우선 읽기 모드).
2. 또는 **Claude Code CLI** 로그인 (`claude` 로그인 자격증명 재사용).

### Gemini 모드
- **Google Antigravity**가 설치 및 실행되어 있으면 별도 설정 없이 로컬 프로세스를 자동 탐지하여 사용량을 조회합니다.

## 실행 (macOS)

1. [Releases](../../releases)에서 태그가 `macos-v`로 시작하는 최신 릴리즈의 `ClaudeUsage-macos.zip` 다운로드 후 압축 해제, `ClaudeUsage.app`을 Applications 폴더로 옮겨 실행 — 메뉴바에 바로 뜹니다(Dock 아이콘 없음).
   * 최초 실행 시 서명되지 않은 앱 경고가 뜨면 `우클릭 → 열기`.
2. 직접 소스에서 실행:
   ```bash
   pip install -r requirements.txt
   python tray.py
   ```
3. `.app` 번들을 직접 빌드하려면:
   ```bash
   pyinstaller ClaudeUsage.spec
   ```
   결과물은 `dist/ClaudeUsage.app`.

설정 파일은 `~/Library/Application Support/claude-usage-tray/config.json`에서 관리됩니다 (서비스 선택, 테마, 폴링 주기 등).

## 파일 구성

- `tray.py` — 메인 macOS 메뉴바 트레이 아이콘 (pystray) 및 UI/이벤트 제어
- `gemini_api.py` — Gemini 5시간/주간 쿼터 조회 모듈 (Antigravity 로컬 LanguageServer RPC 연동)
- `gemini_cache.py` — Gemini 사용량 로컬 캐시 관리
- `desktop_cache.py` — Claude 데스크톱 앱 로컬 캐시 판독
- `usage_api.py` — Claude OAuth usage API 폴백 클라이언트
- `token_store.py` — Claude 자격증명 기반 OAuth 토큰 관리
- `config.py` — 설정 로드/저장 관리
- `sparkle_source.png` / `gemini_source.png` — 메뉴바 렌더링용 브랜드 아이콘 알파 마스크
- `icon_gemini_50_50_black_gemini_bg.icns` — macOS 앱 번들 아이콘

## Codex 모드

- Codex 앱 또는 CLI에서 ChatGPT 구독 계정으로 로그인하면 자동으로 연결됩니다.
- 공식 `codex app-server`의 `account/rateLimits/read`로 **Codex 5시간 / 7일 사용률**을 읽습니다. 일반 ChatGPT 대화 메시지 한도나 API 과금 사용량과는 다릅니다.
- `usedPercent`를 표시하며 리셋까지 남은 시간과 구독 플랜은 메뉴에서 확인할 수 있습니다. 제공되지 않는 한도는 `--`로 표시합니다.
- 60초 메모리 캐시와 오류 시 최대 5분 재시도 간격을 적용합니다. 마지막 수치가 남아 있어도 조회 실패는 툴팁에 표시됩니다.
- 인증과 갱신은 설치된 Codex에 위임하며 이 앱은 토큰을 읽거나 저장하지 않습니다. 모델 호출이나 대화 생성은 하지 않습니다.
- CLI 경로는 PATH와 `/Applications`, `~/Applications`의 Codex/ChatGPT 앱에서 찾습니다. 필요한 경우 `CODEX_BINARY`에 실행 파일 경로를 지정할 수 있습니다.
- `openai.svg`를 변환한 `openai_source.png`를 기존 아이콘과 동일한 알파 마스크 방식으로 렌더링합니다.

로컬 실행 (배포/앱 설치 없음):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python tray.py --service codex
```

종료는 메뉴바 아이콘의 **종료** 메뉴를 사용합니다. `--service` 선택은 기존 설정 파일에 저장됩니다.
조회 모듈만 확인하려면 `.venv/bin/python codex_api.py`를 실행합니다.

공식 프로토콜: https://learn.chatgpt.com/docs/app-server#6-rate-limits-chatgpt

Claude 상세 메뉴와 툴팁은 크레딧 대신 플랜을 표시합니다. `~/.claude.json`의 계정 메타데이터를 읽으며, 데스크톱 캐시의 조직과 일치하는 경우에만 플랜을 연결합니다. 정보가 없거나 조직이 다르면 `확인 불가`로 표시합니다.

Gemini 상세 메뉴는 Antigravity의 `GetUserStatus`에서 반환하는 구독 이름(예: Google AI Pro)을 표시합니다. 플랜 정보를 읽을 수 없으면 `확인 불가`로 표시하며 쿼터 표시는 유지합니다. Codex의 플랜 줄은 `ChatGPT 플랜: Plus` 형식입니다.
