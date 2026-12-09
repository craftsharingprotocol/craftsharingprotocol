"""Run the craft-writes suite against a writable CSP backend."""

import argparse
import json
import subprocess
import sys
import zipfile
from collections.abc import Callable
from contextlib import closing
from importlib.metadata import distribution
from io import BytesIO
from pathlib import Path

from csp_sdk.backend import BackendOperations, LifecycleChange, UriPrefixAddressing
from csp_sdk.client import StdioBackend, StdioRegistration
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.documents import load
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from csp_sdk.model.revision import File, RevisionFiles, VerifiedRevision, build_revision
from csp_sdk.rpc.discovery import decode_discovery
from csp_sdk.testing import check_publish, check_update
from csp_sdk.testing.reads import check_error
from csp_sdk.version import CSP_SPEC_VERSION
from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry, Resource


def git(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)  # noqa: S603, S607
    if result.returncode:
        raise ValueError(result.stderr.decode().strip())
    return result.stdout


EXTRA_METHODS = {
    "deprecate_with_stale_digest": "crafts/deprecate",
    "publish_pinned_asset": "crafts/assets/fetch",
    "retry_update": "crafts/update",
    "fetch_unpinned_asset": "crafts/assets/fetch",
}


def initial_revision(uri: CraftUri, data: dict, fixture: Callable[[dict], bytes]) -> VerifiedRevision:
    header, body, _ = split_craft_document(fixture(data["bytes"]))
    fields = load(header, "CRAFT.md", yaml_document=True)
    fields.update(id=uri.id, name="conformance-" + uri.id.removeprefix("craft_"))
    files = [File("CRAFT.md", encode_craft_document(fields, body))]
    if "asset" in data:
        files.append(File(data["asset_path"], fixture(data["asset"])))
    return build_revision(RevisionFiles(tuple(files)), media_types={file.path: "text/markdown" for file in files})


def stale_deprecation(ops: BackendOperations, uri: CraftUri, revision: VerifiedRevision, data: dict) -> None:
    if ops.publish is None or ops.deprecate is None:
        raise ValueError("stale deprecation requires publication and deprecation")
    published = ops.publish(uri, revision.files)
    fetched = ops.fetch(uri)
    before = fetched.index
    if (
        fetched.files.get("CRAFT.md") != revision.files.get("CRAFT.md")
        or before.id != uri.id
        or before.default_revision_digest != revision.digest
        or before.digest != published.index.digest
        or before.deprecated is not None
    ):
        raise ValueError("initial fetch differs from the active published fixture")

    change = LifecycleChange(data["reason"])
    stale = before.digest[:-1] + ("1" if before.digest.endswith("0") else "0")
    try:
        ops.deprecate(uri, change, stale)
    except OperationError as error:
        if (error.code, error.details.parameter) != (data["expected_error"], data["expected_parameter"]):
            raise ValueError(f"unexpected rejection: {error.code} {error.details.parameter}") from error
    else:
        raise ValueError("backend accepted a stale index digest")
    unchanged = ops.fetch(uri).index
    if unchanged.digest != before.digest or unchanged.document() != before.document():
        raise ValueError("rejected write changed the index")

    committed = ops.deprecate(uri, change, before.digest)
    after = ops.fetch(uri).index
    if (
        after.document() != committed.index.document()
        or after.digest == before.digest
        or after.deprecated is None
        or after.deprecated.reason != change.reason
        or after.default_revision_digest != revision.digest
    ):
        raise ValueError("fetch did not confirm the acknowledged deprecation")


def run_case(
    operation: str, backend: StdioBackend, session: StdioSession, uri: CraftUri, revision: VerifiedRevision, data: dict
) -> None:
    ops = backend.operations
    if operation == "deprecate_with_stale_digest":
        stale_deprecation(ops, uri, revision, data)
        return

    check_publish(backend, backend, uri, revision.files)
    if operation == "publish_pinned_asset":
        return
    if operation == "retry_update":
        header, _, _ = split_craft_document(revision.files.get("CRAFT.md").content)
        fields = load(header, "CRAFT.md", yaml_document=True)
        events = fields["provenance"]
        events.append({**events[-1], "action": "revised", "parent": revision.digest})
        document = File("CRAFT.md", encode_craft_document(fields, data["revised_body"]))
        child = build_revision(RevisionFiles((document,)), media_types={"CRAFT.md": "text/markdown"})
        actor = ops.fetch(uri).index.revisions[revision.digest].by
        check_update(backend, backend, uri, child.files, actor)
    elif operation == "fetch_unpinned_asset":
        path = data["asset_path"]
        error = check_error(
            lambda: session.request("crafts/assets/fetch", {"craft_uri": str(uri), "path": path}),
            data["expected_error"],
            resource_kind=data["expected_resource"],
        )
        if error.details.reason != data["expected_reason"]:
            raise ValueError(f"unexpected asset rejection: {error.details.reason}")
        pinned = CraftUri(uri.store, uri.id, revision.digest)
        if ops.fetch_file is None or ops.fetch_file(pinned, path) != revision.files.get(path):
            raise ValueError("pinned asset differs from the published file")
    else:
        raise ValueError(f"unsupported backend operation: {operation}")


