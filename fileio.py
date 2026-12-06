"""fileio.py - 앱이 쓰는 파일 입출력 공용 함수(원자적 쓰기, 바뀐 때만 다시 읽는 JSON)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def atomic_write(path: Path, data: bytes | str) -> None:
    """임시 파일에 다 쓴 뒤 rename 으로 교체한다. 중간에 죽어도 기존 파일은 그대로 남고,
    mkstemp 로 만든 파일이라 권한은 소유자만 읽고 쓰는 0600 이다."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


_json_cache: dict[str, tuple[tuple[int, int, int], object]] = {}


def read_json_cached(path: Path):
    """JSON 파일을 읽되, 마지막으로 읽은 뒤 바뀌지 않았으면(수정 시각·크기·inode 동일)
    다시 파싱하지 않고 앞서 읽은 값을 돌려준다. 앱이 20초마다 같은 파일을 여러 번 읽기
    때문이다. 돌려준 값은 여러 호출이 함께 쓰므로 고치지 말 것.
    파일이 없거나 깨졌으면 OSError / ValueError 를 던진다."""
    st = path.stat()
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _json_cache.get(str(path))
    if hit is not None and hit[0] == key:
        return hit[1]
    data = json.loads(path.read_text(encoding="utf-8"))
    _json_cache[str(path)] = (key, data)
    return data
