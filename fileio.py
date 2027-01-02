"""fileio.py - 앱이 쓰는 파일 입출력 공용 함수(원자적 쓰기, 바뀐 때만 다시 읽는 JSON).

Windows Defender / 인덱서의 일시적 파일 잠금(PermissionError)을 고려해
os.replace 시 짧은 백오프 재시도를 수행한다.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

_REPLACE_BACKOFFS = (0.02, 0.05, 0.1)


def atomic_write(path: Path, data: bytes | str) -> None:
    """임시 파일에 다 쓴 뒤 닫고 rename(os.replace)으로 교체한다.

    Windows에서는 열린 파일 핸들이 남아 있으면 os.replace가 무조건 실패하므로
    fdopen 컨텍스트를 완전히 빠져나온 뒤에 교체한다.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        last_err: PermissionError | None = None
        for delay in (0.0, *_REPLACE_BACKOFFS):
            if delay > 0:
                time.sleep(delay)
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_err = exc
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


_json_cache: dict[str, tuple[tuple[int, int], object]] = {}


def read_json_cached(path: Path):
    """JSON 파일을 읽되, 마지막으로 읽은 뒤 바뀌지 않았으면(mtime_ns·크기 동일)
    다시 파싱하지 않고 앞서 읽은 값을 돌려준다.

    Windows NTFS에서도 안전한 (st_mtime_ns, st_size) 키를 사용한다.
    파일이 없거나 깨졌으면 OSError / ValueError 를 던진다.
    """
    st = path.stat()
    key = (st.st_mtime_ns, st.st_size)
    cache_key = str(path)
    hit = _json_cache.get(cache_key)
    if hit is not None and hit[0] == key:
        return hit[1]
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    _json_cache[cache_key] = (key, data)
    return data
