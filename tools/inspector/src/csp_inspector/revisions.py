"""Prepare validated revision files for publication."""

import yaml
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.documents import load
from csp_sdk.model.identity import craft_id
from csp_sdk.model.metadata import MAX_METADATA_BYTES
from csp_sdk.model.revision import File, RevisionFiles, build_authored_revision
from csp_sdk.rpc.wire import array, decode_content, encode_publication, object_value, string


def with_craft_id(file: File, identity: str) -> File:
    header, body, _ = split_craft_document(file.content)
    metadata = load(header, file.path, yaml_document=True, limit=MAX_METADATA_BYTES)
    if metadata.get("id") == identity:
        return file
    metadata["id"] = identity
    frontmatter = yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True).encode("utf-8")
    return File(file.path, b"---\n" + frontmatter + b"---\n" + body.encode("utf-8"), file.executable)


def prepare_files(value: object) -> dict[str, object]:
    fields = object_value(value, {"files"}, {"craft_id"})
    identity = craft_id(string(fields["craft_id"])) if "craft_id" in fields else None
    entries = array(fields["files"])
    decoded = []
    media_types = {}
    for entry in entries:
        record = object_value(entry, {"path"}, {"text", "base64", "media_type", "executable"})
        path = string(record["path"])
        executable = record.get("executable", False)
        if type(executable) is not bool:
            raise ValueError("executable must be a boolean")
        if "media_type" in record:
            media_types[path] = string(record["media_type"])
        file = File(path, decode_content({k: v for k, v in record.items() if k in {"text", "base64"}}), executable)
        if identity and file.path == CRAFT_DOCUMENT_FILENAME:
            file = with_craft_id(file, identity)
        decoded.append(file)
    revision = build_authored_revision(RevisionFiles(tuple(decoded)), media_types=media_types)
    return encode_publication(revision.files)
