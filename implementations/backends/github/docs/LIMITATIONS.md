---
sidebar_label: Limitations
---

# GitHub backend limitations

## Retained history

Deleting a Craft or revision on an eligible GitHub store removes its revision
files from the current tree and reachable history of the default branch. Earlier
index and catalog versions can still contain Craft metadata such as its name
and description. GitHub can retain copies by old commit ID, in host-managed
refs and caches, or in forks. Clones keep their own copies. Changing repository
visibility can expose retained history to a wider audience. Rotate or revoke
an exposed credential first.

Rewritten commits lose their signatures, so they show as unverified on GitHub.
Deletion fails where the repository requires signed commits.

The push lease protects the default branch. A branch or tag created concurrently
can retain the previous history, even if the repository advertised only the
default branch during preflight.
[Git push lease](https://git-scm.com/docs/git-push) ·
[GitHub sensitive data removal](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)

[ADR 0001](adr/0001-github-deletion-and-history.md) records the scope and
trade-offs of the branch rewrite.

## Repository controls and occupied locations

GitHub allows forks of public repositories. Repository, organization, and
enterprise policies govern private and internal forks. Pull request refs can
retain old commits. [GitHub fork rules](https://docs.github.com/en/pull-requests/reference/forks)

GitHub Enterprise Server before 3.21 (identified by the
`X-GitHub-Enterprise-Version` response header) does not expose the
`has_pull_requests` repository setting, so store creation accepts its absence
there after a successful settings update. Enterprise Cloud, GHES 3.21 and
later, and hosts that report no version must report pull requests disabled
before creation is acknowledged.

If GitHub does not confirm the required repository settings, `stores/create`
returns `Unavailable` with the GitHub reason `store_settings_not_confirmed`.
Its backend metadata names each mismatched setting in camel case (for example,
`hasPullRequests`) and reports `missing`, `invalid` (not a boolean), `enabled`,
or `disabled` rather than echoing GitHub's response. The repository may already
exist even if store initialization did not complete.

An existing GitHub repository can occupy a store address before it contains CSP
metadata. CSP creation treats an occupied address as a conflict unless the
existing store already satisfies the request.
[Store creation contract](../../../../specification/spec/protocol.md#stores-create)

[ADR 0002](adr/0002-github-store-repository-controls.md) records the proposed
settings for new stores. [ADR 0003](adr/0003-github-store-creation-conflicts.md)
records the proposed conflict details.

## Store discovery

GitHub store search looks for `.csp_store/csp_store.json` in the code index for
each repository's default branch. It is normal for a newly created store to
take time to appear while GitHub indexes that file. Use `stores/resolve` with
the exact Store URI to open it immediately after successful creation.
[GitHub code search limits](https://docs.github.com/en/search-github/searching-on-github/searching-code#considerations-for-code-search)

GitHub can time out before completing a search. If GitHub reports incomplete
results or the query exceeds the 1,000-result search bound, store search returns
an `Unavailable` RPC error.
[GitHub search timeouts and incomplete results](https://docs.github.com/en/rest/search/search?apiVersion=2026-03-10#timeouts-and-incomplete-results)
