"""Claude Code가 저장한 계정 메타데이터에서 플랜만 읽는다. 인증 토큰 접근 없음."""
from __future__ import annotations

from pathlib import Path

import fileio

ACCOUNT_PATH = Path.home() / '.claude.json'
PLAN_NAMES = {
    'claude_free': 'Free',
    'claude_pro': 'Pro',
    'claude_max': 'Max',
    'claude_team': 'Team',
    'claude_enterprise': 'Enterprise',
}


def read_plan(organization_id: str | None = None) -> str | None:
    try:
        # ~/.claude.json 은 수백 KB 라 바뀌었을 때만 다시 파싱한다.
        data = fileio.read_json_cached(ACCOUNT_PATH)
        account = data.get('oauthAccount') if isinstance(data, dict) else None
        if not isinstance(account, dict):
            return None
        # Desktop과 CLI가 다른 조직을 사용하면 CLI 플랜을 Desktop 사용량에 붙이지 않는다.
        if organization_id is not None and account.get('organizationUuid') != organization_id:
            return None
        kind = account.get('organizationType')
        return PLAN_NAMES.get(kind) if isinstance(kind, str) else None
    except (OSError, ValueError):
        return None
