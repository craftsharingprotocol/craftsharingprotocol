"""Concurrent-writer contracts for caller-provided disposable stores."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from csp_sdk.backend import Backend, MutationResult
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftUri, RevisionFiles, StoreUri
from csp_sdk.model.identity import new_craft_id
from csp_sdk.model.publication import prepare_revision
from csp_sdk.testing.checks import check_retrieval
from csp_sdk.testing.reads import require

FilesFactory = Callable[[str, str, RevisionFiles | None], RevisionFiles]
_START_TIMEOUT_SECONDS = 30
_WRITERS = 4


def _race(calls: list[Callable[[], MutationResult]]) -> list[MutationResult | OperationError]:
    """Release every call together and return each result or business rejection."""
    barrier = Barrier(len(calls))

    def run(call: Callable[[], MutationResult]) -> MutationResult | OperationError:
        barrier.wait(_START_TIMEOUT_SECONDS)
        try:
            return call()
        except OperationError as error:
            return error

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


def _rejections(results: list[MutationResult | OperationError]) -> list[OperationError]:
    return [result for result in results if isinstance(result, OperationError)]


def check_concurrent_writers(
    writer: Backend,
    retrieval: Backend,
    store: StoreUri,
    make: FilesFactory,
) -> None:
    """Commit unrelated writes together and let exactly one conflicting write win.

    `make(name, id, prior)` builds a valid revision, extending `prior` when supplied.
    """
    publish = writer.operations.publish
    if publish is None:
        raise ValueError("check_concurrent_writers requires publish")
    unrelated = [(CraftUri(store, new_craft_id()), f"parallel-{index}") for index in range(_WRITERS)]
    submitted = {uri.id: make(name, uri.id, None) for uri, name in unrelated}
    results = _race([lambda uri=uri: publish(uri, submitted[uri.id]) for uri, _ in unrelated])
    require(not _rejections(results), "unrelated concurrent publications must all commit")
    for uri, _ in unrelated:
        expected = prepare_revision(submitted[uri.id], uri.id).digest
        require(check_retrieval(retrieval, uri).digest == expected, "a concurrent publication was lost or replaced")

    same_name = [CraftUri(store, new_craft_id()), CraftUri(store, new_craft_id())]
    files = {uri.id: make("shared-name", uri.id, None) for uri in same_name}
    results = _race([lambda uri=uri: publish(uri, files[uri.id]) for uri in same_name])
    require(not _rejections(results), "same-name Crafts with distinct IDs must both publish")
    for uri in same_name:
        expected = prepare_revision(files[uri.id], uri.id).digest
        require(check_retrieval(retrieval, uri).digest == expected, "same-name publication selected wrong ID")

    update = writer.operations.update
    if update is None:
        return
    uri = unrelated[0][0]
    before = retrieval.operations.fetch(uri)
    base = check_retrieval(retrieval, uri).files
    contenders = [make(f"contender-{index}", uri.id, base) for index in range(2)]
    results = _race([lambda files=files: update(uri, files, before.index.digest) for files in contenders])
    losers = _rejections(results)
    require(len(losers) == 1 and losers[0].code == "PreconditionFailed", "exactly one stale concurrent update must win")
    index = retrieval.operations.fetch(uri).index
    digests = [prepare_revision(files, uri.id).digest for files in contenders]
    won = [digest for digest, result in zip(digests, results, strict=True) if isinstance(result, MutationResult)]
    require(index.default_revision_digest == won[0], "the committed default revision differs from the winning update")
    lost = next(digest for digest in digests if digest != won[0])
    require(lost not in index.revisions, "a rejected concurrent update was merged into the index")
