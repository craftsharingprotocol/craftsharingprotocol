"""Reliability across repeated runs: pass rates, grouped failures and timing per scenario.

    uv run python -m csp_e2e.report --run-id RUN_ID [--dir results]

A scenario that never passed is marked failing. One whose attempts disagree is marked flaky below
FLAKY_BELOW_PERCENT and `(!)` above it. A session whose seed could not be set up (`seed_unavailable`), or whose
test skipped itself (`skipped`), did not run to a verdict: it is listed apart and counts neither toward pass rates
nor as a failure. A result file that can't be read is listed too, because its session is missing from the counts.

Exits 1 when a session that ran did not pass or a result file can't be read, so a script can gate on it, and 2
when there is nothing to report: no results, or no session that ran.
"""

from __future__ import annotations

import argparse
import re
import statistics
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from csp_e2e.results import Record, load_run

FLAKY_BELOW_PERCENT = 66
MAX_REASON_CHARS = 120
# Outcomes of sessions that did not run to a verdict, with how the report names them.
NOT_RUN = {"seed_unavailable": "seed unavailable", "skipped": "skipped"}
_NOISE = [re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")]


@dataclass
class FailureGroup:
    reason: str
    records: list[Record] = field(default_factory=list)


@dataclass(frozen=True)
class ScenarioReport:
    """One scenario's sessions. `total`, `passed`, timing and turns count only the sessions that ran."""

    test_name: str
    total: int
    passed: int
    median_seconds: float
    min_seconds: float
    max_seconds: float
    mean_turns: float
    failures: tuple[FailureGroup, ...]
    not_run: tuple[FailureGroup, ...] = ()

    @property
    def pass_percent(self) -> int:
        return int(100 * self.passed / self.total) if self.total else 0

    @property
    def not_run_count(self) -> int:
        return sum(len(group.records) for group in self.not_run)

    @property
    def not_run_summary(self) -> str:
        """How many sessions did not run, by outcome, such as `1 seed unavailable, 2 skipped`."""
        counts = Counter(record.outcome for group in self.not_run for record in group.records)
        return ", ".join(f"{counts[outcome]} {label}" for outcome, label in NOT_RUN.items() if counts[outcome])

    @property
    def mark(self) -> str:
        if self.passed == self.total:
            return ""
        if self.passed == 0:
            return "** FAILING **"
        return "** FLAKY **" if self.pass_percent < FLAKY_BELOW_PERCENT else "(!)"


def normalize_reason(outcome: str, reason: str | None) -> str:
    """A failure reason on one line with per-run ids masked, so the same failure groups together across runs."""
    text = " ".join((reason or "(no reason)").split())
    for pattern in _NOISE:
        text = pattern.sub("<id>", text)
    return f"[{outcome}] {text[:MAX_REASON_CHARS]}"


def _grouped(records: list[Record]) -> tuple[FailureGroup, ...]:
    """Records grouped by normalized reason, largest group first."""
    groups: dict[str, FailureGroup] = {}
    for record in records:
        key = normalize_reason(record.outcome, record.failure_reason)
        groups.setdefault(key, FailureGroup(key)).records.append(record)
    return tuple(sorted(groups.values(), key=lambda g: -len(g.records)))


def summarize(records: list[Record]) -> list[ScenarioReport]:
    """One report per scenario, in name order. Only an outcome of exactly `pass` counts as a pass."""
    by_name: dict[str, list[Record]] = {}
    for record in records:
        by_name.setdefault(record.test_name, []).append(record)
    reports = []
    for name, sessions in sorted(by_name.items()):
        ran = [s for s in sessions if s.outcome not in NOT_RUN]
        durations = [s.duration_seconds for s in ran] or [0.0]
        reports.append(
            ScenarioReport(
                test_name=name,
                total=len(ran),
                passed=sum(1 for s in ran if s.outcome == "pass"),
                median_seconds=statistics.median(durations),
                min_seconds=min(durations),
                max_seconds=max(durations),
                mean_turns=statistics.mean(s.turn_count for s in ran) if ran else 0.0,
                failures=_grouped([s for s in ran if s.outcome != "pass"]),
                not_run=_grouped([s for s in sessions if s.outcome in NOT_RUN]),
            )
        )
    return reports


def _duration(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


def render(reports: list[ScenarioReport], run_id: str, unreadable: Sequence[Path] = ()) -> str:
    """The report as text. *unreadable* lists result files whose sessions are missing from the counts."""
    lines = ["Reliability Report", "==================", ""]
    for r in reports:
        if r.total:
            spread = f", {_duration(r.min_seconds)}-{_duration(r.max_seconds)} range" if r.total > 1 else ""
            row = (
                f"  {r.test_name:<50} {r.passed}/{r.total} pass ({r.pass_percent}%)"
                f"  [{_duration(r.median_seconds)} median{spread}, {r.mean_turns:.1f} turns]"
            )
        else:
            row = f"  {r.test_name:<50} did not run"
        if r.not_run_count:
            row += f"  ({r.not_run_summary})"
        lines.append(f"{row}  {r.mark}" if r.mark else row)
    failing = [r for r in reports if r.failures]
    not_run = [r for r in reports if r.not_run]
    if not failing and not unreadable:
        if not any(r.total for r in reports):
            lines += ["", "No session ran."]
        elif not_run:
            lines += ["", "Every session that ran passed."]
        else:
            lines += ["", "All sessions passed."]
    for r in failing:
        lines += ["", f"{r.test_name}  ({r.total - r.passed} not passed)"]
        for group in r.failures:
            lines.append(f"  {group.reason}  (x{len(group.records)})")
            lines += [f"    -> {record.path.as_uri()}" for record in group.records]
    if not_run:
        lines += ["", "Not run: these sessions did not reach a verdict, so they count neither as passes nor failures."]
        for r in not_run:
            for group in r.not_run:
                lines.append(f"  {r.test_name}  {group.reason}  (x{len(group.records)})")
                lines += [f"    -> {record.path.as_uri()}" for record in group.records]
    if unreadable:
        lines += ["", "Unreadable results: these files could not be read, so their sessions are missing above."]
        lines += [f"  -> {path.as_uri()}" for path in unreadable]
    sessions = sum(r.total + r.not_run_count for r in reports)
    lines += ["", f"{sessions} sessions for run {run_id}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report reliability from a run's session results.")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--dir", default="results", help="Directory holding one subdirectory per run.")
    args = parser.parse_args(argv)
    results_dir = Path(args.dir)
    if not results_dir.is_dir():
        print(f"Directory not found: {results_dir}", file=sys.stderr)
        return 2
    loaded = load_run(results_dir, args.run_id)
    if not loaded.records and not loaded.unreadable:
        print(f"No session results for run {args.run_id} in {results_dir}.")
        return 2
    reports = summarize(loaded.records)
    print(render(reports, args.run_id, loaded.unreadable))
    if loaded.unreadable or any(r.failures for r in reports):
        return 1
    return 0 if any(r.total for r in reports) else 2


if __name__ == "__main__":
    sys.exit(main())
