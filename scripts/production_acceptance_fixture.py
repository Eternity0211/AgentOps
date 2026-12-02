"""Ephemeral HTTPS OIDC provider and TLS proxy for production acceptance only."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import os
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

_KEY_ID: Final = "agentops-production-acceptance"
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "content-encoding",
        "content-length",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


@dataclass(frozen=True, slots=True)
class OidcFixtureSettings:
    """Fixed identity and client contract used only by the local acceptance provider."""

    issuer: str
    audience: str
    client_id: str
    client_secret: str
    redirect_uri: str
    subject: str

    def __post_init__(self) -> None:
        for value in (self.issuer, self.redirect_uri):
            parsed = urlsplit(value)
            if parsed.scheme != "https" or not parsed.netloc:
                raise ValueError("acceptance OIDC URLs must use HTTPS")
        if len(self.client_secret) < 16:
            raise ValueError("acceptance OIDC client secret is too short")


@dataclass(frozen=True, slots=True)
class AuthorizationCode:
    """One-time authorization record bound to PKCE and nonce."""

    client_id: str
    redirect_uri: str
    code_challenge: str
    nonce: str
    expires_at: int


def _base64url(value: int) -> str:
    size = (value.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(value.to_bytes(size, "big")).rstrip(b"=").decode("ascii")


def _public_jwk(key: RSAPrivateKey) -> dict[str, str]:
    numbers = key.public_key().public_numbers()
    return {
        "alg": "RS256",
        "e": _base64url(numbers.e),
        "kid": _KEY_ID,
        "kty": "RSA",
        "n": _base64url(numbers.n),
        "use": "sig",
    }


def _single(query: Mapping[str, Sequence[str]], name: str) -> str | None:
    values = query.get(name, ())
    return values[0] if len(values) == 1 and values[0] else None


def create_oidc_fixture(settings: OidcFixtureSettings, key: RSAPrivateKey) -> FastAPI:
    """Create a deterministic identity fixture that still enforces the real OIDC/PKCE protocol."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    codes: dict[str, AuthorizationCode] = {}

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ready"}

    @app.get("/jwks")
    async def jwks() -> dict[str, list[dict[str, str]]]:
        return {"keys": [_public_jwk(key)]}

    @app.get("/authorize")
    async def authorize(request: Request) -> Response:
        query = parse_qs(request.url.query, keep_blank_values=True)
        client_id = _single(query, "client_id")
        redirect_uri = _single(query, "redirect_uri")
        state = _single(query, "state")
        nonce = _single(query, "nonce")
        challenge = _single(query, "code_challenge")
        valid = (
            _single(query, "response_type") == "code"
            and client_id == settings.client_id
            and redirect_uri == settings.redirect_uri
            and _single(query, "code_challenge_method") == "S256"
            and state is not None
            and nonce is not None
            and challenge is not None
        )
        if not valid:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        assert client_id is not None
        assert redirect_uri is not None
        assert challenge is not None
        assert nonce is not None
        code = secrets.token_urlsafe(32)
        codes[code] = AuthorizationCode(
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            nonce=nonce,
            expires_at=int(time.time()) + 120,
        )
        return RedirectResponse(
            f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302
        )

    @app.post("/token")
    async def token(request: Request) -> Response:
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        code = _single(form, "code")
        verifier = _single(form, "code_verifier")
        record = codes.pop(code, None) if code is not None else None
        expected_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
            if verifier is not None
            else ""
        )
        valid = (
            _single(form, "grant_type") == "authorization_code"
            and _single(form, "client_id") == settings.client_id
            and hmac.compare_digest(_single(form, "client_secret") or "", settings.client_secret)
            and _single(form, "redirect_uri") == settings.redirect_uri
            and record is not None
            and record.expires_at >= int(time.time())
            and record.client_id == settings.client_id
            and record.redirect_uri == settings.redirect_uri
            and hmac.compare_digest(record.code_challenge, expected_challenge)
        )
        if not valid:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        assert record is not None
        now = int(time.time())
        encoded = jwt.encode(
            {
                "aud": settings.audience,
                "exp": now + 300,
                "iat": now,
                "iss": settings.issuer,
                "nonce": record.nonce,
                "sub": settings.subject,
            },
            key,
            algorithm="RS256",
            headers={"kid": _KEY_ID},
        )
        return JSONResponse({"id_token": encoded, "token_type": "Bearer", "expires_in": 300})

    return app


def create_tls_proxy(upstream: str) -> FastAPI:
    """Expose the production Console through ephemeral TLS without changing its image."""
    parsed = urlsplit(upstream)
    if (
        parsed.scheme != "http"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
    ):
        raise ValueError("acceptance proxy upstream must be an HTTP origin")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route(
        "/{path:path}",
        methods=["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"],
    )
    async def proxy(path: str, request: Request) -> Response:
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in _HOP_BY_HOP | {"host", "accept-encoding"}
        }
        headers["accept-encoding"] = "identity"
        async with httpx.AsyncClient(follow_redirects=False, timeout=15, trust_env=False) as client:
            upstream_response = await client.request(
                request.method,
                f"{upstream.rstrip('/')}/{path}",
                params=request.query_params,
                content=await request.body(),
                headers=headers,
            )
        response = Response(
            content=upstream_response.content, status_code=upstream_response.status_code
        )
        response.raw_headers = [
            (name.encode("latin-1"), value.encode("latin-1"))
            for name, value in upstream_response.headers.multi_items()
            if name.lower() not in _HOP_BY_HOP
        ]
        return response

    return app


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("oidc", "proxy"))
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--upstream", default="http://127.0.0.1:3900")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one acceptance-only HTTPS endpoint."""
    arguments = _parser().parse_args(argv)
    if arguments.service == "oidc":
        key = serialization.load_pem_private_key(arguments.private_key.read_bytes(), password=None)
        if not isinstance(key, RSAPrivateKey):
            raise SystemExit("acceptance signing key must be RSA")
        settings = OidcFixtureSettings(
            issuer=os.environ["AGENTOPS_ACCEPTANCE_OIDC_ISSUER"],
            audience=os.environ["AGENTOPS_ACCEPTANCE_OIDC_AUDIENCE"],
            client_id=os.environ["AGENTOPS_ACCEPTANCE_OIDC_CLIENT_ID"],
            client_secret=os.environ["AGENTOPS_ACCEPTANCE_OIDC_CLIENT_SECRET"],
            redirect_uri=os.environ["AGENTOPS_ACCEPTANCE_OIDC_REDIRECT_URI"],
            subject=os.environ["AGENTOPS_ACCEPTANCE_OIDC_SUBJECT"],
        )
        app = create_oidc_fixture(settings, key)
    else:
        app = create_tls_proxy(arguments.upstream)
    uvicorn.run(
        app,
        host="0.0.0.0" if arguments.service == "oidc" else "127.0.0.1",
        port=arguments.port,
        ssl_certfile=str(arguments.certificate),
        ssl_keyfile=str(arguments.private_key),
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
