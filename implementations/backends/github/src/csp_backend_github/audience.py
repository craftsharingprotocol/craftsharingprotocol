"""Summarize current GitHub access without returning recipient identities."""

from csp_sdk.backend import StoreAudience
from csp_sdk.errors import PermissionDeniedError, UnavailableError

from csp_backend_github.repository import FileSnapshot, Repository, Snapshot

QUERY = """query CspStoreAudience($owner:String!,$name:String!,$count:Int!) {
  viewer { login }
  repository(owner:$owner,name:$name) {
    nameWithOwner visibility viewerPermission owner { __typename login }
    collaborators(first:$count,affiliation:ALL) {
      pageInfo { hasNextPage }
      edges { permission node { login } }
    }
  }
}"""
ORGANIZATION_QUERY = """query CspStoreAudience($owner:String!,$name:String!,$count:Int!) {
  viewer { login }
  repository(owner:$owner,name:$name) {
    nameWithOwner visibility viewerPermission
    owner { __typename login ... on Organization { viewerCanAdminister } }
    outside: collaborators(first:$count,affiliation:OUTSIDE) { totalCount }
  }
}"""


def observe_audience(repository: Repository, snapshot: FileSnapshot | Snapshot) -> StoreAudience | None:
    """Inspect only the grants needed to establish one portable scope."""
    if snapshot.visibility in {"public", "internal"}:
        scope = "public" if snapshot.visibility == "public" else "organization"
        return StoreAudience(scope=scope) if scope != "public" or repository.host == "github.com" else None
    try:
        if getattr(snapshot, "owner_kind", "") == "Organization":
            return _observe_organization(repository, snapshot)
        info = _inspect(repository, snapshot, QUERY, 2)
        if info["owner"]["__typename"] == "User":
            return _personal(info)
        return _observe_organization(repository, snapshot)
    except PermissionDeniedError:
        return None


def _observe_organization(repository: Repository, snapshot: FileSnapshot | Snapshot) -> StoreAudience | None:
    owner = snapshot.repository.removeprefix("repos/").split("/")[0]
    settings = repository.api.request("orgs/" + owner)
    base = settings.get("default_repository_permission")
    if base not in {"none", "read", "write", "admin"}:
        return None
    info = _inspect(repository, snapshot, ORGANIZATION_QUERY, 1)
    if info["owner"]["__typename"] != "Organization" or info["owner"].get("viewerCanAdminister") is not True:
        return None
    if base == "none":
        return StoreAudience(scope="shared")
    outside = info.get("outside")
    if not isinstance(outside, dict) or type(outside.get("totalCount")) is not int or outside["totalCount"] < 0:
        raise UnavailableError("GitHub returned an invalid outside-collaborator count")
    return StoreAudience(scope="organization") if outside["totalCount"] == 0 else None


def _inspect(repository: Repository, snapshot: FileSnapshot | Snapshot, query: str, count: int) -> dict:
    location = snapshot.repository.removeprefix("repos/")
    owner, name = location.split("/")
    response = repository.api.request(
        "graphql",
        "POST",
        {
            "query": query,
            "variables": {"owner": owner, "name": name, "count": count},
        },
    )
    repository._check_query_errors(response, established=True)  # noqa: SLF001 - Keep the repository's access-error classification.
    data = response.get("data", {})
    if not isinstance(data, dict) or not isinstance(data.get("viewer"), dict):
        raise UnavailableError("GitHub returned invalid audience inspection data")
    info = data.get("repository")
    if (
        not isinstance(info, dict)
        or str(info.get("nameWithOwner", "")).lower() != location.lower()
        or str(info.get("visibility", "")).lower() != snapshot.visibility
        or repository.host + "/" + str(data["viewer"].get("login", "")) != snapshot.actor
    ):
        raise UnavailableError("repository identity, actor or access changed during audience inspection; resolve again")
    observed_owner = info.get("owner")
    if (
        not isinstance(observed_owner, dict)
        or observed_owner.get("__typename") not in {"User", "Organization"}
        or str(observed_owner.get("login", "")).lower() != owner.lower()
    ):
        raise UnavailableError("GitHub did not return a verified repository owner")
    return info


def _personal(info: dict) -> StoreAudience | None:
    connection = _collaborators(info)
    if connection is None:
        return None
    if any(
        not isinstance(edge, dict)
        or not isinstance(edge.get("node"), dict)
        or not isinstance(edge["node"].get("login"), str)
        or not edge["node"]["login"].strip()
        for edge in connection["edges"]
    ):
        raise UnavailableError("GitHub returned invalid collaborator observations")
    owner = info["owner"]["login"].lower()
    if any(edge.get("node", {}).get("login", "").lower() != owner for edge in connection["edges"]):
        return StoreAudience(scope="shared")
    if info.get("viewerPermission") == "ADMIN" and connection.get("pageInfo", {}).get("hasNextPage") is False:
        return StoreAudience(scope="personal")
    return None


def _collaborators(info: dict) -> dict | None:
    connection = info.get("collaborators")
    if "collaborators" in info and connection is None:
        return None
    if (
        not isinstance(connection, dict)
        or not isinstance(connection.get("edges"), list)
        or any(not isinstance(edge, dict) for edge in connection["edges"])
        or not isinstance(connection.get("pageInfo"), dict)
        or type(connection["pageInfo"].get("hasNextPage")) is not bool
    ):
        raise UnavailableError("GitHub returned invalid collaborator observations")
    return connection
