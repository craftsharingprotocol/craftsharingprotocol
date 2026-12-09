"""Executable startup and the shared client against GitHub operations over a real pipe."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_sdk.backend import Backend, LifecycleChange, LifecycleClear, SearchRequest, StoreAudience
from csp_sdk.backend.search import ContentMatch, ResultLimit, SearchQuery, SkippedContent
from csp_sdk.backend.store import store_submission
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File, verify_revision
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import decode_asset, decode_fetch, decode_resolve
from helpers import ACTOR, OTHER_ID, STORE, URI, make_backend, revision_files

from csp_backend_github import cli
from csp_backend_github.cache import MAX_CACHE_BYTES, MAX_CACHE_ENTRIES, MAX_CACHE_ENTRY_BYTES
from csp_backend_github.factory import BackendFactory


class TestStartup:
    """Explicit trusted registration reaches the reusable server."""

    def test_removed_scheme_flag_is_rejected(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Startup rejects options outside the supported backend configuration."""
        with pytest.raises(SystemExit, match=r"^2$"):
            cli.main(["serve", "--stdio", "--scheme", "gh"])
        assert "unrecognized arguments: --scheme gh" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("threshold", "expected_mib"),
        [(None, 1), ("1", 1), ("5", 5), ("16", 16)],
    )
    def test_cli_composes_registered_backend(
        self, monkeypatch: pytest.MonkeyPatch, threshold: str | None, expected_mib: int
    ) -> None:
        """Keep GitHub composition at the executable boundary."""
        backend = make_backend()[1]
        calls = []
        factory = Mock()
        factory.github.return_value = backend
        constructor = Mock(return_value=factory)
        monkeypatch.setattr(cli, "BackendFactory", constructor)
        monkeypatch.setattr(cli, "serve_stdio", calls.append)

        args = ["serve", "--stdio", "--host", "github.com", "--host", "code.example", "--user-uri", "github.com/alice"]
        if threshold is not None:
            args += ["--file-link-min-size", str(threshold)]
        status = cli.main(args)

        assert status == 0
        constructor.assert_called_once_with(
            file_link_min_size=expected_mib,
            cache_max_bytes=MAX_CACHE_BYTES,
            cache_max_entries=MAX_CACHE_ENTRIES,
            cache_max_entry_bytes=MAX_CACHE_ENTRY_BYTES,
        )
        factory.github.assert_called_once_with(
            bind_account=True,
            hosts=("github.com", "code.example"),
            cache_dir=None,
            cache_enabled=True,
            user_uri="github.com/alice",
        )
        assert calls == [backend]

    def test_cache_limit_flags_override_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Resolve retention configuration at the executable composition boundary."""
        factory = Mock()
        constructor = Mock(return_value=factory)
        monkeypatch.setattr(cli, "BackendFactory", constructor)
        monkeypatch.setattr(cli, "serve_stdio", lambda _backend: None)
        monkeypatch.setenv("CSP_GITHUB_CACHE_MAX_BYTES", "64")
        monkeypatch.setenv("CSP_GITHUB_CACHE_MAX_ENTRIES", "8")
        monkeypatch.setenv("CSP_GITHUB_CACHE_MAX_ENTRY_BYTES", "32")
        assert cli.main(["serve", "--stdio", "--cache-max-bytes", "128"]) == 0
        constructor.assert_called_once_with(
            file_link_min_size=1,
            cache_max_bytes=128,
            cache_max_entries=8,
            cache_max_entry_bytes=32,
        )

    @pytest.mark.parametrize("name", ["CACHE_MAX_BYTES", "CACHE_MAX_ENTRIES", "CACHE_MAX_ENTRY_BYTES"])
    @pytest.mark.parametrize("value", ["0", "-1", "invalid"])
    def test_invalid_cache_limits_fail_before_serving(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str, value: str
    ) -> None:
        """Reject invalid retention policy before opening transports or serving RPC."""
        monkeypatch.setenv("CSP_GITHUB_" + name, value)
        monkeypatch.setattr(cli.BackendFactory, "github", Mock(side_effect=AssertionError("opened backend")))
        monkeypatch.setattr(cli, "serve_stdio", Mock(side_effect=AssertionError("served RPC")))
        assert cli.main(["serve", "--stdio"]) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert "Backend startup failed:" in output.err

    @pytest.mark.parametrize(
        ("options", "environment", "expected_dir", "expected_enabled"),
        [
            pytest.param(
                [],
                {"CSP_GITHUB_CACHE_DIR": "/private/backend-cache", "CSP_GITHUB_CACHE": "0"},
                "/private/backend-cache",
                False,
                id="env",
            ),
            pytest.param(
                ["--cache-dir", "/private/selected", "--cache-enabled"],
                {"CSP_GITHUB_CACHE_DIR": "/private/ignored", "CSP_GITHUB_CACHE": "0"},
                "/private/selected",
                True,
                id="flags",
            ),
            pytest.param(["--no-cache-enabled"], {"CSP_GITHUB_CACHE": "1"}, None, False, id="disable"),
        ],
    )
    def test_cache_options(
        self,
        monkeypatch: pytest.MonkeyPatch,
        options: list[str],
        environment: dict[str, str],
        expected_dir: str | None,
        *,
        expected_enabled: bool,
    ) -> None:
        """Let flags override environment settings at the composition root."""
        calls = []
        backend = make_backend()[1]
        for key, value in environment.items():
            monkeypatch.setenv(key, value)

        def github(
            _factory: object,
            *,
            hosts: tuple[str, ...],
            cache_dir: Path | None,
            cache_enabled: bool,
            user_uri: str | None,
            bind_account: bool,
        ) -> Backend:
            assert user_uri is None
            assert bind_account
            calls.append((hosts, cache_dir, cache_enabled))
            return backend

        monkeypatch.setattr(cli.BackendFactory, "github", github)
        monkeypatch.setattr(cli, "serve_stdio", lambda *_args: None)

        status = cli.main(["serve", "--stdio", "--host", "github.com", *options])

        assert status == 0
        assert calls == [(("github.com",), Path(expected_dir) if expected_dir else None, expected_enabled)]

    @pytest.mark.parametrize("threshold", ["0", "-1", "1.5", "5MiB", "invalid"])
    def test_invalid_cli_threshold_never_serves(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], threshold: str
    ) -> None:
        """Invalid local policy fails startup without writing protocol output."""
        monkeypatch.setattr(cli, "serve_stdio", lambda *_args: pytest.fail("invalid threshold started the server"))
        args = ["serve", "--stdio", "--host", "github.com", "--file-link-min-size", threshold]
        if threshold in {"0", "-1"}:
            assert cli.main(args) == 1
        else:
            with pytest.raises(SystemExit) as error:
                cli.main(args)
            assert error.value.code != 0
        assert capsys.readouterr().out == ""

    def test_startup_failure_uses_stderr(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Do not contaminate the protocol stream when gh is missing."""
        monkeypatch.setattr("csp_backend_github.factory.shutil.which", lambda _: None)

        status = cli.main(["serve", "--stdio"])

        output = capsys.readouterr()
        assert status == 1
        assert output.out == ""
        assert "GitHub CLI is required" in output.err


