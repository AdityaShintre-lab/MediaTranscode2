import os
import unittest
from unittest.mock import patch

from flask import Flask

from backend.auth import register_auth


class ProfileAuthenticationTests(unittest.TestCase):
    origin = "https://mediatranscode.vercel.app"

    def make_app(self, configured=True):
        app = Flask(__name__)
        settings = {"AUTH_ORIGIN": self.origin}
        if configured:
            settings.update(GOOGLE_SIGN_IN_CLIENT_ID="test-client", AUTH_SESSION_SECRET="x" * 48)
        with patch.dict(os.environ, settings, clear=True):
            register_auth(app)
        return app

    def test_guest_profile_without_auth_configuration(self):
        client = self.make_app(configured=False).test_client()
        self.assertEqual(client.get("/api/auth/session").json, {"enabled": False, "profile": None})
        self.assertEqual(client.post("/api/auth/challenge").status_code, 503)

    def test_profile_login_and_logout(self):
        client = self.make_app().test_client()
        origin = {"Origin": self.origin}
        self.assertIsNone(client.get("/api/auth/session").json["profile"])
        challenge = client.post("/api/auth/challenge", headers=origin).json
        with patch("backend.auth.id_token.verify_oauth2_token", return_value={
            "nonce": challenge["nonce"], "sub": "test-subject", "name": "Test User",
        }) as verify:
            login = client.post("/api/auth/google", json={"credential": "test-token"}, headers=origin)
            verify.assert_called_once()
            self.assertEqual(verify.call_args.args[2], "test-client")
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json, {"profile": {"name": "Test User"}})
        cookie = login.headers["Set-Cookie"]
        for attribute in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/api/auth"):
            self.assertIn(attribute, cookie)
        self.assertEqual(client.get("/api/auth/session").json["profile"], {"name": "Test User"})
        self.assertEqual(client.post("/api/auth/logout", headers=origin).status_code, 200)
        self.assertIsNone(client.get("/api/auth/session").json["profile"])

    def test_cross_origin_and_incorrect_nonce_are_rejected(self):
        client = self.make_app().test_client()
        origin = {"Origin": self.origin}
        self.assertEqual(client.post("/api/auth/challenge", headers={"Origin": "https://elsewhere.example"}).status_code, 403)
        client.post("/api/auth/challenge", headers=origin)
        with patch("backend.auth.id_token.verify_oauth2_token", return_value={
            "nonce": "different-browser", "sub": "test-subject",
        }):
            response = client.post("/api/auth/google", json={"credential": "test-token"}, headers=origin)
            self.assertEqual(response.status_code, 401)
        self.assertEqual(client.post("/api/auth/google", json={"credential": "test-token"}, headers=origin).status_code, 401)
        self.assertIsNone(client.get("/api/auth/session").json["profile"])

    def test_multiple_configured_auth_origins(self):
        app = Flask(__name__)
        settings = {
            "AUTH_ORIGIN": "https://mediatranscode.vercel.app, https://mediatranscode2.vercel.app",
            "GOOGLE_SIGN_IN_CLIENT_ID": "test-client",
            "AUTH_SESSION_SECRET": "x" * 48,
        }
        with patch.dict(os.environ, settings, clear=True):
            register_auth(app)
        client = app.test_client()
        self.assertEqual(client.post("/api/auth/challenge", headers={"Origin": "https://mediatranscode2.vercel.app"}).status_code, 200)
        self.assertEqual(client.post("/api/auth/challenge", headers={"Origin": "https://other.example"}).status_code, 403)
