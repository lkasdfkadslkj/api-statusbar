# LLMUsage

**Claude**, **Gemini**(Google Antigravity), **Codex**(ChatGPT)의 5시간 / 7일(주간) 사용량과 리셋 남은 시간을 항상 보이는 곳(Windows 작업표시줄 / macOS 메뉴바)에 실시간으로 표시하는 데스크톱 위젯입니다.

운영체제별 네이티브 렌더링과 시스템 통합 방식이 완전히 달라 브랜치를 분리해 관리합니다.  
이 브랜치(`master`)는 프로젝트 전체 안내용 허브이며, 실제 소스 코드와 빌드 설정은 각 OS 브랜치에 있습니다.

| 플랫폼 | 브랜치 | 최신 릴리즈 | 다운로드 파일 |
| :--- | :---: | :---: | :--- |
| **Windows 10/11** | [`windows`](../../tree/windows) | [`v2.0.0`](../../releases/tag/v2.0.0) | `LLMUsage.exe` (단일 실행 파일) |
| **macOS** | [`macos`](../../tree/macos) | [`macos-v1.3.13`](../../releases/tag/macos-v1.3.13) | `LLMUsage-macos.zip` (`LLMUsage.app`) |

---

## Windows (`v2.0.0`)

Windows 10/11 작업표시줄 시계 왼쪽에 투명 픽셀 알파 오버레이(`WS_EX_LAYERED` + `UpdateLayeredWindow`)로 자연스럽게 얹히는 위젯입니다.

```
[막대바형]  [✳] 5h [════  ] 81%   [✦] 5h [══    ] 35%
                7d [══    ] 45%       7d [=     ] 18%

[컴팩트형]  [✳] 81%   [✦] 35%   [◎] 24%
                45%       18%       41%
```

- **주요 기능:**
  - **2가지 위젯 스타일 & 표시 항목**: 막대바형(`bar`) / 컴팩트형(`compact`)과 `5시간+주간` / `5시간만` / `주간만` 선택, Windows 시스템 라이트/다크 테마 자동 감지
  - **Windows 11 스타일 상단 플라이아웃 & 다중 모델 동시 표시**: 좌/우클릭으로 플라이아웃 카드를 열고, 닫히지 않는 체크박스로 `Claude`·`Gemini`·`Codex`를 복수 선택 (더블클릭: 단일 모델 순환 / 복수 모델 즉시 새로고침, 호버 툴팁 지원)
  - **통합 설정 GUI & 로그인 자동 실행**: 표시 항목, 스타일, 대상 모니터(`모든`/`주`/`보조`), X/Y 오프셋, 위험 색상 `%`, `HKCU\...\Run` 로그인 자동 실행, 갱신 주기 3종
  - **전체화면 & 자동 숨김 작업표시줄 대응**: 게임·유튜브 전체화면 진입 시 오버레이와 팝업 자동 숨김/복원(일반 창 최대화 시 유지), Per-Monitor DPI v2 및 500ms 위치 추적
- **코드:** [`windows` 브랜치](../../tree/windows)
- **다운로드:** [Releases](../../releases)에서 `v`로 시작하는 최신 릴리즈([`v2.0.0`](../../releases/tag/v2.0.0))의 **`LLMUsage.exe`** 다운로드

---

## macOS (`macos-v1.3.13`)

macOS 상단 메뉴바에 네이티브로 뜨는 트레이 아이콘(`NSStatusItem`, Core Text 고정폭 시스템 폰트 + Retina 알파 마스크)입니다.

```
✳ 15% 2%                        (단일 선택: Claude)
✳ 15% 2%  ✦ 13% 2%  ◎ 24% 41%   (복수 선택: 다중 모델 직렬 표시)
```

- **주요 기능:**
  - **다중 모델 동시 표시 & 닫히지 않는 체크박스 메뉴**: `모델 선택` 서브메뉴에서 `Claude`·`Gemini`·`Codex`를 복수 선택해 메뉴바에 나란히 표시 (더블클릭: 단일 모델 순환 / 복수 모델 즉시 새로고침)
  - **네이티브 AppKit 설정 창 & LaunchAgent 자동 실행**: 메뉴바 표시 항목(`5시간+주간`/`5시간만`/`주간만`), 로그인 시 자동 실행, 갱신 주기 3종 제어
  - **시스템 테마 vibrancy 자동 대응**: 다크/라이트 모드 자동 반전(`isTemplate`) 및 수동 라이트/다크 고정 지원
- **코드:** [`macos` 브랜치](../../tree/macos)
- **다운로드:** [Releases](../../releases)에서 `macos-v`로 시작하는 최신 릴리즈([`macos-v1.3.13`](../../releases/tag/macos-v1.3.13))의 **`LLMUsage-macos.zip`** 다운로드

---

## 공통 특징

- **트리플 모델(`Claude` · `Gemini` · `Codex`) 단일·복수 동시 표시:** 두 OS 모두 원하는 모델을 여러 개 동시에 띄우고, 리셋까지 남은 시간·구독 플랜·마지막 갱신 상태를 실시간 확인할 수 있습니다.
- **로컬 데이터 최우선, API 호출 최소화:**
  - **Claude:** Claude Code `statusLine`(`claude_statusline.py`), RunCat 캐시, Claude 데스크톱 앱 로컬 캐시(macOS 및 Windows 클래식·MSIX) 중 최신 샘플을 우선 읽어 API 호출 0회로 동작하며, CLI 자격 증명이 있을 때만 10분 경과 시 OAuth `/usage`로 안전하게 폴백합니다(429 쿨다운 준수).
  - **Gemini:** 공식 Antigravity CLI(`agy`)의 `statusLine` JSON을 macOS PTY / Windows ConPTY로 토큰 소모 없이 1순위 조회하며(이메일 해시로 계정 전환 분리), 미설치 시 로컬 `language_server` RPC로 폴백합니다.
  - **Codex:** 공식 `codex app-server` JSON-RPC(`account/rateLimits/read`)로 계정 사용률을 로컬 조회합니다(macOS 앱/CLI, Windows 데스크톱·MSIX·npm 자동 탐색, 60초 캐시 및 지수 백오프).
- **별도 로그인 불필요:** 이미 로그인된 Claude 데스크톱·Claude Code CLI, Antigravity(`agy`), Codex 앱/CLI의 세션을 그대로 재사용합니다.

자세한 설정 방법, `claude_statusline.py` 연동 및 빌드 가이드는 각 플랫폼 브랜치([`windows`](../../tree/windows), [`macos`](../../tree/macos))의 README를 참고해 주세요.
