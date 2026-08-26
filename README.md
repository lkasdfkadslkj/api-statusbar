# api-statusbar

Claude 구독 플랜(Pro/Max)의 5시간 / 주간 세션 사용량을 항상 보이는 곳
(작업표시줄 / 메뉴바)에 실시간으로 보여주는 위젯. Claude Code CLI, 데스크톱 앱,
웹 채팅을 가리지 않는 계정 전체 사용량이다. 운영체제별로 구현이 완전히 달라서
브랜치를 분리해 관리한다. 이 브랜치(`master`)는 코드가 없는 안내용 브랜치이고,
실제 코드와 실행 파일은 아래 두 브랜치에 있다.

## Windows

작업표시줄 시계 왼쪽에 붙는 오버레이 창.

```
Claude 5h [====      ] 30%
Claude 7d [==        ]  4%
```

- 코드: [`windows` 브랜치](../../tree/windows)
- 실행 파일: [Releases](../../releases)에서 태그가 `v`로 시작하는 최신 릴리즈의
  `ClaudeTaskbar.exe` 다운로드 (예: [v1.1.3](../../releases/tag/v1.1.3))

## macOS

메뉴바에 뜨는 진짜 트레이 아이콘(NSStatusItem). 오버레이가 아니다.

```
✳ 15%  2%
```

- 코드: [`macos` 브랜치](../../tree/macos)
- 실행 파일: [Releases](../../releases)에서 태그가 `macos-v`로 시작하는 최신 릴리즈의
  `ClaudeUsage-macos.zip` 다운로드 (예: [macos-v1.1.1](../../releases/tag/macos-v1.1.1))

## 공통

두 버전 모두 Pro/Max 구독자용이며, API 크레딧이 아니라 `/usage` 화면과 동일한
5시간/주간 세션 한도를 보여준다. Claude 데스크톱 앱이나 Claude Code CLI에 이미
로그인돼 있으면 별도 로그인 없이 그 자격증명을 재사용한다. 자세한 사용법은 각
브랜치의 README를 참고.
