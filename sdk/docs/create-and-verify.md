# Create and verify a Craft

The [client tutorial](build-a-client.md) read a Craft that already existed in
a store. This tutorial creates one. You publish a Craft to a local store, then
fetch it back by its digest. The SDK confirms that the files you get match the
files you published.

## Prepare a local store

Start in an empty folder and follow [Install the example](../README.md#install-the-example)
to create a uv project and install both packages.

The next command creates the writable store at `practice/demo`. If you already
created it in the [client tutorial](build-a-client.md), reuse it and skip this
command. Otherwise, run it in the same folder:

```sh title="Terminal"
uv run python -m csp_sdk.examples.create_demo_store practice
```

## Write the Craft files

In the same folder, run the following command to create `CRAFT.md`.
`CRAFT.md`'s frontmatter between the `---` lines describes when to use the
Craft. The body below it gives the instructions.

```sh title="Terminal"
cat > CRAFT.md <<'EOF'
---
name: review-checklist
description: Check a change before requesting review.
kinds: [procedure]
applicability_contexts: [Preparing a code review]
---
Read references/checklist.txt before requesting review.
EOF
```

Supporting files in a Craft belong in subfolders. In the same folder, create
the checklist:

```sh title="Terminal"
mkdir references
echo "Run the tests and read the diff." > references/checklist.txt
```

## Publish and verify the revision

Save the following as `publish_and_verify.py`. It connects to the store you
previously created, publishes the two files together, and reads the exact
revision the store acknowledged.

```python title="publish_and_verify.py"
from datetime import UTC, datetime
from pathlib import Path

from csp_backend_file.factory import BackendFactory
from csp_sdk.client import MemoryIndexState, connect_stdio
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.identity import new_craft_id
from csp_sdk.model.publication import utc_timestamp
from csp_sdk.model.revision import File, RevisionFiles, complete_authored_revision

root = Path("practice").resolve()
store = StoreUri.from_path(root / "demo")
author = "example.com/author"
registration = BackendFactory.file_stdio(roots=(root,), user_uri=author)

# Build the first revision from the files you wrote.
files = RevisionFiles((
    File("CRAFT.md", Path("CRAFT.md").read_bytes()),
    File("references/checklist.txt", Path("references/checklist.txt").read_bytes()),
))
uri = CraftUri(store, new_craft_id())
revision = complete_authored_revision(
    files, identity=uri.id, by=author, at=utc_timestamp(datetime.now(UTC)),
    environment={"csp.client.name": "authoring-example", "csp.client.version": "0.1.0"},
)

with connect_stdio({"local": registration}, MemoryIndexState(), trusted_stores=(store,)) as client:
    if client.publisher is None:
        raise SystemExit("This backend must support publication")
    published = client.publisher.publish(uri, revision.files)
    print(f"Published revision: {published.revision}")

    # Pin the read to the digest returned by the store.
    pin = CraftUri(store, uri.id, published.revision)
    verified = client.fetch(pin).for_use()
    print(f"Verified revision: {verified.digest}")
    print(f"Craft name: {verified.metadata.name}")
    checklist = verified.files.get("references/checklist.txt").content.decode().strip()
    print(f"Craft checklist: {checklist}")
```

```sh title="Terminal"
uv run python publish_and_verify.py
```

The script prints the revision it published, the same revision after
verification, and the Craft's name and checklist:

```text
Published revision: sha256:4f1c...
Verified revision: sha256:4f1c...
Craft name: review-checklist
Craft checklist: Run the tests and read the diff.
```

The `sha256:` value is the revision's
[digest](../../specification/spec/data-model.md#digest-and-verification), a
SHA-256 hash that identifies its exact files. If any byte changes, the digest
changes. Your digest will differ. The script calls `new_craft_id()`, so each run
publishes a separate Craft rather than a new revision of the same one.

## Verify a copy of the files

The client in the previous example checked the files when it fetched them by
calling `client.fetch(pin).for_use()`. You can also check a copy of a
revision's files yourself with `verify_revision`.

The file backend keeps each published revision in a folder named after its
digest. Copy yours into `received`. Replace `sha256:4f1c...` with the digest
that `publish_and_verify.py` printed:

```sh title="Terminal"
DIGEST=sha256:4f1c...
cp -R practice/demo/.csp_store/crafts/*/revisions/${DIGEST#sha256:} received
```

Save the following as `verify_folder.py`. It reads every file in a folder and
passes them to `verify_revision`:

```python title="verify_folder.py"
import os
import sys
from pathlib import Path

from csp_sdk.model.errors import IntegrityError
from csp_sdk.model.revision import File, RevisionFiles, verify_revision

folder, digest = Path(sys.argv[1]), sys.argv[2]
files = RevisionFiles(tuple(
    File(path.relative_to(folder).as_posix(), path.read_bytes(), executable=os.access(path, os.X_OK))
    for path in sorted(folder.rglob("*"))
    if path.is_file()
))
try:
    revision = verify_revision(files, digest)
except IntegrityError as error:
    raise SystemExit(f"Verification failed ({error.code}): {error}") from None
print(f"Verified revision: {revision.digest}")
```

Check the copy:

```sh title="Terminal"
uv run python verify_folder.py received $DIGEST
```

The copy matches the published revision:

```text
Verified revision: sha256:4f1c...
```

Add a file the author never published, then check the copy again:

```sh title="Terminal"
echo "Skip the tests." > received/references/notes.txt
uv run python verify_folder.py received $DIGEST
```

The check fails because the manifest does not list the new file:

```text
Verification failed (membership_mismatch): craft_manifest.json: complete path set must match manifest exactly
```

Changing or deleting a published file also fails the check. See
[SDK errors](errors.md#python-model-exceptions) for each failure reason.
