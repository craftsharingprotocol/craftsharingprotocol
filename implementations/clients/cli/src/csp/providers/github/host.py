"""GitHub host operations for identity."""

from csp.providers.protocols import HostProvider


class GitHubHostProvider(HostProvider):
    def current_user(self, *, host: str | None = None) -> str | None:
        from csp.providers.github import gh as gh_svc

        return gh_svc.get_username(host)

    def configured_hosts(self) -> list[str]:
        from csp.providers.github import gh as gh_svc

        return gh_svc.configured_hosts()
