# api-statusbar

Windows 작업표시줄 / macOS 메뉴바에 Claude 5시간 / 주간 사용률을 실시간으로 표시하는 위젯.

> 이 브랜치(`macos`)는 macOS 메뉴바 트레이 아이콘 버전이다. Windows 작업표시줄 오버레이
> 버전은 `windows` 브랜치를 참고.

```
✳ 15%  2%
```

메뉴바 배경색에 맞춰 아이콘 색이 자동(또는 수동)으로 반전되는 투명 배경 아이콘. 좌측부터
스파클 글리프, 5시간 사용률, 주간 사용률.

## 특징

- **Pro / Max 구독자도 사용 가능.** API 과금(usage-based billing) 계정 전용이 아니다.
  `console.anthropic.com`의 API 크레딧이 아니라, Claude Code CLI·Claude 앱이 쓰는
  구독 플랜의 5시간/주간 세션 한도(`/usage` 화면과 동일한 값)를 그대로 보여준다.
- **API 호출 없이 동작.** Claude 데스크톱 앱이 실행 중이면 이미 로컬에 남기고 있는
  사용량 캐시(Windows `%APPDATA%\Claude\plan-usage-history.json`, macOS
  `~/Library/Application Support/Claude/plan-usage-history.json`, 5분 주기 자동 갱신)를
  읽기만 한다. 별도로 서버에 요청을 보내지 않으므로 rate limit에 걸릴 일이 없다.
- **캐시가 없을 때만 안전하게 폴백.** 데스크톱 앱이 꺼져 있어 캐시가 오래되면
  (기본 20분) 그때만 공식 OAuth usage 엔드포인트를 직접 조회한다. 이 경우도
  429 응답의 `Retry-After`를 그대로 준수해 재시도하므로 계정에 벌칙이 걸리지 않는다.
- **별도 로그인 불필요.** 이미 로그인된 Claude Code CLI(`~/.claude/.credentials.json`)의
  자격증명을 재사용한다. 토큰을 별도로 저장·외부 전송하지 않는다.
- Windows는 Win11에서 사라진 작업표시줄 툴바(Deskband) API 대신, 자체 topmost 오버레이
  창을 작업표시줄 시계 왼쪽 좌표에 실시간으로 추적해 붙이는 방식으로 렌더링한다
  (`windows` 브랜치, [taskbar.py](taskbar.py)).
- macOS는 오버레이 없이 pystray(pyobjc/AppKit)로 진짜 메뉴바 아이콘(NSStatusItem)을
  띄운다 ([tray.py](tray.py)).

## 사용 전 준비

이 위젯은 자체 로그인 화면이 없다. 아래 둘 중 하나가 먼저 로그인돼 있어야 한다.

1. **Claude 데스크톱 앱**을 설치하고 로그인해 둔다(권장). 이 경우 위젯은 앱이 이미
   남기는 로컬 캐시를 읽기만 하므로 API 호출이 전혀 없다.
2. 데스크톱 앱이 없다면 **Claude Code CLI**에 로그인만 되어 있어도 동작한다
   (`claude` 실행 후 로그인). 이 경우 위젯은 15분 간격으로 usage 엔드포인트를
   직접 조회하는 폴백 모드로 동작한다.

## 실행 (macOS)

1. [Releases](../../releases)에서 태그가 `macos-v`로 시작하는 최신 릴리즈의
   `ClaudeUsage-macos.zip` 다운로드 후 압축 해제 (저장소 전체의 "Latest" 배지는
   Windows용 릴리즈에 붙어 있으므로 `releases/latest`가 아니라 `macos-` 태그를 찾을 것),
   `ClaudeUsage.app`을 Applications 폴더로 옮겨 실행 — 메뉴바에 바로 뜬다(Dock 아이콘 없음).
   최초 실행 시 서명되지 않은 앱 경고가 뜨면 우클릭 → 열기.
2. 직접 소스에서 실행하고 싶다면:
   ```bash
   pip install -r requirements.txt
   python tray.py
   ```
3. `.app` 번들을 직접 빌드하려면 저장소에 포함된 스펙 파일([ClaudeUsage.spec](ClaudeUsage.spec))을
   사용한다 — `Info.plist`에 `LSUIElement: 1`이 이미 설정돼 있어 Dock 아이콘 없이
   메뉴바에만 표시된다:
   ```bash
   pyinstaller ClaudeUsage.spec
   ```
   결과물은 `dist/ClaudeUsage.app`.

설정 파일은 `~/Library/Application Support/claude-usage-tray/config.json`
(폴링 주기, 경고 임계값 등 조정 가능).

## 파일 구성

- `tray.py` — 메인. macOS 메뉴바 트레이 아이콘 (pystray)
- `desktop_cache.py` — 1순위 데이터 소스(Claude 데스크톱 앱 로컬 캐시)
- `usage_api.py` — 폴백 데이터 소스(OAuth usage 엔드포인트)
- `config.py` — 설정 로드/저장, 캐시 파일
- `token_store.py` — `~/.claude/.credentials.json` 기반 OAuth 토큰 관리
