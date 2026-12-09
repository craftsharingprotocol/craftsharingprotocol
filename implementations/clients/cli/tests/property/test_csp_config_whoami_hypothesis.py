"""Canonical SDK user strings round-trip through local identity rendering."""

import json
from unittest.mock import patch

from csp_sdk.model import CspError, UserUri
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from csp.commands.config_cmd import app
from csp.workspace.identity import Identity

runner = CliRunner()
identities = st.builds(
    lambda host, login: UserUri(f"{host}/{login}"),
    host=st.sampled_from(["github.com", "code.example.com", "id.example.test"]),
    login=st.from_regex(r"[a-z][a-z0-9]{0,30}", fullmatch=True),
)


@given(identity=identities, output=st.sampled_from(["plain", "json"]))
@settings(max_examples=80, deadline=None)
def test_whoami_renders_canonical_identity(identity: UserUri, output: str) -> None:
    with patch.object(Identity, "resolve", lambda self, **kwargs: identity):
        result = runner.invoke(app, ["--output", output, "whoami", "--host", identity.host])
    assert result.exit_code == 0, (result.output, result.exception)
    if output == "json":
        assert json.loads(result.output) == {"user_id": str(identity), "host": identity.host}
    else:
        assert result.output.strip() == str(identity)


@given(text=st.text(max_size=100))
def test_accepted_input_serializes_as_a_valid_identity(text: str) -> None:
    try:
        identity = UserUri(text)
    except CspError:
        return
    assert UserUri(str(identity)) == identity
    assert identity.host + "/" + identity.username == identity
