"""CSP CLI: Craft Sharing Protocol command-line interface."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("csp")
except PackageNotFoundError:
    __version__ = "unknown"

__all__ = ["__version__"]
