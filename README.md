# LLMUsage

**Claude**, **Gemini**(Google Antigravity), **Codex**(ChatGPT)의 5시간 / 7일(주간) 사용량을 항상 보이는 곳(작업표시줄 / 메뉴바)에 실시간으로 표시하는 위젯.

운영체제별로 구현 방식과 UI 형태가 완전히 달라서 브랜치를 분리하여 관리합니다.  
이 브랜치(`master`)는 프로젝트 전체 안내용 브랜치이며, 실제 코드와 실행 파일은 아래 두 브랜치에 있습니다.

---

## Windows

Windows 11 작업표시줄 시계 왼쪽에 깔끔하게 고정되는 오버레이 위젯.

```
Claude 5h [====      ] 30%
Claude 7d [==        ]  4%
```
또는
```
Gemini 5h [==        ] 18%
Gemini 7d [=         ]  3%
```

- **주요 기능:**
  - `Claude ↔ Gemini ↔ Codex` 실시간 모델 전환 (우클릭 메뉴 내 '모델 전환하기')
  - 우클릭 메뉴 상단에서 5시간 / 7일 리셋까지 남은 시간 실시간 확인
  - 듀얼 모니터 지원 및 Windows 11 작업표시줄 위치 자동 추적
- **코드:** [`windows` 브랜치](../../tree/windows)
- **실행 파일:** [Releases](../../releases)에서 태그가 `v`로 시작하는 최신 릴리즈의 `LLMUsage.exe` 다운로드

---

## macOS

macOS 상단 메뉴바에 네이티브로 뜨는 트레이 아이콘(NSStatusItem).

```
✳ 15%  2%   (Claude 모드)
✦ 13%  2%   (Gemini 모드)
```

- **주요 기능:**
  - 메뉴바 아이콘 더블클릭 또는 메뉴를 통한 `Claude ↔ Gemini ↔ Codex` 즉시 전환
  - 트레이 메뉴에서 리셋까지 남은 시간, 사용률 및 구독 플랜 상세 확인
  - 다크 모드 / 라이트 모드 투명도 및 Retina 고해상도 알파 마스크 자동 지원
- **코드:** [`macos` 브랜치](../../tree/macos)
- **실행 파일:** [Releases](../../releases)에서 태그가 `macos-v`로 시작하는 최신 릴리즈의 `LLMUsage-macos.zip` 다운로드

---

## 공통 특징

- **트리플 모델(Claude & Gemini & Codex) 지원:** 두 운영체제 모두 세 서비스 간 원클릭 전환과 실시간 잔여 리셋 시간 표시를 지원합니다.
- **로컬 통신 최우선, API 호출 최소화:**
  - **Claude:** 데스크톱 앱이 로컬에 남기는 사용량 캐시를 우선 읽어 서버 요청 없이 0회 호출로 동작하며, 앱 미실행 시에만 OAuth usage 엔드포인트로 안전하게 폴백합니다.
  - **Gemini:** Google Antigravity의 로컬 Language Server와 직접 통신하여 실시간 사용량을 즉각 동기화합니다.
  - **Codex:** 공식 `codex app-server`와 로컬 통신하여 계정 사용률을 조회합니다.
- **별도 로그인 불필요:** 이미 로그인된 Claude 데스크톱 앱·Claude Code CLI, Google Antigravity, 또는 Codex 앱/CLI의 로그인 세션을 그대로 감지해 재사용합니다. 위젯은 인증 토큰을 직접 저장하거나 외부로 전송하지 않습니다.

자세한 설정 방법 및 빌드 가이드는 각 브랜치의 README를 참고해 주세요.
