"""Fixed numeric development selector. No repository, evaluator or provider imports."""

import json
import sys
from dataclasses import dataclass, fields
from typing import Literal

Choice = Literal["redis-timeout", "continuous-retention", "handoff"]


@dataclass(frozen=True, slots=True)
class Signals:
    timeout_count: int = 0
    conflict_count: int = 0
    trace_points: int = 0
    retained_growth: int = 0
    process_growth: int = 0
    continuous: bool = False

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name == "continuous":
                if type(value) is not bool:
                    raise ValueError("invalid continuity")
            elif type(value) is not int or not 0 <= value < 2**63:
                raise ValueError("invalid observation")
        if self.timeout_count + self.conflict_count > 6 or self.trace_points > 256:
            raise ValueError("observation limit exceeded")


def select(s: Signals) -> Choice:
    if s.conflict_count:
        return "handoff"
    if s.timeout_count:
        if s.trace_points or s.retained_growth or s.process_growth or s.continuous:
            return "handoff"
        return "redis-timeout"
    if s.trace_points >= 5 and s.continuous and s.process_growth >= s.retained_growth > 0:
        return "continuous-retention"
    return "handoff"


if __name__ == "__main__":
    packet = json.load(sys.stdin)
    if set(packet) != {f.name for f in fields(Signals)}:
        raise ValueError("invalid observation fields")
    print(select(Signals(**packet)))
