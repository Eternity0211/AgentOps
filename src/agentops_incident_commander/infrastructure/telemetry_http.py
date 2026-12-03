"""Bounded HTTPS reads from deployment-owned telemetry endpoints."""

from __future__ import annotations

import asyncio
import re
import ssl
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from agentops_incident_commander.domain import InvalidDomainValueError


class TelemetryReadError(RuntimeError):
    """A content-free transport failure."""


class TelemetryReadEndpoint:
    def __init__(
        self,
        origin: str,
        path: str,
        *,
        max_reply_bytes: int,
        bearer_token: SecretStr | None,
        timeout_seconds: float,
        ssl_context: ssl.SSLContext | None,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        try:
            parsed = urlsplit(origin)
            port = parsed.port
        except ValueError:
            raise InvalidDomainValueError("telemetry requires an HTTPS origin") from None
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or re.search(r"[\s\\]", origin)
            or port == 0
        ):
            raise InvalidDomainValueError("telemetry requires an HTTPS origin")
        if not 0.1 <= timeout_seconds <= 10:
            raise InvalidDomainValueError("telemetry timeout is outside bounds")
        if ssl_context is not None and (
            not ssl_context.check_hostname or ssl_context.verify_mode != ssl.CERT_REQUIRED
        ):
            raise InvalidDomainValueError("telemetry TLS verification is mandatory")
        if bearer_token is not None and not re.fullmatch(
            r"[!-~]{1,4096}", bearer_token.get_secret_value()
        ):
            raise InvalidDomainValueError("telemetry bearer token format is invalid")
        self._url = origin.rstrip("/") + path
        self._max_reply_bytes = max_reply_bytes
        self._token = bearer_token
        self._timeout = timeout_seconds
        self._ssl = ssl_context
        self._transport = transport

    async def read(
        self,
        params: Mapping[str, str],
        *,
        organization: str | None = None,
        object_id: str | None = None,
    ) -> bytes:
        url = self._url
        if object_id is not None:
            if not re.fullmatch(r"[0-9a-f]{32}", object_id):
                raise InvalidDomainValueError("telemetry object identity is invalid")
            url += "/" + object_id
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if organization is not None:
            headers["X-Scope-OrgID"] = organization
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token.get_secret_value()}"
        try:
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(
                    timeout=self._timeout,
                    verify=self._ssl or True,
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream("GET", url, params=params, headers=headers) as response,
            ):
                if (
                    response.status_code != 200
                    or response.headers.get("content-encoding", "identity").lower() != "identity"
                ):
                    raise TelemetryReadError("RESPONSE_REJECTED")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > self._max_reply_bytes:
                        raise TelemetryReadError("RESPONSE_LIMIT")
                    body.extend(chunk)
                return bytes(body)
        except (TimeoutError, httpx.TimeoutException):
            raise TelemetryReadError("TIMEOUT") from None
        except httpx.HTTPError:
            raise TelemetryReadError("UNAVAILABLE") from None


def unique_json_object(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON fields")
    return result
