"""Installed package identity from Python distribution metadata."""

from __future__ import annotations

import json
import platform
import re
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from urllib.parse import unquote, urlsplit

import csp


def installation_details() -> dict[str, str]:
    details = {
        "version": csp.__version__,
        "python": platform.python_version(),
        "location": str(Path(csp.__file__).resolve().parent),
    }
    try:
        recorded = distribution("csp").read_text("direct_url.json")
    except PackageNotFoundError:
        return details
    if recorded is None:
        return details
    origin = json.loads(recorded)
    if not isinstance(origin, dict):
        raise ValueError("direct_url.json must contain an object")
    if not isinstance(origin.get("url"), str):
        raise ValueError("direct_url.json requires a URL")
    url = urlsplit(origin["url"])
    directory = origin.get("dir_info", {})
    vcs = origin.get("vcs_info", {})
    if not isinstance(directory, dict) or not isinstance(vcs, dict):
        raise ValueError("invalid direct_url.json provenance")
    if directory.get("editable") is True:
        if url.scheme != "file" or url.netloc not in ("", "localhost") or not url.path.startswith("/"):
            raise ValueError("editable installation requires a local file URL")
        details["source_path"] = str(Path(unquote(url.path)).resolve())
    if vcs.get("vcs") == "git":
        commit = vcs.get("commit_id", "")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", commit):
            raise ValueError("Git installation requires a full commit_id in direct_url.json")
        if url.scheme == "file" and url.netloc in ("", "localhost") and url.path.startswith("/"):
            details["repository"] = Path(unquote(url.path)).as_uri().removesuffix(".git")
        elif url.hostname and url.path.strip("/"):
            host = url.hostname + (f":{url.port}" if url.port else "")
            details["repository"] = f"{host}/{url.path.strip('/').removesuffix('.git')}"
        else:
            raise ValueError("Git installation requires a repository URL in direct_url.json")
        details["commit"] = commit.lower()
    return details
