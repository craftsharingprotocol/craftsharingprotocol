"""Workspace-internal providers — filesystem adapters and local-source readers.

These persist and read the user's local workspace (``~/.csp`` and repo working
trees) and Claude Code's settings/session files. They are implementation details
of ``Workspace``/``Vault``, not a shared backend.
"""
