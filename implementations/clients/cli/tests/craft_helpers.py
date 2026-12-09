"""Complete SDK revisions for local workspace tests."""

from pathlib import Path

import yaml
from csp_sdk.model import UserUri, VerifiedRevision
from csp_sdk.model.revision import File, RevisionFiles, complete_authored_revision

CRAFT_ID = "craft_3ry5622s1j9ptv7b1swjq1y9qd"


def write_craft(
    directory: Path,
    *,
    name: str = "retry-with-backoff",
    body: str = "Use bounded retries.\n",
    identity: str = CRAFT_ID,
    **metadata: object,
) -> VerifiedRevision:
    fields = {
        "name": name,
        "description": "Bound transient failures with retries.",
        "kinds": ["procedure"],
        "applicability_contexts": ["An API returns a transient failure."],
        **metadata,
    }
    raw = f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n{body}".encode()
    revision = complete_authored_revision(
        RevisionFiles((File("CRAFT.md", raw),)),
        identity=identity,
        by="github.com/alice",
        at="2026-11-05T01:02:03.456Z",
        environment={"csp.client.name": "cli", "csp.client.version": "0.14.0"},
    )
    directory.mkdir(parents=True, exist_ok=True)
    for file in revision.files.files:
        target = directory / file.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(file.content)
        if file.executable:
            target.chmod(0o755)
    return revision


def write_store(root: Path, store, *revisions: VerifiedRevision) -> None:
    """Write an SDK file-store snapshot for local readers, including authoritative indices."""
    from csp_sdk.model.documents import dump
    from csp_sdk.model.index import RevisionPublication
    from csp_sdk.model.publication import select_revision

    base = root / ".csp_store"
    base.mkdir(parents=True, exist_ok=True)
    (base / "csp_store.json").write_bytes(
        dump(
            {
                "csp_spec": "0.19.0",
                "uri": str(store),
                "name": "Test store",
                "description": "Test crafts",
                "guidelines": "Review before use",
                "tags": [],
                "curator": {"uri": "github.com/alice"},
            }
        )
    )
    for revision in revisions:
        index = select_revision(
            store,
            None,
            revision,
            RevisionPublication("2026-11-05T02:00:00.000Z", UserUri("github.com/alice"), None, None),
        )
        directory = base / "crafts" / revision.metadata.id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "craft_index.json").write_bytes(index.raw)
        for file in revision.files.files:
            target = directory / "revisions" / revision.digest.removeprefix("sha256:") / file.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.content)
            target.chmod(0o755 if file.executable else 0o644)
