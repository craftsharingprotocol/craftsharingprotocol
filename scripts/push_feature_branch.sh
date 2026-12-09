#!/bin/bash
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
if [[ "$(git config --get core.hooksPath)" != .githooks || ! -x .githooks/pre-push ]]; then
    echo "make push: run make install-hooks first." >&2
    exit 1
fi

local_ref=$(git symbolic-ref --quiet HEAD || true)
if [[ -z "$local_ref" || "$local_ref" == refs/heads/main ]]; then
    echo "make push: check out a feature branch first." >&2
    exit 1
fi
branch=${local_ref#refs/heads/}
remote=$(git config --get "branch.$branch.remote" || printf '%s' origin)
remote_ref=$(git config --get "branch.$branch.merge" || printf '%s' "$local_ref")
if [[ "$remote" == . || "$remote_ref" != refs/heads/* || "$remote_ref" == refs/heads/main ]]; then
    echo "make push: the upstream must be a remote feature branch." >&2
    exit 1
fi

push_url=$(git remote get-url --push --all "$remote")
if [[ "$push_url" == *$'\n'* ]]; then
    echo "make push: $remote must have a single push URL." >&2
    exit 1
fi

local_sha=$(git rev-parse --verify "$local_ref")
if advertised=$(git ls-remote --exit-code --refs -- "$push_url" "$remote_ref"); then
    read -r remote_sha advertised_ref <<< "$advertised"
    if [[ "$advertised_ref" != "$remote_ref" ]]; then
        echo "make push: could not resolve $remote_ref on $remote." >&2
        exit 1
    fi
else
    status=$?
    [ "$status" -eq 2 ] || exit "$status"
    remote_sha=${local_sha//?/0}
fi
if [[ "$local_sha" == "$remote_sha" ]]; then
    echo "make push: $remote/${remote_ref#refs/heads/} is up to date."
    exit 0
fi

receipt_dir=$(mktemp -d "${TMPDIR:-/tmp}/csp-feature-push.XXXXXX")
trap 'rm -rf -- "$receipt_dir"' EXIT
trap 'exit 1' HUP INT TERM
export CSP_FEATURE_PUSH_RECEIPT="$receipt_dir/passed"

# Use the same Git-provided environment as the regular hook.
git -c 'alias.csp-prepare-feature=!.githooks/pre-push --prepare-feature-push' \
    csp-prepare-feature "$remote" "$push_url" <<< "$local_ref $local_sha $remote_ref $remote_sha"
git push --no-follow-tags -- "$remote" "$local_ref:$remote_ref"
