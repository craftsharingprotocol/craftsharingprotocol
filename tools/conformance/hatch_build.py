"""Bundle the committed test inputs with the runner wheel and source distribution."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

# Hatchling loads this hook inside the isolated build environment.
# pyrefly: ignore [missing-import]
from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CorpusHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root)
        name = "csp_conformance/specification.zip"
        archive = root / "src" / name
        self.temporary = None
        if not archive.exists():
            self.temporary = TemporaryDirectory()
            archive = Path(self.temporary.name) / "specification.zip"
            subprocess.run(  # noqa: S603
                [  # noqa: S607
                    "git",
                    "-C",
                    str(root.parent.parent / "specification"),
                    "archive",
                    "--format=zip",
                    "-o",
                    str(archive),
                    "HEAD",
                    "conformance",
                    "spec/schemas",
                ],
                check=True,
            )
        destination = f"src/{name}" if self.target_name == "sdist" else name
        build_data["force_include"][str(archive)] = destination

    def finalize(self, version, build_data, artifact_path):
        if self.temporary is not None:
            self.temporary.cleanup()
