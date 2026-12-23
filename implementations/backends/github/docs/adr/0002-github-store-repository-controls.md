# 0002. GitHub store repository controls

* **Status:** Proposed
* **Date:** 2026-11-28
* **Confidence:** High. Revisit if a supported store workflow needs GitHub collaboration features.

## Decision

Apply and verify dedicated repository settings before initializing a new GitHub
store. Disable pull requests, issues, wikis, projects, and discussions. Disable
forking for organization-owned private and internal stores.

## Context & Forces

CSP publishes store changes through its own commands. GitHub pull request refs
and forks create additional places where published content can survive deletion.
GitHub allows public repositories to be forked. The repository-level fork
setting applies to organization-owned private and internal repositories.
Disabling pull requests does not remove earlier pull request records. [GitHub repository fork
settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/managing-the-forking-policy-for-your-repository) · [GitHub
pull request settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/disabling-pull-requests)

## Alternatives Considered

* **Inherit GitHub defaults.** Creation would require fewer permissions and
  fewer requests. Repository capabilities would vary by owner and host.
* **Require the same fork restriction for public stores.** One policy would
  cover every audience. GitHub's public fork policy would make public creation
  unavailable.

## Consequences

* Creation requires the host to confirm the applicable settings. Rejection or
  an ignored update can leave an uninitialized repository for the operator to
  inspect.
* GitHub Enterprise Server before 3.21 does not expose `has_pull_requests`, so
  on those versions only, identified by the `X-GitHub-Enterprise-Version`
  response header on the repository read-back, an absent field is accepted
  after a successful settings update, and on a creation replay confirmed by
  that read-back alone. GitHub Enterprise Cloud, GHES 3.21 and
  later, and hosts that report no version must confirm the setting is
  disabled; a reported enabled value is never accepted.
* The controls reduce the ways new copies can be created inside GitHub. Anyone
  with read access can still retain a clone, and public stores can have forks.
* Repository settings, audience, and existing refs can change after creation.
  An operator must review current state before a history rewrite. [Deletion and
  history decision](0001-github-deletion-and-history.md)
