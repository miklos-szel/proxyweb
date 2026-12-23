"""Pure-Python unit tests for oidc.py (no network or Docker required)."""

import base64
import json
import os
import time
import unittest
from unittest.mock import MagicMock, patch

import oidc


def _make_jwt(payload):
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{hdr}.{body}.sig"


class TestOidcValidation(unittest.TestCase):
    """OIDC URL checks, JWT decoding, and claim validation."""

    def test_require_https_rejects_http_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PROXYWEB_OKTA_ALLOW_HTTP", None)
            oidc.require_https("https://example.okta.com", "issuer")
            with self.assertRaises(oidc.OidcError):
                oidc.require_https("http://example.okta.com", "issuer")

    def test_require_https_allows_http_when_opted_in(self):
        with patch.dict(os.environ, {"PROXYWEB_OKTA_ALLOW_HTTP": "1"}):
            oidc.require_https("http://mock-okta:9000", "issuer")

    def test_decode_id_token_rejects_malformed_and_non_dict(self):
        for bad in ("", "not-a-jwt", _make_jwt(["array"]), _make_jwt("scalar")):
            with self.subTest(bad=bad):
                with self.assertRaises(oidc.OidcError):
                    oidc.decode_id_token_claims(bad)

    def test_validate_claims_happy_path_and_aud_list(self):
        now = int(time.time())
        claims = {
            "iss": "https://org.okta.com/oauth2/default/",
            "aud": ["other-client", "my-client"],
            "exp": now + 300,
            "nonce": "nonce-123",
        }
        oidc.validate_claims(claims, "https://org.okta.com/oauth2/default", "my-client", "nonce-123")

    def test_validate_claims_rejects_bad_iss_aud_exp_nonce(self):
        now = int(time.time())
        base = {
            "iss": "https://org.okta.com",
            "aud": "cid",
            "exp": now + 300,
            "nonce": "n1",
        }
        for field, bad_val in (
            ("iss", "https://evil.example"),
            ("aud", "wrong-cid"),
            ("exp", now - 3600),
            ("nonce", "wrong-nonce"),
        ):
            with self.subTest(field=field):
                bad = {**base, field: bad_val}
                with self.assertRaises(oidc.OidcError):
                    oidc.validate_claims(bad, "https://org.okta.com", "cid", "n1")


class TestPkce(unittest.TestCase):
    """The authorization request carries an S256 challenge, the token request
    its verifier, so a stolen authorization code is useless on its own."""

    def test_challenge_matches_the_rfc_7636_example(self):
        self.assertEqual(oidc.pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
                         "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        url = oidc.build_authorize_url({"authorization_endpoint": "https://idp/a"}, "c", "https://app/cb",
                                       "s", "n", "openid", "v" * 43)
        self.assertIn("code_challenge_method=S256", url)
        self.assertNotIn("v" * 43, url)


class TestBackchannelRefusesRedirects(unittest.TestCase):
    """Discovery, token and userinfo requests must not follow redirects: a 3xx
    could lead to plain http (bypassing require_https) or an internal address,
    and this client relies on TLS instead of verifying the ID token signature."""

    META = {'issuer': 'https://idp.example.com', 'token_endpoint': 'https://idp.example.com/token',
            'userinfo_endpoint': 'https://idp.example.com/userinfo',
            'authorization_endpoint': 'https://idp.example.com/authorize'}

    def _redirect(self, status=302):
        resp = MagicMock()
        resp.status_code = status
        resp.headers = {'Location': 'http://169.254.169.254/'}
        resp.json.return_value = {}
        return resp

    def test_discovery(self):
        oidc._metadata_cache.clear()
        with patch.object(oidc.requests, 'get', return_value=self._redirect()) as get:
            with self.assertRaises(oidc.OidcError):
                oidc.get_provider_metadata('https://idp.example.com')
        self.assertIs(get.call_args.kwargs['allow_redirects'], False)

    def test_token_exchange(self):
        with patch.object(oidc.requests, 'post', return_value=self._redirect(307)) as post:
            with self.assertRaises(oidc.OidcError):
                oidc.exchange_code(self.META, 'client', 'secret', 'code', 'https://app/cb', 'verifier')
        self.assertIs(post.call_args.kwargs['allow_redirects'], False)

    def test_userinfo(self):
        with patch.object(oidc.requests, 'get', return_value=self._redirect(301)) as get:
            with self.assertRaises(oidc.OidcError):
                oidc.fetch_userinfo(self.META, 'token', 'sub-1')
        self.assertIs(get.call_args.kwargs['allow_redirects'], False)

