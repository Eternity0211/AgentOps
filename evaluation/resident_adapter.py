"""Fixed simulator-only anonymous RSS probe for the development resource hypothesis."""

import asyncio
import json
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agentops_incident_commander.application import ToolAdapterContext
from evaluation.live_gateway import VERSION
from evaluation.run_live_diagnosis import ROOT

PROBE = "order-rss-anon/1.0.0"
# No caller text is interpolated. Only the single direct child of docker-init is eligible.
_SCRIPT = """
import json
from pathlib import Path
pid, = Path('/proc/1/task/1/children').read_text().split()
proc=Path('/proc')/pid
if (proc/'comm').read_text().strip() not in ('python','python3','python3.12'):
    raise ValueError('unexpected process')
def started():
    return int((proc/'stat').read_text().rsplit(')',1)[1].split()[19])
ticks=started()
line,=[s for s in (proc/'status').read_text().splitlines() if s.startswith('RssAnon:')]
_,amount,unit=line.split()
if unit!='kB' or ticks!=started():
    raise ValueError('invalid sample')
print(json.dumps(dict(namespace=(proc/'ns/pid').stat().st_ino,pid=int(pid),
    started=ticks,anonymous_bytes=int(amount)*1024)))
"""


class Resident(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    namespace: int = Field(gt=0)
    pid: int = Field(gt=1)
    started: int = Field(gt=0)
    anonymous_bytes: int = Field(gt=0)

    @property
    def identity(self) -> tuple[int, int, int]:
        return self.namespace, self.pid, self.started


def _sample() -> Resident:
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--profile",
            "simulator",
            "exec",
            "-T",
            "order",
            "python",
            "-c",
            _SCRIPT,
        ],
        cwd=ROOT,
        capture_output=True,
        timeout=8,
        check=True,
    )
    return Resident.model_validate_json(result.stdout)


class ResidentAdapter:
    async def invoke(
        self, context: ToolAdapterContext, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if arguments != {"service": "order"}:
            raise ValueError("unsupported scope")
        start = datetime.now(UTC)
        point = await asyncio.to_thread(_sample)
        end = datetime.now(UTC)
        return {
            "source": "metrics",
            "records_seen": 1,
            "complete_window": False,
            "summary": json.dumps([point.model_dump()]),
            "provenance": json.dumps(
                {
                    "service": "order",
                    "tool": "query_metrics",
                    "version": VERSION.value,
                    "probe": PROBE,
                    "window_start": start.isoformat(),
                    "window_end": end.isoformat(),
                    "dropped_records": 0,
                },
                sort_keys=True,
            ),
        }
