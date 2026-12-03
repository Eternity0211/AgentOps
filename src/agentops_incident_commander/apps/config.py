"""Fail-closed environment contracts shared by control-plane processes."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from agentops_incident_commander.domain import OpaqueIdentifier, TenantId


class ConfigurationError(ValueError):
    """A process cannot start from incomplete or unsafe configuration."""


MAX_SECRET_FILE_BYTES = 4_096
MAX_CA_FILE_BYTES = 1_048_576


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"required setting {name} is missing")
    return value


def _file_value(environment: Mapping[str, str], name: str) -> str | None:
    path_name = f"{name}_FILE"
    direct = environment.get(name)
    configured_path = environment.get(path_name)
    if (
        direct is not None
        and direct.strip()
        and configured_path is not None
        and configured_path.strip()
    ):
        raise ConfigurationError(f"{name} and {path_name} are mutually exclusive")
    if configured_path is None or not configured_path.strip():
        return direct.strip() if direct is not None and direct.strip() else None
    path_text = configured_path.strip()
    path = Path(path_text)
    if not path.is_absolute():
        raise ConfigurationError(f"{path_name} must be an absolute path")
    try:
        with path.open("rb") as stream:
            payload = stream.read(MAX_SECRET_FILE_BYTES + 1)
    except OSError as exc:
        raise ConfigurationError(f"{path_name} cannot be read") from exc
    if not payload or len(payload) > MAX_SECRET_FILE_BYTES:
        raise ConfigurationError(f"{path_name} must contain 1 to 4096 bytes")
    try:
        value = payload.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ConfigurationError(f"{path_name} must contain UTF-8 text") from exc
    if not value:
        raise ConfigurationError(f"{path_name} must not be empty")
    return value


def _database_url(environment: Mapping[str, str]) -> str:
    value = _file_value(environment, "AGENTOPS_DATABASE_URL")
    if value is None:
        raise ConfigurationError(
            "required setting AGENTOPS_DATABASE_URL is missing; "
            "AGENTOPS_DATABASE_URL_FILE may supply it"
        )
    if not value.startswith("postgresql+asyncpg://"):
        raise ConfigurationError("AGENTOPS_DATABASE_URL must use postgresql+asyncpg")
    return value


def _optional_bounded_file(environment: Mapping[str, str], name: str) -> str | None:
    value = environment.get(name, "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise ConfigurationError(f"{name} must be an absolute path")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ConfigurationError(f"{name} cannot be read") from exc
    if not path.is_file() or not 1 <= size <= MAX_CA_FILE_BYTES:
        raise ConfigurationError(f"{name} must reference a 1 to 1048576 byte file")
    return str(path)


def _integer(
    environment: Mapping[str, str],
    name: str,
    default: int,
    minimum: int = 1,
    maximum: int = 65_535,
) -> int:
    raw = environment.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}")
    return value


def _bounded_float(
    environment: Mapping[str, str], name: str, default: float, minimum: float, maximum: float
) -> float:
    raw = environment.get(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be numeric") from exc
    if not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}")
    return value


def _boolean(environment: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environment.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value == "true":
        return True
    if value == "false":
        return False
    raise ConfigurationError(f"{name} must be true or false")


def _https_url(environment: Mapping[str, str], name: str) -> str:
    value = _required(environment, name)
    parsed = urlsplit(value)
    if (
        len(value) > 2048
        or parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ConfigurationError(f"{name} must be a bounded HTTPS URL")
    return value


@dataclass(frozen=True, slots=True)
class OidcApiSettings:
    issuer: str
    audience: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_url: str
    client_id: str
    redirect_uri: str
    client_secret: str | None
    login_ttl_seconds: int
    session_ttl_seconds: int
    ca_file: str | None = None

    @classmethod
    def load_optional(cls, environment: Mapping[str, str]) -> OidcApiSettings | None:
        names = (
            "AGENTOPS_OIDC_ISSUER",
            "AGENTOPS_OIDC_AUDIENCE",
            "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT",
            "AGENTOPS_OIDC_TOKEN_ENDPOINT",
            "AGENTOPS_OIDC_JWKS_URL",
            "AGENTOPS_OIDC_CLIENT_ID",
            "AGENTOPS_OIDC_REDIRECT_URI",
            "AGENTOPS_OIDC_CA_FILE",
        )
        if not any(environment.get(name, "").strip() for name in names):
            return None
        secret = _file_value(environment, "AGENTOPS_OIDC_CLIENT_SECRET")
        if secret is not None and not 16 <= len(secret) <= 4096:
            raise ConfigurationError(
                "AGENTOPS_OIDC_CLIENT_SECRET must be between 16 and 4096 characters"
            )
        return cls(
            issuer=_https_url(environment, "AGENTOPS_OIDC_ISSUER"),
            audience=_required(environment, "AGENTOPS_OIDC_AUDIENCE"),
            authorization_endpoint=_https_url(environment, "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT"),
            token_endpoint=_https_url(environment, "AGENTOPS_OIDC_TOKEN_ENDPOINT"),
            jwks_url=_https_url(environment, "AGENTOPS_OIDC_JWKS_URL"),
            client_id=_required(environment, "AGENTOPS_OIDC_CLIENT_ID"),
            redirect_uri=_https_url(environment, "AGENTOPS_OIDC_REDIRECT_URI"),
            client_secret=secret,
            login_ttl_seconds=_integer(
                environment, "AGENTOPS_OIDC_LOGIN_TTL_SECONDS", 300, 60, 900
            ),
            session_ttl_seconds=_integer(
                environment, "AGENTOPS_SESSION_TTL_SECONDS", 28_800, 300, 86_400
            ),
            ca_file=_optional_bounded_file(environment, "AGENTOPS_OIDC_CA_FILE"),
        )


@dataclass(frozen=True, slots=True)
class DatabaseSettings:
    """Database-only configuration for readiness and migration processes."""

    database_url: str

    @classmethod
    def load(cls, environment: Mapping[str, str]) -> DatabaseSettings:
        return cls(database_url=_database_url(environment))


@dataclass(frozen=True, slots=True)
class ArtifactSettings:
    write_key: OpaqueIdentifier
    keys: tuple[tuple[OpaqueIdentifier, bytes], ...] = field(repr=False)

    @classmethod
    def load_optional(cls, environment: Mapping[str, str]) -> ArtifactSettings | None:
        setting = "AGENTOPS_ARTIFACT_KEYS"
        if environment.get(setting, "").strip():
            raise ConfigurationError(f"{setting} must be supplied through {setting}_FILE")
        document = _file_value(environment, setting)
        if document is None:
            return None
        try:
            raw = json.loads(document, object_pairs_hook=_unique_settings)
            if not isinstance(raw, dict) or set(raw) != {"write_key", "keys"}:
                raise ValueError
            keys = raw["keys"]
            if not isinstance(keys, dict) or not 1 <= len(keys) <= 16:
                raise ValueError
            decoded = []
            for key, value in keys.items():
                if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                    raise ValueError
                decoded.append((OpaqueIdentifier(key), bytes.fromhex(value)))
            selected = OpaqueIdentifier(raw["write_key"])
            if selected not in dict(decoded) or len({secret for _, secret in decoded}) != len(
                decoded
            ):
                raise ValueError
            return cls(selected, tuple(decoded))
        except (TypeError, ValueError, RecursionError):
            raise ConfigurationError(f"{setting}_FILE has an invalid key ring") from None


def _unique_settings(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


@dataclass(frozen=True, slots=True)
class ApiSettings:
    """Configuration owned only by the HTTP API process."""

    database_url: str
    host: str
    port: int
    oidc: OidcApiSettings | None = None
    artifacts: ArtifactSettings | None = None

    @classmethod
    def load(cls, environment: Mapping[str, str]) -> ApiSettings:
        return cls(
            database_url=DatabaseSettings.load(environment).database_url,
            host=environment.get("AGENTOPS_API_HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=_integer(environment, "AGENTOPS_API_PORT", 8000),
            oidc=OidcApiSettings.load_optional(environment),
            artifacts=ArtifactSettings.load_optional(environment),
        )


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    """Configuration owned only by the background worker process."""

    database_url: str
    worker_id: str
    poll_interval_seconds: float
    max_concurrency: int = 4
    shutdown_grace_seconds: float = 30.0
    lease_seconds: float = 30.0
    recovery_mutation_enabled: bool = False
    recovery_dispatch_timeout_seconds: float = 30.0
    artifacts: ArtifactSettings | None = None
    investigation_tenant: TenantId | None = None

    @classmethod
    def load(cls, environment: Mapping[str, str]) -> WorkerSettings:
        setting = "AGENTOPS_WORKER_INVESTIGATION_TENANT"
        try:
            tenant = TenantId(_required(environment, setting)) if setting in environment else None
        except ValueError:
            raise ConfigurationError(f"{setting} must contain a valid tenant ID") from None
        return cls(
            database_url=DatabaseSettings.load(environment).database_url,
            worker_id=_required(environment, "AGENTOPS_WORKER_ID"),
            poll_interval_seconds=_bounded_float(
                environment, "AGENTOPS_WORKER_POLL_SECONDS", 1, 0.05, 60
            ),
            max_concurrency=_integer(environment, "AGENTOPS_WORKER_CONCURRENCY", 4, maximum=64),
            shutdown_grace_seconds=_bounded_float(
                environment, "AGENTOPS_WORKER_SHUTDOWN_GRACE_SECONDS", 30, 0.1, 300
            ),
            lease_seconds=_bounded_float(environment, "AGENTOPS_WORKER_LEASE_SECONDS", 30, 3, 300),
            recovery_mutation_enabled=_boolean(
                environment, "AGENTOPS_RECOVERY_MUTATION_ENABLED", False
            ),
            recovery_dispatch_timeout_seconds=_bounded_float(
                environment,
                "AGENTOPS_RECOVERY_DISPATCH_TIMEOUT_SECONDS",
                30,
                0.1,
                300,
            ),
            artifacts=ArtifactSettings.load_optional(environment),
            investigation_tenant=tenant,
        )
