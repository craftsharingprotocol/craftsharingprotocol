"""Generate current workspace JSON Schemas from the CLI's file models."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema

from csp.formats.auditors import AuditorRegistry, AuditorRequest, AuditorResponse, PipelineAuditRecord
from csp.formats.craft_loaded import CraftLoadedEvent
from csp.formats.craft_state import StageAuditOutput
from csp.formats.servers import ServersConfig
from csp.workspace.config import CspConfig
from csp.workspace.declines import Decline
from csp.workspace.store_registry import StoresConfig

# Schema name: (runtime model, workspace reference page).
WORKSPACE_MODELS: dict[str, tuple[type[BaseModel], str]] = {
    "config": (CspConfig, "config.yml.md"),
    "stores": (StoresConfig, "stores.yml.md"),
    "servers": (ServersConfig, "servers.yml.md"),
    "audit_agent_reply": (StageAuditOutput, "audit-records.md"),
    "audit_record": (PipelineAuditRecord, "audit-records.md"),
    "auditors": (AuditorRegistry, "auditors.yml.md"),
    "auditor_request": (AuditorRequest, "auditors.yml.md"),
    "auditor_response": (AuditorResponse, "auditors.yml.md"),
    "decline": (Decline, "declines.md"),
    "craft_loaded": (CraftLoadedEvent, "csp.craft.loaded.jsonl.md"),
}

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "workspace"


def workspace_schema(name: str) -> dict:
    """Describe the current persisted shape, including file aliases and URI strings."""
    model, _ = WORKSPACE_MODELS[name]
    return {
        "$schema": GenerateJsonSchema.schema_dialect,
        **model.model_json_schema(by_alias=True, mode="serialization"),
    }


def generate_schemas(out: Path = DEFAULT_OUT, *, check: bool = False) -> list[Path]:
    """Write current workspace schemas, or return stale paths when checking."""
    paths = []
    for name in WORKSPACE_MODELS:
        path = out / f"{name}.schema.json"
        content = json.dumps(workspace_schema(name), indent=2) + "\n"
        if check:
            if not path.is_file() or path.read_text() != content:
                paths.append(path)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            paths.append(path)
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check", action="store_true", help="Report missing or stale schemas without writing")
    args = parser.parse_args()
    paths = generate_schemas(args.out, check=args.check)
    for path in paths:
        print(f"{'stale' if args.check else 'wrote'} {path}")
    return 1 if args.check and paths else 0


if __name__ == "__main__":
    raise SystemExit(main())
