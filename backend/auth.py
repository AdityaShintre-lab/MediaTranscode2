"""Optional Google sign-in for the workspace profile."""

import hmac
import os
import secrets
import time
from datetime import timedelta
from functools import partial

from flask import jsonify, request, session
from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token


CHALLENGE_TTL = 300


def register_auth(app):
    client_id = os.environ.get("GOOGLE_SIGN_IN_CLIENT_ID", "").strip()
    raw_origins = os.environ.get("AUTH_ORIGIN", "https://mediatranscode.vercel.app")
    allowed_origins = [o.strip().rstrip("/") for o in raw_origins.split(",") if o.strip()] or ["https://mediatranscode.vercel.app"]
    origin = allowed_origins[0]
    secret = os.environ.get("AUTH_SESSION_SECRET", "")
    enabled = bool(client_id and len(secret) >= 32)
    secure = all(o.startswith("https://") for o in allowed_origins)

    if enabled:
        app.config.update(
            SECRET_KEY=secret,
            SESSION_COOKIE_NAME="__Secure-mediatranscode-profile" if secure else "mediatranscode-profile",
            SESSION_COOKIE_SECURE=secure,
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE="Lax",
            SESSION_COOKIE_PATH="/api/auth",
            PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
            SESSION_REFRESH_EACH_REQUEST=False,
        )

    def request_origin():
        req_origin = (request.headers.get("Origin") or "").rstrip("/")
        return req_origin if req_origin in allowed_origins else None

    def login_request_error():
        if not enabled:
            return jsonify(error="Sign-in is not available."), 503
        if not request_origin():
            return jsonify(error="Open the MediaTranscode website to sign in."), 403
        return None

    @app.get("/api/auth/session")
    def profile_session():
        if not enabled:
            return jsonify(enabled=False, profile=None)
        user = session.get("profile")
        req_origin = request_origin() or origin
        return jsonify(enabled=True, origin=req_origin, origins=allowed_origins, profile={"name": user["name"]} if user else None)

    @app.post("/api/auth/challenge")
    def profile_challenge():
        error = login_request_error()
        if error:
            return error
        nonce = secrets.token_urlsafe(32)
        session["login_nonce"] = nonce
        session["login_started_at"] = int(time.time())
        return jsonify(clientId=client_id, nonce=nonce)

    @app.post("/api/auth/google")
    def profile_login():
        error = login_request_error()
        if error:
            return error
        if not request.content_length or request.content_length > 16384:
            return jsonify(error="Invalid sign-in request."), 400
        payload = request.get_json(silent=True)
        credential = payload.get("credential") if isinstance(payload, dict) else None
        if not isinstance(credential, str) or not credential or len(credential) > 8192:
            return jsonify(error="Invalid Google credential."), 400

        nonce = session.pop("login_nonce", None)
        started = session.pop("login_started_at", 0)
        if not nonce or time.time() - started > CHALLENGE_TTL:
            return jsonify(error="Sign-in expired. Try again."), 401

        try:
            claims = id_token.verify_oauth2_token(
                credential, partial(GoogleRequest(), timeout=5), client_id
            )
        except TransportError:
            return jsonify(error="Google sign-in could not be reached. Try again."), 503
        except (ValueError, GoogleAuthError):
            return jsonify(error="Google could not verify this sign-in. Try again."), 401

        claim_nonce = claims.get("nonce")
        subject = claims.get("sub")
        if (not isinstance(claim_nonce, str) or not hmac.compare_digest(claim_nonce.encode(), nonce.encode())
                or not isinstance(subject, str) or not subject or len(subject) > 255):
            return jsonify(error="This Google sign-in did not match your browser session. Try again."), 401

        name = claims.get("name")
        name = (name.strip()[:100] if isinstance(name, str) else "") or "Google user"
        session.clear()
        session.permanent = True
        session["profile"] = {"sub": subject, "name": name}
        return jsonify(profile={"name": name})

    @app.post("/api/auth/logout")
    def profile_logout():
        error = login_request_error()
        if error:
            return error
        session.clear()
        return jsonify(profile=None)
