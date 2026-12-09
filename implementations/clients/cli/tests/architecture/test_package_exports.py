"""Shared package imports preserve public exports without loading sibling modules."""

from __future__ import annotations

import subprocess
import sys

import pytest


def _fresh_process(code: str) -> None:
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("package", ["csp.formats", "csp.workspace", "csp.workflow"])
def test_package_import_does_not_load_children(package: str) -> None:
    _fresh_process(f"""
import importlib
import sys
package = importlib.import_module({package!r})
assert not [name for name in sys.modules if name.startswith(package.__name__ + '.')]
assert set(package.__all__) <= set(dir(package))
assert not [name for name in sys.modules if name.startswith(package.__name__ + '.')]
""")


@pytest.mark.parametrize(
    ("module", "blocked"),
    [
        ("csp.formats.versioned", ["csp.formats.craft", "csp.formats.catalog"]),
        ("csp.workspace.config", ["csp.workspace.store_registry"]),
    ],
)
def test_submodule_import_does_not_load_unrelated_siblings(module: str, blocked: list[str]) -> None:
    _fresh_process(f"""
import importlib
import importlib.abc
import sys
class BlockSiblings(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname in {blocked!r}:
            raise ImportError('Unrelated import: ' + fullname)
sys.meta_path.insert(0, BlockSiblings())
importlib.import_module({module!r})
""")


@pytest.mark.parametrize("package", ["csp.formats", "csp.workspace", "csp.workflow"])
def test_public_exports_support_star_import_and_cache_identity(package: str) -> None:
    _fresh_process(f"""
import importlib
package = importlib.import_module({package!r})
namespace = {{}}
exec('from ' + package.__name__ + ' import *', namespace)
assert set(namespace) - {{'__builtins__'}} == set(package.__all__)
for name in package.__all__:
    value = getattr(package, name)
    assert value is namespace[name]
    assert value is package.__dict__[name]
try:
    package.does_not_exist
except AttributeError as error:
    assert 'does_not_exist' in str(error)
else:
    raise AssertionError('Unknown export did not raise AttributeError')
""")


def test_export_dependency_failure_is_not_hidden() -> None:
    _fresh_process("""
from unittest.mock import patch
import csp.workspace as package
with patch.object(package, 'import_module', side_effect=ImportError('missing dependency')):
    try:
        package.Workspace
    except ImportError as error:
        assert str(error) == 'missing dependency'
    else:
        raise AssertionError('Dependency failure did not propagate')
assert 'Workspace' not in package.__dict__
""")
