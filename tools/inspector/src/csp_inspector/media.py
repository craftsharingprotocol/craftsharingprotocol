"""Load supported media from a pinned, verified Craft file."""

from collections.abc import Callable

from csp_sdk.backend import FileLink
from csp_sdk.client.stdio import RpcAssetRetrieval, RpcRetrieval
from csp_sdk.client.transport import StdioSession
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import check_path
from csp_sdk.rpc.wire import object_value

AUTO_PREVIEW_MAX_BYTES = 10_000_000
PREVIEW_TYPES = {
    "image/png": "image",
    "image/jpeg": "image",
    "image/gif": "image",
    "image/webp": "image",
    "image/avif": "image",
    "video/mp4": "video",
    "video/webm": "video",
    "video/ogg": "video",
    "audio/mpeg": "audio",
    "audio/mp4": "audio",
    "audio/wav": "audio",
    "audio/ogg": "audio",
    "application/pdf": "pdf",
}


class PreviewTooLarge(ValueError):
    def __init__(self, size: int) -> None:
        super().__init__("Preview requires confirmation for this file size.")
        self.size = size


def _media_signature(media_type: str, content: bytes) -> bool:
    if media_type == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff")
    if media_type == "image/gif":
        return content[:6] in (b"GIF87a", b"GIF89a")
    if media_type in ("image/webp", "audio/wav"):
        return content[:4] == b"RIFF" and content[8:12] == (b"WEBP" if media_type == "image/webp" else b"WAVE")
    if media_type == "image/avif":
        return content[4:8] == b"ftyp" and content[8:12] in (b"avif", b"avis")
    if media_type in ("video/mp4", "audio/mp4"):
        return content[4:8] == b"ftyp"
    if media_type == "video/webm":
        return content.startswith(b"\x1a\x45\xdf\xa3")
    if media_type in ("video/ogg", "audio/ogg"):
        return content.startswith(b"OggS")
    if media_type == "audio/mpeg":
        return content.startswith(b"ID3") or (len(content) >= 2 and content[0] == 255 and content[1] & 224 == 224)
    return media_type == "application/pdf" and content.startswith(b"%PDF-")


def preview_file(
    session: StdioSession, request: object, download: Callable[[FileLink], bytes] | None
) -> tuple[bytes, str]:
    fields = object_value(request, {"craft_uri", "path"}, {"confirm"})
    if type(fields.get("confirm", False)) is not bool:
        raise TypeError("preview confirmation must be a boolean")
    if not isinstance(fields["craft_uri"], str) or not isinstance(fields["path"], str):
        raise TypeError("choose a Craft URI and file path")
    uri, path = CraftUri.parse(fields["craft_uri"]), fields["path"]
    selected = uri.digest
    if selected is None:
        raise ValueError("file previews require a pinned revision")
    check_path(path)
    manifest = RpcRetrieval(session).fetch_content(uri).content.manifest
    record = manifest.files.get(path)
    if record is None:
        raise ValueError("file is not in the pinned manifest")
    if record.media_type not in PREVIEW_TYPES:
        raise ValueError("Preview is not supported for this file type.")
    if record.size > AUTO_PREVIEW_MAX_BYTES and not fields.get("confirm", False):
        raise PreviewTooLarge(record.size)

    file = RpcAssetRetrieval(session, download=download).fetch_asset(uri, path, manifest=manifest)
    if not _media_signature(record.media_type, file.content):
        raise ValueError("File contents do not match the declared media type.")
    return file.content, record.media_type
