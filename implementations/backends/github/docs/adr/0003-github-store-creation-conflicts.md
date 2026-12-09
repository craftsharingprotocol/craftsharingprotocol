# 0003. GitHub store creation conflicts

* **Status:** Proposed
* **Date:** 2026-11-28
* **Confidence:** High. Revisit if CSP adds explicit initialization of existing repositories.

## Decision

Reserve `stores/create` for new store locations and successful retries. When a
GitHub repository occupies the location, keep `AlreadyExists` and identify the
verified conflict in the error details. Creation never adopts the repository.

## Context & Forces

GitHub reserves the repository name independently of CSP. A repository can
exist without any commits or without the canonical CSP metadata file on its
default branch. An existing valid CSP store can also conflict with the submitted
metadata, requested audience, or required repository settings. [Store creation
contract](../../../../../specification/spec/protocol.md#stores-create)

## Alternatives Considered

* **Initialize a repository in place.** A caller could reuse an existing name.
  This would modify a pre-existing repository and could change its settings on
  a request that asked to create a new store.
* **Use separate protocol error codes.** Portable clients could branch on
  GitHub's repository distinction. Both conflicts already have the same portable
  action, `fix_request`. [CSP error reference](../../../../../specification/spec/protocol-errors.md)

## Consequences

| Observed state | Result |
| --- | --- |
| GitHub repository has no CSP metadata | `AlreadyExists` with `error.data.backend.reason` set to `repository_without_store` in the `github` namespace |
| Valid CSP store conflicts | `AlreadyExists` with `error.data.resource.kind` set to `store` |
| Repository is occupied and metadata is invalid or a non-retryable read leaves the state uncertain | Generic `AlreadyExists` |
| Existing store satisfies the creation request for the acting administrator | Return the existing store's creation acknowledgement |

The GitHub reason can explain the conflict to the user. Portable client control
flow continues to use `AlreadyExists`.
