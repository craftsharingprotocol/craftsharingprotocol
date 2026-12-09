"""Workspace file and draft store validation."""

from __future__ import annotations

from collections.abc import Iterator

import yaml

from csp.workflow.document_validation import ValidationResult, failure, validate_file_store
from csp.workspace import Workspace


def validate_standard_files(ws: Workspace) -> Iterator[ValidationResult]:
    """Check workspace files and an initialized local draft store without network access."""
    path = ws.vault.stores_yml
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        yield failure(str(path), "stores", exc)
    else:
        try:
            ws.vault.stores_fs_provider().validate()
        except (OSError, ValueError, yaml.YAMLError) as exc:
            yield failure(str(path), "stores", exc)
        else:
            yield ValidationResult(str(path), "stores")

    provider = ws.draft_store_fs_provider()
    try:
        uri = provider.uri()
        path = provider.path()
        path.lstat()
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        yield failure("draft-store", "store_metadata", exc)
        return
    yield from validate_file_store(uri, state=ws.vault.craft_state_fs_provider())
