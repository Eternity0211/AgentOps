"""Exercise scoped TraceQL and detail reads against the production Tempo image."""

import asyncio
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from scripts.run_production_acceptance import _generate_ephemeral_tls
from testcontainers.core.container import DockerContainer

from agentops_incident_commander.domain import TenantId
from agentops_incident_commander.infrastructure.tempo_traces import TempoTraceBackend
from agentops_incident_commander.infrastructure.tool_adapters import TraceQuery, TraceStatusFilter

IMAGE = (
    "grafana/tempo:2.10.8@sha256:f0561deb1c68ec44d6e6e7e4487f30106c4e5e768642077695b37958b105812a"
)


@pytest.mark.anyio
async def test_production_tempo_reads_only_its_organization_over_tls(tmp_path: Path) -> None:
    ca, _, _ = _generate_ephemeral_tls(tmp_path)
    source = Path("config/observability/tempo.yml").read_text(encoding="utf-8")
    config = "multitenancy_enabled: true\n" + source.replace(
        "  http_listen_port: 3200\n",
        "  http_listen_port: 3200\n"
        "  http_tls_config:\n"
        "    cert_file: /fixture/acceptance-server.pem\n"
        "    key_file: /fixture/acceptance-server-key.pem\n",
    ).replace("/var/tempo/", "/tmp/tempo/")
    (tmp_path / "tempo.yaml").write_text(config, encoding="utf-8")
    tls = ssl.create_default_context(cafile=str(ca))
    with (
        DockerContainer(IMAGE)
        .with_exposed_ports(3200, 4318)
        .with_volume_mapping(tmp_path, "/fixture", "ro")
        .with_command(["-config.file=/fixture/tempo.yaml"])
    ) as server:
        origin = f"https://127.0.0.1:{server.get_exposed_port(3200)}"
        ingest = f"http://127.0.0.1:{server.get_exposed_port(4318)}/v1/traces"
        async with (
            asyncio.timeout(45),
            httpx.AsyncClient(verify=tls, trust_env=False, timeout=3) as client,
        ):
            while True:
                try:
                    if (await client.get(f"{origin}/ready")).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.25)

            now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=2)
            seconds = int(now.timestamp())
            for number, organization in enumerate(("a", "b"), start=1):
                response = await client.post(
                    ingest,
                    headers={"X-Scope-OrgID": organization},
                    json={
                        "resourceSpans": [
                            {
                                "resource": {
                                    "attributes": [
                                        {"key": key, "value": {"stringValue": value}}
                                        for key, value in (
                                            ("service.name", "orders"),
                                            ("deployment.environment", "production"),
                                            ("agentops.tenant", "tenant-a"),
                                        )
                                    ]
                                },
                                "scopeSpans": [
                                    {
                                        "spans": [
                                            {
                                                "traceId": f"{number:032x}",
                                                "spanId": f"{number:016x}",
                                                "name": f"checkout {organization}",
                                                "startTimeUnixNano": str(seconds * 10**9),
                                                "endTimeUnixNano": str(seconds * 10**9 + 10**6),
                                                "status": {"code": 2},
                                            }
                                        ]
                                    }
                                ],
                            }
                        ]
                    },
                )
                assert response.status_code == 200

        query = TraceQuery(
            "orders",
            "production",
            (now - timedelta(seconds=1)).isoformat(),
            (now + timedelta(seconds=1)).isoformat(),
            TraceStatusFilter.ERROR,
            5,
        )
        for number, organization in enumerate(("a", "b"), start=1):
            backend = TempoTraceBackend(
                origin,
                TenantId("tenant-a"),
                organization,
                scopes=frozenset({("orders", "production")}),
                ssl_context=tls,
            )
            async with asyncio.timeout(20):
                while True:
                    result = await backend.query_range(query)
                    if result.spans:
                        break
                    await asyncio.sleep(0.25)
            assert result.complete_window and result.records_dropped == 0
            (span,) = result.spans
            assert span.trace_id == f"{number:032x}"
            assert span.operation == f"checkout {organization}"
