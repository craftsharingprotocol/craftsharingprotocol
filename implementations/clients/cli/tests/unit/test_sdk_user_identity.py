"""CLI configuration stores canonical SDK identities without interpreting account spelling."""

import pytest
from csp_sdk.model import UserUri
from pydantic import ValidationError

from csp.workspace.config import CspConfig
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider
from tests.config_helpers import config_file, write_config


def test_config_load_preserves_sdk_identity_and_string_serialization(tmp_path) -> None:
    path = config_file(tmp_path, "config.yml")
    path.write_text("user_ids:\n  github.com: GitHub.COM/Alice\n")
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    config = provider.load()
    actor = config.user_ids["github.com"]
    assert isinstance(actor, UserUri)
    assert (actor.host, actor.username) == ("GitHub.COM", "Alice")
    assert config.model_dump()["user_ids"] == {"github.com": "GitHub.COM/Alice"}
    provider.save(config)
    assert provider.load().user_ids == config.user_ids


@pytest.mark.parametrize(
    "value",
    [
        42,
        None,
        "",
        "alice",
        "gh:alice",
        "github:alice",
        "https://github.com/alice",
        "gh+https://ghe.example.com/alice",
        "github.com/alice\n",
        "github.com/a b",
    ],
)
def test_config_reports_invalid_user_at_its_field(value) -> None:
    with pytest.raises(ValidationError) as raised:
        CspConfig(user_ids={"github.com": value})
    assert raised.value.errors()[0]["loc"] == ("user_ids", "github.com")


def test_invalid_identity_config_has_a_field_specific_diagnostic(tmp_path) -> None:
    write_config(tmp_path, "config.yml", "user_ids:\n  github.com: github.com/alice/extra\n")
    error = CspConfigFileSystemProvider(tmp_path / "vault" / "config").load_error()
    assert error is not None
    assert error.startswith("user_ids.github.com:")
