"""Mining checkpoint: which content of a host session has been mined."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import AwareDatetime, ConfigDict, StringConstraints

from csp.formats.versioned import VersionedModel

SessionHost = Literal["claude", "devin"]
SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$")]
Revision = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


class MiningCheckpoint(VersionedModel):
    """The content fingerprint of a session that was mined, and when it was last confirmed unchanged.

    It holds identifiers and times only. No path, working directory or conversation content.
    ``mined_at`` is when the content was mined. ``verified_at`` is when the content was last
    read and found to match ``revision``, and is what a file's modification time is compared with.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    _CURRENT_VERSION: ClassVar[int] = 1
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {}

    host: SessionHost
    session_id: SessionId
    revision: Revision
    mined_at: AwareDatetime
    verified_at: AwareDatetime
