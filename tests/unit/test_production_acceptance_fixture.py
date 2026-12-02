"""Acceptance-only OIDC fixture still enforces one-time PKCE protocol semantics."""

from __future__ import annotations

import base64
import hashlib
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from scripts.production_acceptance_fixture import (
    OidcFixtureSettings,
    create_oidc_fixture,
    create_tls_proxy,
)


def settings() -> OidcFixtureSettings:
    return OidcFixtureSettings(
        issuer="https://host.docker.internal:3944",
        audience="agentops-acceptance",
        client_id="agentops-console-acceptance",
        client_secret="acceptance-client-secret-value",
        redirect_uri="https://localhost:3943/auth/callback",
        subject="viewer-acceptance",
    )


def challenge(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )


def authorize(client: TestClient, verifier: str = "v" * 64) -> tuple[str, str]:
    response = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": settings().client_id,
            "redirect_uri": settings().redirect_uri,
            "state": "state-value",
            "nonce": "nonce-value",
            "code_challenge": challenge(verifier),
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    query = parse_qs(urlsplit(response.headers["location"]).query)
    return query["code"][0], query["state"][0]


def exchange(client: TestClient, code: str, verifier: str) -> Any:
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": settings().client_id,
            "client_secret": settings().client_secret,
            "redirect_uri": settings().redirect_uri,
            "code": code,
            "code_verifier": verifier,
        },
    )


def test_oidc_fixture_completes_one_time_pkce_and_issues_identity_only() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = TestClient(create_oidc_fixture(settings(), key), base_url=settings().issuer)
    verifier = "v" * 64

    code, returned_state = authorize(client, verifier)
    response = exchange(client, code, verifier)

    assert returned_state == "state-value"
    assert response.status_code == 200
    claims = jwt.decode(
        response.json()["id_token"],
        key.public_key(),
        algorithms=["RS256"],
        audience=settings().audience,
        issuer=settings().issuer,
    )
    assert claims["sub"] == settings().subject
    assert claims["nonce"] == "nonce-value"
    assert "roles" not in claims
    assert "tenant" not in claims
    jwks = client.get("/jwks").json()
    assert jwks["keys"][0]["alg"] == "RS256"
    assert client.get("/healthz").json() == {"status": "ready"}
    assert exchange(client, code, verifier).status_code == 400


@pytest.mark.parametrize(
    ("mutation", "status_code"),
    [
        ({"response_type": "token"}, 400),
        ({"client_id": "foreign-client"}, 400),
        ({"redirect_uri": "https://foreign.example.test/callback"}, 400),
        ({"code_challenge_method": "plain"}, 400),
        ({"state": ""}, 400),
        ({"nonce": ""}, 400),
    ],
)
def test_oidc_fixture_rejects_invalid_authorization(
    mutation: dict[str, str], status_code: int
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = TestClient(create_oidc_fixture(settings(), key), base_url=settings().issuer)
    parameters = {
        "response_type": "code",
        "client_id": settings().client_id,
        "redirect_uri": settings().redirect_uri,
        "state": "state-value",
        "nonce": "nonce-value",
        "code_challenge": challenge("v" * 64),
        "code_challenge_method": "S256",
    }
    parameters.update(mutation)

    response = client.get("/authorize", params=parameters, follow_redirects=False)

    assert response.status_code == status_code
    assert response.json() == {"error": "invalid_request"}


@pytest.mark.parametrize(
    "mutation",
    [
        {"grant_type": "refresh_token"},
        {"client_id": "foreign-client"},
        {"client_secret": "wrong-client-secret-value"},
        {"redirect_uri": "https://foreign.example.test/callback"},
        {"code_verifier": "wrong" * 16},
    ],
)
def test_oidc_fixture_rejects_invalid_exchange_and_consumes_code(mutation: dict[str, str]) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = TestClient(create_oidc_fixture(settings(), key), base_url=settings().issuer)
    verifier = "v" * 64
    code, _ = authorize(client, verifier)
    payload = {
        "grant_type": "authorization_code",
        "client_id": settings().client_id,
        "client_secret": settings().client_secret,
        "redirect_uri": settings().redirect_uri,
        "code": code,
        "code_verifier": verifier,
    }
    payload.update(mutation)

    response = client.post("/token", data=payload)

    assert response.status_code == 400
    assert response.json() == {"error": "invalid_grant"}
    assert exchange(client, code, verifier).status_code == 400


@pytest.mark.parametrize(
    "kwargs",
    [
        {"issuer": "http://identity.example.test"},
        {"redirect_uri": "http://console.example.test/callback"},
        {"client_secret": "short"},
    ],
)
def test_oidc_fixture_settings_fail_closed(kwargs: dict[str, str]) -> None:
    values = {
        "issuer": settings().issuer,
        "audience": settings().audience,
        "client_id": settings().client_id,
        "client_secret": settings().client_secret,
        "redirect_uri": settings().redirect_uri,
        "subject": settings().subject,
    }
    values.update(kwargs)

    with pytest.raises(ValueError):
        OidcFixtureSettings(**values)


@pytest.mark.parametrize(
    "upstream",
    ["https://127.0.0.1:3900", "http://user:pass@127.0.0.1:3900", "http://127.0.0.1:3900/x"],
)
def test_tls_proxy_accepts_only_plain_internal_origin(upstream: str) -> None:
    with pytest.raises(ValueError):
        create_tls_proxy(upstream)
