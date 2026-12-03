"""Use the pinned Loki server with TLS and native tenant separation."""

import asyncio
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from scripts.run_production_acceptance import _generate_ephemeral_tls
from testcontainers.core.container import DockerContainer

from agentops_incident_commander.domain import TenantId
from agentops_incident_commander.infrastructure.loki_logs import LokiLogBackend
from agentops_incident_commander.infrastructure.tool_adapters import LogQuery, LogSeverity

IMAGE = "grafana/loki:3.7.8@sha256:1107dd5274e0ada47e42472b7a7e71f3b2a2fe878878108f3e2f9e51528f0193"


@pytest.mark.anyio
async def test_production_loki_reads_only_its_organization_over_tls(tmp_path: Path) -> None:
    ca, _, _ = _generate_ephemeral_tls(tmp_path)
    source_config = Path("config/observability/loki.yml").read_text(encoding="utf-8")
    config = source_config.replace("auth_enabled: false", "auth_enabled: true").replace(
        "  http_listen_port: 3100\n",
        "  http_listen_port: 3100\n"
        "  http_tls_config:\n"
        "    cert_file: /fixture/acceptance-server.pem\n"
        "    key_file: /fixture/acceptance-server-key.pem\n",
    )
    (tmp_path / "loki.yaml").write_text(config, encoding="utf-8")
    tls = ssl.create_default_context(cafile=str(ca))
    with (
        DockerContainer(IMAGE)
        .with_exposed_ports(3100)
        .with_volume_mapping(tmp_path, "/fixture", "ro")
        .with_command(["-config.file=/fixture/loki.yaml"])
    ) as server:
        origin = f"https://127.0.0.1:{server.get_exposed_port(3100)}"
        now = datetime.now(UTC).replace(microsecond=0)
        timestamp = str(int(now.timestamp()) * 1_000_000_000)
        async with (
            asyncio.timeout(45),
            httpx.AsyncClient(verify=tls, trust_env=False, timeout=3) as client,
        ):
            while True:
                try:
                    response = await client.get(f"{origin}/ready")
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.25)

            for organization in ("a", "b"):
                # Identical labels across organizations verify that Loki tenant scoping matters.
                response = await client.post(
                    f"{origin}/loki/api/v1/push",
                    headers={"X-Scope-OrgID": organization},
                    json={
                        "streams": [
                            {
                                "stream": {
                                    "environment": "production",
                                    "service": "orders",
                                    "tenant": "tenant-a",
                                    "severity": "ERROR",
                                },
                                "values": [[timestamp, f'payment "failed" for org {organization}']],
                            }
                        ]
                    },
                )
                assert response.status_code == 204

        backend = LokiLogBackend(
            origin,
            TenantId("tenant-a"),
            "a",
            scopes=frozenset({("orders", "production")}),
            ssl_context=tls,
        )
        result = await backend.query_range(
            LogQuery(
                "orders",
                "production",
                (now - timedelta(seconds=1)).isoformat(),
                (now + timedelta(seconds=1)).isoformat(),
                LogSeverity.WARN,
                '"failed"',
                8,
            )
        )
        assert result.complete_window and result.records_dropped == 0
        assert [record.message for record in result.records] == ['payment "failed" for org a']
