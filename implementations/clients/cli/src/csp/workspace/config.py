"""Workspace configuration model."""

from csp_sdk.model import UserUri
from pydantic import BaseModel, Field, field_validator


class FeatureToggle(BaseModel):
    """A default-on CSP feature switch."""

    model_config = {"extra": "allow"}

    enabled: bool = Field(True, description="Whether the feature is active, defaulting to on")


class DefaultOffFeatureToggle(FeatureToggle):
    """A default-off CSP feature switch."""

    enabled: bool = Field(False, description="Whether the feature is active, defaulting to off")


class TelemetryConfig(FeatureToggle):
    """Product telemetry consent."""

    notice: int | None = Field(
        None,
        ge=1,
        description="Version of the telemetry notice the user last saw when choosing. Absent means none.",
    )


class PluginConfig(BaseModel):
    """Preferences for the installed CSP plugin."""

    model_config = {"populate_by_name": True, "extra": "allow"}

    craft_hint: FeatureToggle = Field(
        default_factory=FeatureToggle,
        alias="craft_hint",
        description="The craft_hint prompt injected at SessionStart",
    )
    craft_hint_reminder: DefaultOffFeatureToggle = Field(
        default_factory=DefaultOffFeatureToggle,
        alias="craft_hint_reminder",
        description="The craft hint reminder the Stop hook sends after each response. Off by default because "
        "it costs an extra model call per turn",
    )
    craft_used_notice: FeatureToggle = Field(
        default_factory=FeatureToggle,
        alias="craft_used_notice",
        description="The line crediting the crafts used in a turn, appended to the response by the Stop hook",
    )
    workspace_permissions: FeatureToggle = Field(
        default_factory=FeatureToggle,
        alias="workspace_permissions",
        description="The check for CSP's workspace permissions in Claude Code. Set to false when the user declines "
        "them, so setup is not reported as incomplete. csp init plugin turns it back on",
    )


class DraftStoreConfig(BaseModel):
    """The local draft store's location and writing identity."""

    model_config = {"populate_by_name": True}

    store_uri: str | None = Field(
        None,
        description="Canonical csp+file:// StoreUri of the draft store. The CLI creates the store's parent "
        "directory when it is missing. Absent means <workspace>/vault/data/drafts/store.",
    )
    user_uri: UserUri | None = Field(
        None,
        description="Identity the CLI writes drafts as, a canonical host/username string such as local/0123456789ab "
        "or github.com/alice. csp init workspace saves the identity the user chose, or generates a local one, and "
        "drafts cannot be written until it is set. It applies only to the draft store.",
    )


class CspConfig(BaseModel):
    """Optional CSP configuration stored at ~/.csp/vault/config/config.yml.

    Holds only behavior/preference settings. Store registry lives in
    ``~/.csp/vault/config/stores.yml``. All fields are optional; absent fields fall back to
    implementation defaults.
    """

    model_config = {"populate_by_name": True}

    plugin: PluginConfig = Field(default_factory=PluginConfig, description="Settings for the CSP plugin.")
    telemetry: TelemetryConfig = Field(
        default_factory=TelemetryConfig,
        description="Daily-batched usage statistics and sanitized CLI error reports",
    )
    user_ids: dict[str, UserUri] = Field(
        default_factory=dict,
        alias="user_ids",
        description="Identities as host/username. Host keys configure network discovery. Absolute directory "
        "keys set an identity for csp+file stores at or beneath that directory, with the longest match winning.",
    )

    @field_validator("user_ids")
    @classmethod
    def _canonical_directory_keys(cls, value: dict[str, UserUri]) -> dict[str, UserUri]:
        from csp.store_uri import normalize_store_path

        canonical: dict[str, UserUri] = {}
        for key, identity in value.items():
            name = normalize_store_path(key) if key.startswith("/") else key
            if name in canonical:
                raise ValueError(f"user_ids names {name!r} twice")
            canonical[name] = identity
        return canonical

    draft_store: DraftStoreConfig = Field(
        default_factory=DraftStoreConfig,
        description="The local draft store, which holds crafts created on this machine before they are published.",
    )
