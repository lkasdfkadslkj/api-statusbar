# api-statusbar

Windows 작업표시줄에 Claude 5시간/주간 사용률을 표시하는 위젯.

```
Claude 5h [====      ] 30%
Claude 7d [==        ]  4%
```

## 동작 방식

데이터는 두 단계로 가져온다.

1. **1순위 — 데스크톱 앱 로컬 캐시** (`desktop_cache.py`)
   Claude 데스크톱 앱이 실행 중이면 `%APPDATA%\Claude\plan-usage-history.json`에
   5분마다 사용률을 자동 기록한다. 이 파일을 읽기만 하면 되므로 API 호출이 없다.
2. **폴백 — `/usage` 엔드포인트** (`usage_api.py`)
   데스크톱 앱이 꺼져 있어 캐시가 오래되면(기본 20분) `api.anthropic.com`의
   OAuth usage 엔드포인트를 직접 조회한다(`~/.claude/.credentials.json`의 토큰 사용).
   너무 자주 부르면 429가 나므로 기본 15분 간격.

## 실행

```powershell
pip install -r requirements.txt
python taskbar.py
```

우클릭 메뉴로 새로고침 / 설정 파일 열기 / 종료.
설정은 `%APPDATA%\claude-usage-tray\config.json`.

## 빌드 (단일 exe)

```powershell
pyinstaller --onefile --noconsole --name ClaudeTaskbar --clean taskbar.py
```

## 파일 구성

- `taskbar.py` — 메인. 작업표시줄에 겹쳐지는 오버레이 창
- `desktop_cache.py` — 1순위 데이터 소스
- `usage_api.py` — 폴백 데이터 소스
- `config.py` — 설정 로드/저장, 캐시 파일
- `widget.py`, `tray.py` — 대체 UI(플로팅 위젯 / 트레이 아이콘)