def registration(
    monkeypatch: pytest.MonkeyPatch, *, uncertain: bool = False, populated: bool = False
) -> StdioRegistration:
    """Start isolated GitHub operations without credentials or hosted writes."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent), prepend=os.pathsep)
    setup = (
        "seed(api, 'alice/other'); "
        "operations.publish(URI, revision_files()); "
        "operations.publish(CraftUri(StoreUri('csp+https://github.com/alice/other'), URI.id), "
        "revision_files('other-helper')); "
        if populated
        else ""
    )
    source = (
        "from csp_backend_github.testing.fake_github import FakeGitHub; from helpers import seed, URI, revision_files; "
        "from csp_sdk.model import CraftUri, StoreUri; "
        "from csp_backend_github.factory import BackendFactory; from csp_sdk.server import serve_stdio; "
        f"api = FakeGitHub(); seed(api); api.search_stores = ['alice/store']; api.uncertain = {uncertain!r}; "
        "backend = BackendFactory().github(apis={'github.com': api}, cache_enabled=False); "
        "operations = backend.operations; " + setup + "serve_stdio(backend)"
    )
    return BackendFactory.github_stdio(command=(sys.executable, "-c", source))


class TestStdioContracts:
    """One verified SDK client works with subprocess-backed GitHub storage."""

    def test_store_search_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Advertise and list candidates through the same optional client concern."""
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            assert tuple(
                hit.store_uri
                for hit in client.store_search.search(limit=1, store_uri_prefix="csp+https://github.com/alice/st")
            ) == (STORE,)
            assert (
                tuple(
                    hit.store_uri
                    for hit in client.store_search.search(store_uri_prefix="csp+https://github.com/alice/missing")
                )
                == ()
            )

    @pytest.mark.parametrize(("owner", "visibility"), [("alice", "private"), ("alice", "public"), ("acme", "internal")])
    def test_store_creation_round_trip(self, monkeypatch: pytest.MonkeyPatch, owner: str, visibility: str) -> None:
        """Create, immediately resolve and search a new store through the verified SDK pipe."""
        store = StoreUri(f"csp+https://github.com/{owner}/new-store")
        raw = json.dumps(
            {
                "csp_spec": "0.19.0",
                "uri": str(store),
                "name": "new-store",
                "description": "Reviewed shared crafts",
                "guidelines": "Reviewed content only",
                "tags": [],
                "curator": {"uri": ACTOR},
            }
        ).encode()
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            created = client.store_creator.create(
                store,
                raw,
                store_audience=StoreAudience(
                    scope="shared"
                    if owner == "acme" and visibility == "private"
                    else {"private": "personal", "internal": "organization", "public": "public"}[visibility]
                ),
            )
            assert created.store_uri == store
            assert created.store_metadata_digest == store_metadata_digest(raw)
            assert (
                created.store_audience.scope
                == {"private": "personal", "internal": "organization", "public": "public"}[visibility]
            )
            replacement = json.dumps({**json.loads(raw), "description": "Updated after creation"}).encode()
            committed = client.store_updater.update(store, replacement, created.store_metadata_digest)
            assert committed == store_metadata_digest(replacement)
            resolved = client.store_resolver.resolve(store)
            assert json.loads(resolved.store_metadata) == json.loads(replacement)
            assert resolved.store_audience.scope == created.store_audience.scope
            assert client.search.search(SearchRequest(stores=(store,))).hits == ()
            with pytest.raises(OperationError) as duplicate:
                client.store_creator.create(
                    store,
                    raw,
                    store_audience=StoreAudience(
                        scope="shared"
                        if owner == "acme" and visibility == "private"
                        else {"private": "personal", "internal": "organization", "public": "public"}[visibility]
                    ),
                )
            assert duplicate.value.code == "AlreadyExists"
            assert not duplicate.value.retryable

    def test_store_metadata_update_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Publish reviewed metadata through the SDK pipe, accept a resend, and reject a stale precondition."""
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            resolved = client.store_resolver.resolve(STORE)
            expected = store_submission(STORE, resolved.store_metadata)
            replacement = (
                json.dumps({"csp_spec": "0.19.0", **expected, "description": "Reviewed update"}, indent=4).encode()
                + b"\n"
            )
            assert client.store_updater.update(
                STORE, replacement, resolved.store_metadata_digest
            ) == store_metadata_digest(replacement)
            assert json.loads(client.store_resolver.resolve(STORE).store_metadata) == json.loads(replacement)
            assert client.store_updater.update(
                STORE, replacement, resolved.store_metadata_digest
            ) == store_metadata_digest(replacement)
            other = json.dumps({"csp_spec": "0.19.0", **expected, "description": "Other update"}).encode()
            with pytest.raises(OperationError) as stale:
                client.store_updater.update(STORE, other, resolved.store_metadata_digest)
            assert stale.value.code == "PreconditionFailed"
            assert stale.value.details.parameter == "/expected_metadata_digest"
            assert not stale.value.retryable

    def test_multi_store_read_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Preserve scope, result order, and complete store summaries across the pipe."""
        other = StoreUri("csp+https://github.com/alice/other")
        addresses = (CraftUri(other, URI.id), URI)
        stores = [str(address.store) for address in addresses]
        session = StdioSession(registration(monkeypatch, populated=True))
        try:
            discovery = session.request(Method.DISCOVER, {})
            assert Method.CRAFT_FETCH in {method["name"] for method in discovery["methods"]}
            replies = json.loads(
                session.request_batch_raw(Method.STORE_RESOLVE, [{"store_uri": store} for store in stores])
            )
            resolved = [reply["result"] for reply in sorted(replies, key=lambda reply: reply["id"])]
            assert len(resolved) == len(stores)
            metadata = [decode_resolve(item) for item in resolved]
            replies = json.loads(
                session.request_batch_raw(Method.STORE_RESOLVE, [{"store_uri": store} for store in stores])
            )
            repeated = [reply["result"] for reply in sorted(replies, key=lambda reply: reply["id"])]
            assert repeated == resolved
            replies = json.loads(
                session.request_batch_raw(Method.CRAFT_FETCH, [{"craft_uri": str(uri)} for uri in addresses])
            )
            fetched = [reply["result"] for reply in sorted(replies, key=lambda reply: reply["id"])]
            assert len(fetched) == len(addresses)
            names = []

            def read_file(uri: CraftUri, path: str) -> File:
                value = session.request(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": path})
                return decode_asset(value, path)

            for raw, address, _store_metadata in zip(fetched, addresses, metadata, strict=True):
                assert set(raw) == {"craft"}
                assert set(raw["craft"]) == {"revision", "index", "index_digest", "browser_url"}
                assert raw["craft"]["index"]["id"] == address.id
                assert raw["craft"]["index"]["csp_spec"] == "0.19.0"
                assert "text" in raw["craft"]["revision"]["content"]
                result = decode_fetch(raw, address, read_file)
                assert result.browser_url == raw["craft"]["browser_url"]
                assert result.browser_url.startswith(str(address.store).removeprefix("csp+") + "/blob/")
                names.append(verify_revision(result.files, result.index.default_revision_digest).metadata.name)
            assert names == ["other-helper", "retry-helper"]
            mixed = json.loads(
                session.request_batch_raw(
                    Method.CRAFT_FETCH,
                    [
                        {"craft_uri": str(URI)},
                        {"craft_uri": str(CraftUri(other, OTHER_ID))},
                    ],
                )
            )
            outcomes = {reply["id"]: reply for reply in mixed}
            assert "result" in outcomes[0]
            assert outcomes[1]["error"]["message"] == "not-found"
            page = session.request(Method.CRAFT_SEARCH, {"store_uris": stores})
            assert {hit["craft"]["uri"] for hit in page["hits"]} == {str(uri) for uri in addresses}
            assert set(page) == {"hits", "skipped", "errors"}
            with pytest.raises(OperationError) as error:
                session.request(Method.CRAFT_FETCH, {"craft_uri": str(CraftUri(other, OTHER_ID))})
            assert error.value.code == "NotFound"
        finally:
            session.close()

    def test_search_result_limit_detail_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Return a global limit detail through the typed stdio search client."""
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            client.publisher.publish(URI, revision_files())
            other = CraftUri(STORE, OTHER_ID)
            published = client.publisher.publish(
                other, revision_files("other", OTHER_ID, extra=File("references/invalid.txt", b"\xff"))
            )
            page = client.search.search(SearchRequest(stores=(STORE,), limit=1))
            assert len(page.hits) == 1
            assert page.skipped == (ResultLimit(),)
            assert page.errors == ()
            page = client.search.search(
                SearchRequest(stores=(STORE,), query=SearchQuery("Bound"), limit=1, target="all")
            )
            assert len(page.hits) == 1
            assert page.skipped == (
                ResultLimit(),
                SkippedContent(CraftUri(STORE, OTHER_ID, published.revision), "references/invalid.txt", "invalid_utf8"),
            )
            assert page.errors == ()

    def test_keyword_and_phrase_search_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Typed RPC preserves keyword defaults, phrase mode and content opt-in."""
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            client.publisher.publish(URI, revision_files())
            request = SearchRequest(stores=(STORE,), query=SearchQuery("missing BOUND"))
            assert [hit.craft.uri for hit in client.search.search(request).hits] == [URI]
            phrase = SearchRequest(stores=(STORE,), query=SearchQuery("missing BOUND", match="phrase"))
            assert not client.search.search(phrase).hits
            content = SearchRequest(stores=(STORE,), query=SearchQuery("missing Use"))
            assert not client.search.search(content).hits
            assert client.search.search(
                SearchRequest(stores=(STORE,), query=SearchQuery("missing Use"), target="content")
            ).hits

    def test_publication_and_lifecycle_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Preserve complete bytes, index history, search results, and revocation over RPC."""
        script = File("references/run.sh", b"#!/bin/sh\necho ok\n", executable=True)
        files = revision_files(extra=script)
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            published = client.publisher.publish(URI, files)
            fetched = client.fetch(URI)
            assert {file.path: file for file in fetched.for_use().files.files} == {
                file.path: file for file in files.files
            }
            replacement = revision_files("retry-helper-v2", prior=files, extra=script)
            updated = client.updater.update(URI, replacement, published.index.digest)
            assert client.fetch(URI).for_use().files.get(script.path) == script
            page = client.search.search(SearchRequest(stores=(STORE,)))
            assert tuple(hit.craft.uri for hit in page.hits) == (URI,)
            assert page.hits[0].craft.name == "retry-helper-v2"
            matches = client.search.search(
                SearchRequest(stores=(STORE,), query=SearchQuery("Use a bound.", match="phrase"), target="content")
            )
            evidence = matches.hits[0].matches[0]
            assert isinstance(evidence, ContentMatch)
            assert evidence.path == "CRAFT.md"
            expected_line = replacement.get("CRAFT.md").content.splitlines().index(b"Use a bound.") + 1
            assert evidence.start_line == evidence.end_line == expected_line
            assert matches.hits[0].craft.default_revision_digest == updated.revision
            deprecated = client.deprecator.deprecate(URI, LifecycleChange("Retired"), updated.index.digest)
            assert deprecated.index.deprecated.by == ACTOR
            assert deprecated.index.deprecated.at == deprecated.index.updated_at
            assert deprecated.index.updated_at > updated.index.updated_at
            cleared = client.deprecator.deprecate(URI, LifecycleClear("Review complete"), deprecated.index.digest)
            assert cleared.index.deprecated is None
            pinned = CraftUri(STORE, URI.id, updated.revision)
            revoked_state = client.revoker.revoke(pinned, LifecycleChange("Unsafe"), cleared.index.digest)
            assert revoked_state.index.revisions[pinned.digest].revoked.at == revoked_state.index.updated_at
            revoked = client.fetch(pinned)
            with pytest.raises(OperationError, match="revok"):
                revoked.for_use()
            client.revoker.revoke(pinned, LifecycleClear("Review complete"), revoked_state.index.digest)
            assert revoked.for_use().digest == updated.revision

    def test_uncertain_publication_is_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An unconfirmed commit is retryable, and the identical resend succeeds with the committed state."""
        with connect_stdio({"github": registration(monkeypatch, uncertain=True)}, MemoryIndexState()) as client:
            with pytest.raises(OperationError) as error:
                client.publisher.publish(URI, revision_files())

            assert error.value.code == "Unavailable"
            assert error.value.retryable
            published = client.publisher.publish(URI, revision_files())
            assert published.index.id == URI.id
            assert client.fetch(URI).index == published.index

    def test_search_preserves_results_for_partial_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Report a failed requested store alongside accessible matches."""
        missing = StoreUri("csp+https://github.com/alice/missing")
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            client.publisher.publish(URI, revision_files())
            result = client.search.search(SearchRequest(stores=(STORE, missing)))
            assert result.hits[0].craft.uri == URI
            assert result.skipped or result.errors
            assert result.errors[0].store == missing
            assert result.errors[0].code == "NotFound"

    @pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
    def test_stale_mutation_preserves_index_conflict(self, monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
        """A stale reviewed index has the same meaning over a real RPC connection."""
        files = revision_files()
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            published = client.publisher.publish(URI, files)
            client.deprecator.deprecate(URI, LifecycleChange("Retired"), published.index.digest)
            if operation == "update":
                replacement = revision_files("replacement", prior=files)
                method, args = client.updater.update, (URI, replacement, published.index.digest)
            elif operation == "deprecate":
                method, args = (
                    client.deprecator.deprecate,
                    (URI, LifecycleClear("Review complete"), published.index.digest),
                )
            else:
                method = client.revoker.revoke
                pinned = CraftUri(STORE, URI.id, published.revision)
                args = (pinned, LifecycleChange("Unsafe"), published.index.digest)
            with pytest.raises(OperationError) as error:
                method(*args)
            assert error.value.code == "PreconditionFailed"

    def test_existing_identity_rejects_a_different_revision(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A different revision for an existing ID must use Update."""
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            client.publisher.publish(URI, revision_files())
            with pytest.raises(OperationError) as error:
                client.publisher.publish(URI, revision_files("other-name"))
            assert error.value.code == "AlreadyExists"
            assert error.value.reason is None

    @pytest.mark.parametrize("target", [None, "metadata", "content", "all"])
    def test_content_search_requires_explicit_target(self, monkeypatch: pytest.MonkeyPatch, target: str | None) -> None:
        """Omitted targets search summaries while explicit targets can read supporting files."""
        with connect_stdio({"github": registration(monkeypatch)}, MemoryIndexState()) as client:
            client.publisher.publish(URI, revision_files(extra=File("references/details.txt", b"only-in-support")))
            request = SearchRequest(
                stores=(STORE,), query=SearchQuery("only-in-support"), **({} if target is None else {"target": target})
            )

            page = client.search.search(request)

            assert bool(page.hits) == (target in {"content", "all"})
            assert not page.errors
