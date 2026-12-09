"""Read exact local authoring bytes and prepare a complete SDK revision."""

import stat
from collections.abc import Iterator
from pathlib import Path

from csp_sdk.model.documents import MAX_FILE_BYTES
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    MAX_BUNDLE_BYTES,
    File,
    RevisionFiles,
    VerifiedRevision,
    build_authored_revision,
    digest,
    verify_revision,
)

from csp.workspace.providers._io import is_within

# One file under a craft folder: ``(relative path, content, error)``. ``error`` is ``None`` on
# success, ``"path-traversal"`` for a link that escapes the craft root, or ``"unreadable"`` on
# ``OSError``. ``content`` is ``None`` when ``error`` is set.
CraftFileEntry = tuple[str, bytes | None, str | None]


def read_revision(directory: Path, *, exclude: tuple[str, ...] = ()) -> VerifiedRevision:
    bundle = read_files(directory, exclude=exclude)
    manifests = [file for file in bundle.files if file.path == CRAFT_MANIFEST_FILENAME]
    if manifests:
        return verify_revision(bundle, digest(manifests[0].content))
    return build_authored_revision(bundle)


def read_files(directory: Path, *, exclude: tuple[str, ...] = ()) -> RevisionFiles:
    """Read every regular file under *directory* as exact bytes, within the SDK size limits."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("craft path must be a real directory")
    files = []
    total = 0
    for path in sorted(directory.rglob("*")):
        if path.relative_to(directory).as_posix() in exclude:
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"unsupported craft file: {path.relative_to(directory)}")
        if path.name != CRAFT_MANIFEST_FILENAME or path.parent != directory:
            total += info.st_size
        if info.st_size > MAX_FILE_BYTES or total > MAX_BUNDLE_BYTES:
            raise ValueError("craft exceeds the SDK file or revision size limit")
        files.append(File(path.relative_to(directory).as_posix(), path.read_bytes(), bool(info.st_mode & 0o111)))
    return RevisionFiles(tuple(files))


def iter_craft_files(directory: Path) -> Iterator[CraftFileEntry]:
    """Yield every file under *directory*, reporting links and unreadable files instead of raising."""
    if not is_within(directory, directory.parent):
        raise ValueError("craft path escapes its directory")
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        rel = str(path.relative_to(directory))
        if not is_within(path, directory):
            yield rel, None, "path-traversal"
            continue
        try:
            content = path.read_bytes()
        except OSError:
            yield rel, None, "unreadable"
            continue
        yield rel, content, None
