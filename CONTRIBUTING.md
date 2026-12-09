# Contributing to CSP

You can help CSP by reporting bugs, improving documentation, or proposing changes
to the specification and implementations. Follow the [Code of Conduct](CODE_OF_CONDUCT.md)
when participating in the project.

## Report a bug or propose a change

Search the repository's existing issues before opening one. For a bug, include
the affected component and version, what you expected, what happened, and the
smallest example that reproduces it. For a proposal, describe the problem and
who it affects. Send suspected vulnerabilities through the private reporting
route in the [security policy](SECURITY.md).

## Submit a pull request

1. Run `make bootstrap` to set up the checkout.
2. Keep the change focused on one outcome. For specification changes, see the specification contribution guide linked from the [README](README.md#contributing).
3. Run `make check`. For website changes, also run `make docs-build`.
4. Open a pull request using the [PR template](.github/pull_request_template.md). Link the related issue when there is one, show the before and after, and record the checks you ran.
