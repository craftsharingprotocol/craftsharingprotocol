"""Render the telemetry disclosure into the analytics reference page.

The page carries a marker pair; everything between the markers is replaced.

Run as:
    python -m csp_cli_tools.notice_doc
    python -m csp_cli_tools.notice_doc --check
"""

from __future__ import annotations

import argparse
import pathlib
import sys

from csp.ops.analytics.notice import render_body

PAGE = pathlib.Path(__file__).resolve().parents[1] / "docs" / "workspace" / "analytics.md"
BEGIN = "<!-- generated:telemetry-notice BEGIN -->"
END = "<!-- generated:telemetry-notice END -->"
NOTICE = (
    "<!-- Rendered from the telemetry event definitions by `make schemas`. "
    "Edits between the markers are overwritten. -->"
)


class MarkerError(Exception):
    """The page is missing its marker pair, or has them out of order."""


def splice(text: str, body: str) -> str:
    start, stop = text.find(BEGIN), text.find(END)
    if start < 0 or stop < 0 or stop < start:
        raise MarkerError(f"missing or misordered {BEGIN} / {END}")
    return f"{text[:start]}{BEGIN}\n{NOTICE}\n\n{body}\n\n{END}{text[stop + len(END) :]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report staleness instead of rewriting")
    parser.add_argument("--page", type=pathlib.Path, default=PAGE)
    args = parser.parse_args(argv)

    old = args.page.read_text()
    try:
        new = splice(old, render_body())
    except MarkerError as exc:
        print(f"  error {args.page.name}: {exc}")
        return 1
    if new == old:
        return 0
    if args.check:
        print(f"  stale {args.page.name}: run `make schemas`")
        return 1
    args.page.write_text(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
