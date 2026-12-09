#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.2.0"]
# ///
"""Build the portable manifest and bundled CLI references from their canonical sources."""

import argparse
import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_FIELDS = ("name", "version", "description", "author", "homepage", "repository", "license", "keywords")


def manifest_file(package: Path) -> tuple[dict[str, object], str]:
    source = json.loads((package / ".claude-plugin/plugin.json").read_text())
    manifest: dict[str, object] = {"$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"}
    manifest.update({key: source[key] for key in MANIFEST_FIELDS if key in source})
    manifest["extensions"] = {"com.openai": {"hooks": {}}}
    return source, json.dumps(manifest, indent=2) + "\n"


class PageLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a" and (href := dict(attrs).get("href")):
            self.hrefs.append(href)


def linked_pages(content: str, origin: Path, directory: Path) -> set[Path]:
    links = PageLinks()
    links.feed(MarkdownIt().render(content))
    pages = set()
    for href in links.hrefs:
        url = urlsplit(href)
        if url.scheme or url.netloc or url.path.startswith("/"):
            continue
        path = Path(os.path.normpath(origin.parent / unquote(url.path)))
        if url.path and path.suffix == ".md" and path.is_relative_to(directory):
            pages.add(path.relative_to(directory))
    return pages


def package_files(root: Path) -> dict[Path, str]:
    package = root / "implementations/plugins/csp"
    source, manifest = manifest_file(package)
    files = {package / "plugin.json": manifest}
    docs = root / "implementations/clients/cli/docs"
    if not docs.is_dir():
        raise ValueError("CLI reference sources are missing. Run make cli-reference.")

    references = package / "references"
    pending: set[Path] = set()
    for skill in (package / "skills").rglob("*.md"):
        pending.update(linked_pages(skill.read_text(), skill, references))

    while pending:
        page = pending.pop()
        path = docs / page
        if references / page in files:
            continue
        if not path.resolve().is_relative_to(docs.resolve()) or not path.is_file():
            raise ValueError(f"Missing or invalid linked CLI page: {path}")
        content = path.read_text()
        pending.update(linked_pages(content, path, docs))

        def link(match: re.Match[str], origin: Path = path) -> str:
            target = match[1]
            if target.startswith(("#", "/")) or ":" in target:
                return match[0]
            name, separator, fragment = target.partition("#")
            resolved = (origin.parent / name).resolve()
            if resolved.is_relative_to(docs.resolve()):
                return match[0]
            location = resolved.relative_to(root.resolve()).as_posix()
            url = f"{source['repository']}/blob/main/{location}"
            return "](" + url + separator + fragment

        files[references / page] = re.sub(r"\]\(([^)\s]+)", link, content)
    return files


def build(root: Path, *, check: bool) -> list[Path]:
    files = package_files(root)
    package = root / "implementations/plugins/csp"
    references = package / "references"
    stale = []
    if references.is_symlink():
        if check:
            return [references]
        references.unlink()
    for path, content in files.items():
        if not path.parent.resolve().is_relative_to(package.resolve()):
            raise ValueError(f"package path escapes plugin root: {path}")
        if path.is_symlink() or not path.exists() or path.read_text() != content:
            stale.append(path)
            if not check:
                path.unlink(missing_ok=True)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
    if references.exists():
        for path in sorted(references.rglob("*"), reverse=True):
            if (path.is_file() or path.is_symlink()) and path not in files:
                stale.append(path)
                if not check:
                    path.unlink()
            elif not check and path.is_dir() and not any(path.iterdir()):
                path.rmdir()
    return stale


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if generated package files are stale")
    args = parser.parse_args()
    stale = build(ROOT, check=args.check)
    if args.check and stale:
        print("Plugin package is stale. Run make plugin-package:")
        for path in stale:
            print(f"  {path.relative_to(ROOT)}")
        return 1
    print(f"Plugin package {'checked' if args.check else 'generated'}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
