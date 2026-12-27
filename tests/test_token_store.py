from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import token_store


def _http_error(code: int, body: dict | str) -> urllib.error.HTTPError:
    raw = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body.encode("utf-8")
    return urllib.error.HTTPError(
        token_store.TOKEN_URL, code, "Error", {}, io.BytesIO(raw)
    )


class TokenStoreRefreshTests(unittest.TestCase):
    def setUp(self):
        token_store._dead_refresh_tokens.clear()
        self.addCleanup(token_store._dead_refresh_tokens.clear)

    def test_invalid_grant_400_clears_cache_skips_form_retry_and_guides_relogin(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            cache_path.write_text(json.dumps({
                "accessToken": "old-access",
                "refreshToken": "dead-rt",
                "expiresAt": int((time.time() - 3600) * 1000),
            }), encoding="utf-8")

            err = _http_error(400, {"error": "invalid_grant", "error_description": "Refresh token expired"})
            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=None), \
                 patch.object(token_store, "_from_keychain", return_value=None), \
                 patch.object(token_store, "_post", side_effect=err) as mock_post:
                with self.assertRaises(token_store.AuthError) as ctx:
                    token_store.get_access_token()

                self.assertIn("claude auth login", str(ctx.exception))
                self.assertEqual(mock_post.call_count, 1)
                self.assertFalse(cache_path.exists())

                # 캐시가 정리됐으므로 다음 호출은 네트워크 요청 없이 즉시 로그인 안내
                with self.assertRaises(token_store.AuthError) as ctx2:
                    token_store.get_access_token()
                self.assertIn("claude auth login", str(ctx2.exception))
                self.assertEqual(mock_post.call_count, 1)

    def test_dead_keychain_refresh_token_is_not_retried_until_new_login(self):
        expired = {
            "accessToken": "old-access",
            "refreshToken": "dead-kc-rt",
            "expiresAt": time.time() - 3600,
        }
        fresh_login = {
            "accessToken": "fresh-access",
            "refreshToken": "new-kc-rt",
            "expiresAt": time.time() + 7200,
        }
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            err = _http_error(400, {"error": "invalid_grant"})
            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=None), \
                 patch.object(token_store, "_from_keychain", return_value=expired), \
                 patch.object(token_store, "_post", side_effect=err) as mock_post:
                with self.assertRaises(token_store.AuthError):
                    token_store.get_access_token()
                with self.assertRaises(token_store.AuthError):
                    token_store.get_access_token()
                # 동일한 죽은 refresh 토큰으로 반복 요청하지 않아야 함
                self.assertEqual(mock_post.call_count, 1)

            # 사용자가 claude auth login으로 새 토큰을 받으면 즉시 복구
            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=None), \
                 patch.object(token_store, "_from_keychain", return_value=fresh_login), \
                 patch.object(token_store, "_post") as mock_post:
                self.assertEqual(token_store.get_access_token(), "fresh-access")
                mock_post.assert_not_called()

    def test_dead_cache_falls_back_to_working_keychain_refresh_token(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            cache_path.write_text(json.dumps({
                "accessToken": "stale-cache-access",
                "refreshToken": "dead-cache-rt",
                "expiresAt": int((time.time() - 100) * 1000),
            }), encoding="utf-8")
            keychain_tok = {
                "accessToken": "older-kc-access",
                "refreshToken": "live-kc-rt",
                "expiresAt": time.time() - 500,
            }
            calls = []

            def fake_post(body, content_type):
                calls.append((body["refresh_token"], content_type))
                if body["refresh_token"] == "dead-cache-rt":
                    raise _http_error(400, {"error": "invalid_grant"})
                return {
                    "access_token": "new-access-from-kc",
                    "refresh_token": "rotated-rt",
                    "expires_in": 3600,
                }

            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=None), \
                 patch.object(token_store, "_from_keychain", return_value=keychain_tok), \
                 patch.object(token_store, "_post", side_effect=fake_post):
                self.assertEqual(token_store.get_access_token(), "new-access-from-kc")

            self.assertEqual(calls, [
                ("dead-cache-rt", "application/json"),
                ("live-kc-rt", "application/json"),
            ])
            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["refreshToken"], "rotated-rt")

    def test_non_grant_400_still_retries_form_encoded(self):
        expired = {
            "accessToken": "old",
            "refreshToken": "good-rt",
            "expiresAt": time.time() - 600,
        }
        calls = []

        def fake_post(body, content_type):
            calls.append(content_type)
            if content_type == "application/json":
                raise _http_error(400, {"error": "invalid_request"})
            return {"access_token": "form-ok", "expires_in": 3600}

        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=None), \
                 patch.object(token_store, "_from_keychain", return_value=expired), \
                 patch.object(token_store, "_post", side_effect=fake_post):
                self.assertEqual(token_store.get_access_token(), "form-ok")

        self.assertEqual(calls, ["application/json", "application/x-www-form-urlencoded"])


if __name__ == "__main__":
    unittest.main()
