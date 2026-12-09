"""Content-free diagnostic data retained for daily error reporting."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MODULE_PATTERN = r"^(csp|csp_sdk|csp_backend_github|csp_backend_file)(\.[A-Za-z_][A-Za-z_0-9]*)*$"
MAX_ERROR_EXCEPTIONS = 8
MAX_ERROR_FRAMES = 24


class ErrorFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    module: str = Field(pattern=MODULE_PATTERN, max_length=200)
    filename: str = Field(
        pattern=r"^(csp|csp_sdk|csp_backend_github|csp_backend_file)/([A-Za-z_][A-Za-z_0-9]*/)*[A-Za-z_][A-Za-z_0-9]*\.py$",
        max_length=220,
    )
    function: str = Field(pattern=r"^[A-Za-z_<][A-Za-z_0-9<>]*$", max_length=120)
    lineno: int = Field(ge=1)


class ErrorException(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: str = Field(pattern=r"^[A-Za-z_][A-Za-z_0-9.]*$", max_length=120)
    frames: tuple[ErrorFrame, ...] = Field(max_length=MAX_ERROR_FRAMES)
    exception_id: int = Field(ge=0)
    parent_id: int | None = Field(default=None, ge=0)
    source: Literal["cause", "context", "member"] | None = None
    is_exception_group: bool = False


class ErrorReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    exceptions: tuple[ErrorException, ...] = Field(min_length=1, max_length=MAX_ERROR_EXCEPTIONS)
    truncated: bool = False
    python_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    os: Literal["linux", "darwin", "win32", "other"]
