"""Session results on disk: one JSON file per session, grouped by run, readable back as flat records."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from csp_e2e.checks import CheckCollector
from csp_e2e.records import SessionResult

# pytest-repeat appends "[run-total]" to a plain test name and "-run-total]" inside a parametrized id.
_REPEAT_PLAIN = re.compile(r"\[(\d+)-(\d+)\]$")
_REPEAT_PARAM = re.compile(r"-(\d+)-(\d+)\]$")


@dataclass(frozen=True)
class Record:
    """What a report needs to know about one finished session."""

    test_name: str
    outcome: str
    failure_reason: str | None
    started_at: str
    ended_at: str
    duration_seconds: float
    turn_count: int
    path: Path


def attempts(count: int | None = None) -> list[str]:
    """Parametrize ids for repeated runs, in the `run-total` form canonical_name groups back into one scenario.

    The count defaults to CSP_AGENT_REPEAT, so the report can tell a flaky scenario from a broken one.
    """
    total = count if count is not None else int(os.environ.get("CSP_AGENT_REPEAT", "1"))
    if total < 1:
        raise ValueError("CSP_AGENT_REPEAT must be at least 1")
    return [f"{run}-{total}" for run in range(1, total + 1)]


def canonical_name(name: str) -> str:
    """The test name with its pytest-repeat counter removed, so repeats of one test group together."""
    if _REPEAT_PLAIN.search(name):
        return _REPEAT_PLAIN.sub("", name)
    if match := _REPEAT_PARAM.search(name):
        return name[: match.start()] + "]"
    return name


def write_result(results_dir: Path, run_id: str, result: SessionResult) -> Path:
    """Write *result* under results_dir/run_id, with a readable transcript beside it, and return the JSON file.

    Each artifact is copied into native/<session id>/ with its position as a prefix, so two logs with the same name
    both survive. An artifact that is missing or not a regular file goes to missing_artifacts instead, and never
    stops the result from being written. Writing a result again, as record() does, keeps the copies already made.
    """
    directory = results_dir / run_id
    native = directory / "native" / result.session_id
    directory.mkdir(parents=True, exist_ok=True)
    archived, missing = [], []
    for index, artifact in enumerate(result.artifacts):
        original = Path(artifact)
        if original.resolve().parent == native.resolve():
            archived.append(str(original.resolve()))
            continue
        if not original.is_file():
            missing.append(artifact)
            continue
        target = native / f"{index}-{original.name}"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
        except OSError:
            missing.append(artifact)
            continue
        archived.append(str(target.resolve()))
    result.artifacts = archived
    result.missing_artifacts = [*result.missing_artifacts, *missing]
    stamp = re.sub(r"\D", "", result.started_at[:19])
    name = re.sub(r"[^A-Za-z0-9_-]", "_", result.test_name)[:40]
    path = directory / f"session_{stamp}_{name}_{result.session_id}.json"
    _replace_text(
        path,
        json.dumps(
            {
                "session": {k: v for k, v in asdict(result).items() if k != "turns"},
                "turns": [asdict(t) for t in result.turns],
            },
            indent=2,
        ),
    )
    _replace_text(path.with_suffix(".md"), transcript(result))
    return path


def _replace_text(path: Path, text: str) -> None:
    """Write *path* through a temporary file, so a job killed mid-write leaves the previous version, not half a file.

    The temporary name starts with a dot, so load_results never reads it.
    """
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def transcript(result: SessionResult) -> str:
    """The session as Markdown: what was asked, how it ended, every check with its status, the commands run and the
    conversation."""
    lines = [f"# {result.test_name}", ""]
    lines.append(f"**Outcome:** {result.outcome or 'none recorded'} | **Duration:** {result.duration_seconds}s")
    lines.append(f"**Run:** {result.run_id} | **Prompt:** {result.initial_prompt}")
    lines.append(f"**Host:** {result.host or 'unspecified'}")
    if result.artifacts or result.missing_artifacts:
        lines += [
            "",
            "## Native evidence",
            *(f"- [{Path(path).name}]({Path(path).as_uri()})" for path in result.artifacts),
            *(f"- missing, not archived: `{path}`" for path in result.missing_artifacts),
        ]
    if result.failure_reason:
        lines += ["", "**Failure:**", "```", result.failure_reason.strip(), "```"]
    if result.traceback:
        lines += ["", "**Traceback:**", "```", result.traceback.strip(), "```"]
    if result.checks:
        counts = Counter(check.status for check in result.checks)
        tally = ", ".join(f"{counts[status]} {status}" for status in ("pass", "fail", "warn") if counts[status])
        lines += ["", f"## Checks ({tally})"]
        for check in result.checks:
            lines.append(f"- {check.status}: {check.name} ({check.category})")
            lines += [f"  > {line}" for line in (check.details or "").strip().splitlines()]
    commands = result.tool_inputs()
    lines += ["", f"## Tool calls ({len(commands)})", *(f"- `{command}`" for command in commands), "", "## Transcript"]
    for turn in result.turns:
        stamp = turn.timestamp[11:19]
        if turn.type == "tool_use" and turn.tool:
            lines += ["", f"### [{stamp}] {turn.role}: {turn.tool.name}", "```", turn.tool.input or "", "```"]
        elif turn.type == "tool_result" and turn.tool:
            mark = "ok" if turn.tool.exit_code == 0 else "error"
            lines += ["", f"> {mark}: {(turn.tool.output or '').strip()}"]
        else:
            lines += ["", f"### [{stamp}] {turn.role}", f"> {turn.content}"]
    return "\n".join(lines) + "\n"


def record(results_dir: Path, run_id: str, result: SessionResult, checks: CheckCollector) -> Path:
    """Store every check, and the outcome they decide, before asserting, so a failing scenario still reaches the
    reliability report.

    The checks decide pass or fail only when the session driver recorded no outcome, as CheckCollector.finalize()
    describes. A session that ended early keeps its outcome, and its checks are stored with it.
    """
    checks.finalize(result)
    return write_result(results_dir, run_id, result)


@dataclass(frozen=True)
class RunResults:
    """The sessions of one run that could be read, and the result files that could not."""

    records: list[Record]
    unreadable: list[Path]


def load_run(results_dir: Path, run_id: str) -> RunResults:
    """Every session of a run, oldest first, plus the result files that are damaged or not results at all."""
    records, unreadable = [], []
    for path in sorted((results_dir / run_id).glob("session_*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            session = doc["session"]
            records.append(
                Record(
                    test_name=canonical_name(session.get("test_name", path.stem)),
                    outcome=session.get("outcome") or "unknown",
                    failure_reason=session.get("failure_reason"),
                    started_at=session.get("started_at", ""),
                    ended_at=session.get("ended_at") or session.get("started_at", ""),
                    duration_seconds=float(session.get("duration_seconds") or 0.0),
                    turn_count=len(doc.get("turns", [])),
                    path=path.resolve(),
                )
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):  # ValueError covers bad JSON and UTF-8
            unreadable.append(path.resolve())
    return RunResults(records, unreadable)


def load_results(results_dir: Path, run_id: str) -> list[Record]:
    """Every readable session of a run, oldest first. load_run() also lists the files that could not be read."""
    return load_run(results_dir, run_id).records
