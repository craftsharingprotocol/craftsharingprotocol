"""Validate craft ranking results against their candidates."""

from typing import Any

from csp.formats.ranking import CraftRankingInput, CraftRankingOutput


def validate_craft_ranking(payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    candidates = CraftRankingInput.model_validate(payload).candidates
    output = CraftRankingOutput.model_validate(result)
    allowed = {(candidate.uri, candidate.revision) for candidate in candidates}
    seen: set[tuple[str, str]] = set()
    for entry in output.ranked:
        if not entry.reason.strip():
            raise ValueError("Ranked results require a nonblank reason")
        pair = (entry.uri, entry.revision)
        if pair not in allowed:
            raise ValueError("Ranked URI/revision pair was not in the original candidates")
        if pair in seen:
            raise ValueError("Ranked results contain a duplicate URI/revision pair")
        seen.add(pair)
    scores = [entry.score for entry in output.ranked]
    if scores != sorted(scores, reverse=True):
        raise ValueError("Ranked results must be ordered by descending score")
    return output.model_dump(mode="json")