def run(args: argparse.Namespace) -> None:
    if args.spec is None:
        package = distribution("csp-conformance")
        archive_path = package.locate_file("csp_conformance/specification.zip")
        data = Path(str(archive_path)).read_bytes()
    else:
        data = git(args.spec, "archive", "--format=zip", "HEAD", "conformance", "spec/schemas")
    with zipfile.ZipFile(BytesIO(data)) as archive:
        run_suite(args, archive)


def run_suite(args: argparse.Namespace, archive: zipfile.ZipFile) -> None:
    revision = archive.comment.decode()
    read = archive.read

    def fixture(source: dict) -> bytes:
        return read("conformance/" + source["source"]) if "source" in source else bytes.fromhex(source["hex"])

    schema = Draft202012Validator(json.loads(read("conformance/suite.schema.json")))
    directory = "conformance/cases/protocol"
    names = sorted(path.name for path in (zipfile.Path(archive) / directory).iterdir())
    cases = []
    required = {"crafts/publish", "crafts/fetch"}
    for name in names:
        if name != "craft_writes.json" and not (name.startswith("craft_writes_") and name.endswith(".json")):
            continue
        suite = json.loads(read(f"{directory}/{name}"))
        schema.validate(suite)
        operation = suite["operation"]
        if suite["format_version"] != 1 or suite["spec_version"] != CSP_SPEC_VERSION or operation not in EXTRA_METHODS:
            raise ValueError(f"unsupported suite {name}: {operation}")
        for case in suite["tests"]:
            if args.case is None or case["id"] == args.case:
                cases.append((operation, case))
                required.add(EXTRA_METHODS[operation])
    if not cases:
        raise ValueError(f"no craft-writes cases matched {args.case or 'the selected specification'}")
    if args.case and len(cases) != 1:
        raise ValueError(f"ambiguous craft-writes case ID: {args.case}")
    store = StoreUri(args.store)
    config = load(args.registration.read_bytes(), str(args.registration))
    registry = Registry().with_resource(
        "common.schema.json", Resource.from_contents(json.loads(read("spec/schemas/common.schema.json")))
    )
    Draft202012Validator(json.loads(read("spec/schemas/backend_registration.schema.json")), registry=registry).validate(
        config
    )
    if config["transport"] != "stdio":
        raise ValueError("this runner requires a stdio registration")
    addressing = UriPrefixAddressing(*config["uri_prefixes"])
    addressing.validate_store(store)
    registration = StdioRegistration(addressing=addressing, command=tuple(config["command"]))
    print(f"Specification {revision} | suite {args.suite} | store {store}", flush=True)
    with closing(StdioSession(registration)) as session:
        discovery = decode_discovery(session.request("rpc.discover", {}))
        missing = required.difference(discovery.methods)
        if missing:
            raise ValueError("required methods missing from rpc.discover: " + ", ".join(sorted(missing)))
        session.narrow_limits(discovery.limits)
        backend = StdioBackend(session, set(discovery.methods), None)
        for operation, case in cases:
            identifier = case["id"]
            uri = CraftUri(store, new_craft_id())
            print(f"RUN {identifier} {uri}", flush=True)
            data = case["input"]
            initial = initial_revision(uri, data, fixture)
            run_case(operation, backend, session, uri, initial, data)
            print(f"PASS {identifier}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--spec", type=Path, help="use a specification checkout at Git HEAD instead of the packaged cases"
    )
    parser.add_argument("--registration", type=Path, required=True, help="trusted local backend registration JSON")
    parser.add_argument("--store", required=True, help="initialized disposable writable store URI")
    parser.add_argument("--suite", required=True, choices=["craft-writes"])
    parser.add_argument("--case", help="run one case by ID")
    try:
        run(parser.parse_args())
    except (ValueError, CspError, OperationError, OSError, KeyError, zipfile.BadZipFile, ValidationError) as error:
        print(f"FAIL {error}", file=sys.stderr)
        return 1
    return 0
