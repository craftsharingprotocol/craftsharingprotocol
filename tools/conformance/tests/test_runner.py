"""Exercise the installed runner against a disposable file store over stdio."""
# ruff: noqa: S101, S603

import json
import subprocess
import sys
from pathlib import Path

import pytest
from csp_sdk.model.identity import StoreUri

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    ("writable", "case"),
    [(True, None), (True, "publish-pinned-asset"), (False, None), (False, "publish-pinned-asset")],
)
def test_craft_writes(tmp_path: Path, writable: bool, case: str | None) -> None:
    root = tmp_path.resolve()
    store = str(StoreUri.from_path(root))
    actor = "example.com/author"
    control = root / ".csp_store"
    control.mkdir(mode=0o700)
    (control / "csp_store.json").write_text(
        json.dumps(
            {
                "csp_spec": "0.19.0",
                "uri": store,
                "name": "sandbox",
                "description": "Conformance",
                "guidelines": "Test Crafts",
                "tags": [],
                "curator": {"uri": actor},
            }
        )
    )
    target = json.loads((ROOT / "tools/conformance/examples/file.json").read_text())
    target["uri_prefixes"] = [store + "/"]
    command = target["command"]
    command[command.index("--root") + 1] = str(root)
    if not writable:
        del command[command.index("--user-uri") :]
    registration = root / "registration.json"
    registration.write_text(json.dumps(target))
    result = subprocess.run(
        [
            str(Path(sys.executable).with_name("csp-conformance")),
            *(["--spec", str(ROOT / "specification")] if case else []),
            "--registration",
            str(registration),
            "--store",
            store,
            "--suite",
            "craft-writes",
            *(["--case", case] if case else []),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if writable:
        assert result.returncode == 0, result.stderr
        expected = (
            {case} if case else {"stale-deprecation", "publish-pinned-asset", "fetch-unpinned-asset", "retry-update"}
        )
        passed = [line.split()[1] for line in result.stdout.splitlines() if line.startswith("PASS ")]
        assert sorted(passed) == sorted(expected)
        indexes = [json.loads(path.read_text()) for path in (control / "crafts").glob("*/craft_index.json")]
        assert len(indexes) == len(expected)
        if case is None:
            assert sorted(len(index["revisions"]) for index in indexes) == [1, 1, 1, 2]
            assert [i["deprecated"]["reason"] for i in indexes if i.get("deprecated")] == ["Conformance test"]
    else:
        assert result.returncode == 1
        assert "required methods missing" in result.stderr
        if case:
            assert "crafts/deprecate" not in result.stderr and "crafts/update" not in result.stderr
        assert "PASS" not in result.stdout
        assert not (control / "crafts").exists()
