import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import token_store


def _http_error(code: int, payload: dict) -> urllib.error.HTTPError:
    body = json.dumps(payload).encode("utf-8")
    return urllib.error.HTTPError(
        token_store.TOKEN_URL, code, "ERR", hdrs=None, fp=io.BytesIO(body)
    )


class TokenStoreTests(unittest.TestCase):
    def setUp(self):
        token_store._dead_refresh_tokens.clear()

    def tearDown(self):
        token_store._dead_refresh_tokens.clear()

    def test_invalid_grant_skips_form_retry_and_clears_cache(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            cache_path.write_text(
                json.dumps(
                    {
                        "accessToken": "old-access",
                        "refreshToken": "dead-rt",
                        "expiresAt": int((time.time() - 600) * 1000),
                    }
                ),
                encoding="utf-8",
            )
            err = _http_error(400, {"error": "invalid_grant"})
            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=None), \
                 patch.object(token_store, "_post", side_effect=err) as mock_post:
                with self.assertRaises(token_store.AuthError):
                    token_store.get_access_token()
                # invalid_grant이면 form-encoded 재시도를 하지 않아야 함 (총 1회)
                self.assertEqual(mock_post.call_count, 1)
                self.assertFalse(cache_path.exists())

    def test_dead_credentials_refresh_token_not_retried_until_new_login(self):
        expired = {
            "accessToken": "old-access",
            "refreshToken": "dead-cred-rt",
            "expiresAt": time.time() - 3600,
        }
        fresh_login = {
            "accessToken": "fresh-access",
            "refreshToken": "new-cred-rt",
            "expiresAt": time.time() + 7200,
        }
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            err = _http_error(400, {"error": "invalid_grant"})
            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=expired), \
                 patch.object(token_store, "_post", side_effect=err) as mock_post:
                with self.assertRaises(token_store.AuthError):
                    token_store.get_access_token()
                with self.assertRaises(token_store.AuthError):
                    token_store.get_access_token()
                self.assertEqual(mock_post.call_count, 1)

            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=fresh_login), \
                 patch.object(token_store, "_post") as mock_post:
                self.assertEqual(token_store.get_access_token(), "fresh-access")
                mock_post.assert_not_called()

    def test_dead_cache_falls_back_to_working_credentials_refresh_token(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "token_cache.json"
            cache_path.write_text(
                json.dumps(
                    {
                        "accessToken": "stale-cache-access",
                        "refreshToken": "dead-cache-rt",
                        "expiresAt": int((time.time() - 100) * 1000),
                    }
                ),
                encoding="utf-8",
            )
            cred_tok = {
                "accessToken": "older-cred-access",
                "refreshToken": "live-cred-rt",
                "expiresAt": time.time() - 500,
            }
            calls = []

            def fake_post(body, content_type):
                calls.append((body["refresh_token"], content_type))
                if body["refresh_token"] == "dead-cache-rt":
                    raise _http_error(400, {"error": "invalid_grant"})
                return {
                    "access_token": "new-access-from-cred",
                    "refresh_token": "rotated-rt",
                    "expires_in": 3600,
                }

            with patch.object(token_store, "_cache_path", return_value=cache_path), \
                 patch.object(token_store, "_from_credentials", return_value=cred_tok), \
                 patch.object(token_store, "_post", side_effect=fake_post):
                self.assertEqual(token_store.get_access_token(), "new-access-from-cred")

            self.assertEqual(
                calls,
                [
                    ("dead-cache-rt", "application/json"),
                    ("live-cred-rt", "application/json"),
                ],
            )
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
                 patch.object(token_store, "_from_credentials", return_value=expired), \
                 patch.object(token_store, "_post", side_effect=fake_post):
                self.assertEqual(token_store.get_access_token(), "form-ok")

        self.assertEqual(calls, ["application/json", "application/x-www-form-urlencoded"])


if __name__ == "__main__":
    unittest.main()
