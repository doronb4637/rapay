"""
What happened in a run, and how it leaves the process.

`<Terminate status="PASSED"/>` makes this a test runner as well as a traffic driver,
so a run's outcome has to survive it: standalone mode aggregates every run, writes
JSON and JUnit-XML, and exits non-zero on failure. Reactive mode keeps serving and
logs the same records.

Every step is recorded with an absolute `perf_counter` instant, not a wall clock.
`time.time()` on Windows is `GetSystemTimeAsFileTime`, granular to the same 15.6 ms
tick everything else here works around, so a use case whose steps are milliseconds
apart would read as one timestamp repeated.
"""
from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

#: Outcomes that mean the run did what it was written to do.
PASSING = frozenset({"PASSED", "SKIPPED"})


@dataclass(slots=True)
class StepRecord:
    step_id: str
    action: str
    at: float
    duration: float = 0.0
    error: str | None = None

    def finish(self, error: str | None) -> None:
        self.duration = time.perf_counter() - self.at
        self.error = error

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(slots=True)
class RunReport:
    run_id: str
    use_case: str
    peer: str = ""
    source: str = ""
    status: str = "RUNNING"
    error: str | None = None
    started_at: float = 0.0
    duration: float = 0.0
    steps: list[StepRecord] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=dict)

    def finish(self, status: str, error: str | None = None) -> None:
        self.status = status
        self.error = error
        self.duration = time.perf_counter() - (self.started_at or time.perf_counter())

    @property
    def passed(self) -> bool:
        return self.status in PASSING

    def timeline(self) -> str:
        """The step-by-step account a failure is diagnosed from."""
        lines = [f"{self.use_case} [{self.run_id}] -> {self.status}"]
        for step in self.steps:
            mark = "ok " if step.ok else "FAIL"
            lines.append(f"  {mark} {step.action:<14} {step.step_id:<24} "
                         f"{step.duration * 1000:7.2f}ms"
                         + (f"  {step.error}" if step.error else ""))
        if self.error:
            lines.append(f"  error: {self.error}")
        return "\n".join(lines)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Results:
    """Every run of one session, and the two files it can become."""

    def __init__(self) -> None:
        self.runs: list[RunReport] = []

    def add(self, report: RunReport) -> None:
        self.runs.append(report)

    """ Aggregates """
    @property
    def failures(self) -> list[RunReport]:
        return [run for run in self.runs if not run.passed]

    @property
    def exit_code(self) -> int:
        """Non-zero when anything failed, so this is usable as a CI gate."""
        return 1 if self.failures else 0

    def summary(self) -> str:
        passed = len(self.runs) - len(self.failures)
        return (f"{len(self.runs)} run(s): {passed} passed, "
                f"{len(self.failures)} failed")

    """ Output """
    def write_json(self, path: Path) -> None:
        payload = {
            "summary": {"total": len(self.runs), "failed": len(self.failures)},
            "runs": [run.as_dict() for run in self.runs],
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def write_junit(self, path: Path) -> None:
        """JUnit XML, so CI renders the runs without knowing anything about eventgen."""
        suite = ET.Element("testsuite", {
            "name": "eventgen",
            "tests": str(len(self.runs)),
            "failures": str(len(self.failures)),
            "time": f"{sum(run.duration for run in self.runs):.3f}",
        })
        for run in self.runs:
            case = ET.SubElement(suite, "testcase", {
                "classname": run.peer or "eventgen",
                "name": run.use_case,
                "time": f"{run.duration:.3f}",
            })
            if not run.passed:
                failure = ET.SubElement(case, "failure", {
                    "message": run.error or run.status, "type": run.status})
                failure.text = run.timeline()
        ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)
