"""Exercise the production metrics backend against the pinned Prometheus server over TLS."""

from __future__ import annotations

import asyncio
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from scripts.run_production_acceptance import _generate_ephemeral_tls
from testcontainers.core.container import DockerContainer

from agentops_incident_commander.domain import TenantId
from agentops_incident_commander.infrastructure.prometheus_metrics import PrometheusMetricBackend
from agentops_incident_commander.infrastructure.tool_adapters import MetricName, MetricQuery

IMAGE = (
    "prom/prometheus:v3.13.3@sha256:"
    "6976aa8a60fec930796ce5772b8d12da7a318a5daa8d40d69c5c7819a05eeed7"
)


@pytest.mark.anyio
async def test_production_prometheus_reads_recording_rule_over_tls(tmp_path: Path) -> None:
    ca, _, _ = _generate_ephemeral_tls(tmp_path)
    (tmp_path / "web.yaml").write_text(
        "tls_server_config:\n  cert_file: /fixture/acceptance-server.pem\n"
        "  key_file: /fixture/acceptance-server-key.pem\n",
        encoding="utf-8",
    )
    (tmp_path / "prometheus.yaml").write_text(
        "global:\n  evaluation_interval: 1s\nrule_files:\n  - /fixture/rules.yaml\n",
        encoding="utf-8",
    )
    (tmp_path / "rules.yaml").write_text(
        "groups:\n- name: test\n  rules:\n"
        "  - record: http_request_error_rate\n    expr: 'vector(0.125)'\n"
        "    labels: {tenant: tenant-a, service: orders, environment: production}\n"
        "  - record: http_request_error_rate\n    expr: 'vector(0.75)'\n"
        "    labels: {tenant: tenant-b, service: orders, environment: production}\n",
        encoding="utf-8",
    )
    tls = ssl.create_default_context(cafile=str(ca))
    with (
        DockerContainer(IMAGE)
        .with_exposed_ports(9090)
        .with_volume_mapping(tmp_path, "/fixture", "ro")
        .with_command(
            ["--config.file=/fixture/prometheus.yaml", "--web.config.file=/fixture/web.yaml"]
        )
    ) as server:
        origin = f"https://127.0.0.1:{server.get_exposed_port(9090)}"
        async with (
            asyncio.timeout(30),
            httpx.AsyncClient(verify=tls, trust_env=False, timeout=3) as client,
        ):
            while True:
                try:
                    response = await client.get(f"{origin}/-/ready")
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.25)

        backend = PrometheusMetricBackend(
            origin,
            TenantId("tenant-a"),
            ssl_context=tls,
            scopes=frozenset({("orders", "production")}),
        )
        async with asyncio.timeout(12):
            while True:
                end = datetime.now(UTC).replace(microsecond=0)
                start = end - timedelta(seconds=1)
                query = MetricQuery(
                    MetricName.HTTP_ERROR_RATE,
                    "orders",
                    "production",
                    start.isoformat(),
                    end.isoformat(),
                    1,
                )
                result = await backend.query_range(query)
                if result.complete_window:
                    break
                await asyncio.sleep(0.5)
        assert [sample.value for sample in result.samples] == [0.125, 0.125]
        assert result.records_dropped == 0
