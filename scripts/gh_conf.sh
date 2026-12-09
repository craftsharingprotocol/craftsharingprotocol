#!/bin/bash
# Diff or apply local .github/ config against the live GitHub repo.
# Usage: ./scripts/gh_conf.sh <repo> [--apply]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
GITHUB_DIR="$PROJECT_ROOT/.github"

# -- args ---------------------------------------------------------------------

REPO="${1:-}"
MODE="${2:-}"

if [ -z "$REPO" ]; then
    echo "❌ Usage: make gh-conf [REPO=owner/repo]" >&2
    exit 1
fi

# -- validation ---------------------------------------------------------------

if ! command -v gh &>/dev/null; then
    echo "❌ gh CLI not found. Install it from https://cli.github.com" >&2
    exit 1
fi

if ! command -v jq &>/dev/null; then
    echo "❌ jq not found. Install it with: brew install jq" >&2
    exit 1
fi

if ! gh auth status &>/dev/null; then
    echo "❌ Not authenticated. Run: gh auth login" >&2
    exit 1
fi

if ! gh api "repos/$REPO" &>/dev/null; then
    echo "❌ Repository '$REPO' not found or not accessible" >&2
    exit 1
fi

if [ ! -d "$GITHUB_DIR" ]; then
    echo "❌ .github/ directory not found at $GITHUB_DIR" >&2
    exit 1
fi

if [ ! -f "$GITHUB_DIR/website.txt" ]; then
    echo "❌ .github/website.txt not found at $GITHUB_DIR/website.txt" >&2
    exit 1
fi

# -- helpers ------------------------------------------------------------------

any_diff=0

_diff() {
    local label="$1" remote_json="$2" local_json="$3"
    local out
    out=$(diff --unified=2 \
        <(echo "$remote_json" | jq -S .) \
        <(echo "$local_json"  | jq -S .) || true)
    if [ -z "$out" ]; then
        echo "✅ $label"
    else
        echo "⚠️  $label"
        echo "$out" | tail -n +3 | sed \
            -e 's/^-/  - /' \
            -e 's/^+/  + /' \
            -e 's/^@@ /  @@ /' \
            -e 's/^  /    /'
        any_diff=1
    fi
}

# -- fetch & diff -------------------------------------------------------------

# description
desc_drift=0
if [ -f "$GITHUB_DIR/description.txt" ]; then
    remote_desc=$(gh api "repos/$REPO" --jq '.description // ""')
    local_desc=$(tr -d '\n' < "$GITHUB_DIR/description.txt")
    if [ "$remote_desc" = "$local_desc" ]; then
        echo "✅ description — up to date"
    else
        echo "⚠️  description — drift detected"
        echo "  - remote: $remote_desc"
        echo "  + local:  $local_desc"
        any_diff=1
        desc_drift=1
    fi
fi

# website
website_drift=0
remote_website=$(gh api "repos/$REPO" --jq '.homepage // ""')
local_website=$(tr -d '\n' < "$GITHUB_DIR/website.txt")
if [ "$remote_website" = "$local_website" ]; then
    echo "✅ website — up to date"
else
    echo "⚠️  website — drift detected"
    echo "  - remote: $remote_website"
    echo "  + local:  $local_website"
    any_diff=1
    website_drift=1
fi

# topics
topics_drift=0
if [ -f "$GITHUB_DIR/topics.json" ]; then
    remote_topics=$(gh api "repos/$REPO/topics" | jq -c '.names | sort')
    local_topics=$(jq -c 'sort' "$GITHUB_DIR/topics.json")
    _diff "topics" "$remote_topics" "$local_topics"
    [ "$remote_topics" = "$local_topics" ] || topics_drift=1
fi

# labels
labels_drift=0
if [ -f "$GITHUB_DIR/labels.json" ]; then
    remote_labels=$(gh api "repos/$REPO/labels" \
        | jq -c '[.[] | {name, color, description: (.description // "")}] | sort_by(.name)')
    local_labels=$(jq -c '[.[] | {name, color, description: (.description // "")}] | sort_by(.name)' \
        "$GITHUB_DIR/labels.json")
    _diff "labels" "$remote_labels" "$local_labels"
    [ "$remote_labels" = "$local_labels" ] || labels_drift=1
fi

# rulesets — fetch remote state once, store per-ruleset via name-mangled vars
# key: sanitized ruleset name (non-alphanumeric -> _), prefixed with rs_id_ / rs_drift_

_rs_key() { echo "$1" | tr -cs 'a-zA-Z0-9' '_'; }

if [ -d "$GITHUB_DIR/rulesets" ]; then
    remote_rulesets_list=$(gh api "repos/$REPO/rulesets")
    for file in "$GITHUB_DIR/rulesets"/*.json; do
        [ -f "$file" ] || continue
        name=$(jq -r '.name' "$file")
        key=$(_rs_key "$name")
        ruleset_id=$(echo "$remote_rulesets_list" \
            | jq -r ".[] | select(.name == \"$name\") | .id")
        if [ -z "$ruleset_id" ]; then
            echo "⚠️  ruleset: $name — not found on remote (would be created)"
            echo "  +++ local"
            jq -S . "$file" | sed 's/^/    /'
            any_diff=1
            eval "rs_id_${key}=''"
            eval "rs_drift_${key}=1"
        else
            remote=$(gh api "repos/$REPO/rulesets/$ruleset_id" \
                | jq 'del(.id, .node_id, .created_at, .updated_at, .source, .source_type, ._links)')
            _diff "ruleset: $name" "$remote" "$(cat "$file")"
            eval "rs_id_${key}='${ruleset_id}'"
            if [ "$(echo "$remote" | jq -S .)" != "$(jq -S . "$file")" ]; then
                eval "rs_drift_${key}=1"
            else
                eval "rs_drift_${key}=0"
            fi
        fi
    done
fi

# -- summary ------------------------------------------------------------------

echo ""
if [ "$any_diff" -eq 0 ]; then
    echo "☑️  All config is in sync with $REPO"
    exit 0
fi

if [ "$MODE" = "--apply" ]; then
    echo "⚠️  Drift detected."
else
    echo "⚠️  Drift detected. Run: make gh-conf-apply"
    exit 1
fi

# -- apply (reuses fetched state) ---------------------------------------------

echo ""
read -r -p "Apply changes to $REPO? [y/N] " confirm
[[ "$confirm" =~ ^[Yy]$ ]] || { echo "Aborted."; exit 0; }
echo ""

any_applied=0

if [ -f "$GITHUB_DIR/description.txt" ] && [ "$desc_drift" -eq 1 ]; then
    gh api "repos/$REPO" --method PATCH --field description="$local_desc" > /dev/null
    echo "✅ description applied"
    any_applied=1
elif [ -f "$GITHUB_DIR/description.txt" ]; then
    echo "☑️ description already in sync"
fi

if [ "$website_drift" -eq 1 ]; then
    gh api "repos/$REPO" --method PATCH --field homepage="$local_website" > /dev/null
    echo "✅ website applied"
    any_applied=1
else
    echo "☑️ website already in sync"
fi

if [ -f "$GITHUB_DIR/topics.json" ] && [ "$topics_drift" -eq 1 ]; then
    gh api "repos/$REPO/topics" --method PUT \
        --input <(jq '{names: .}' "$GITHUB_DIR/topics.json") > /dev/null
    echo "✅ topics applied"
    any_applied=1
elif [ -f "$GITHUB_DIR/topics.json" ]; then
    echo "☑️ topics already in sync"
fi

if [ -f "$GITHUB_DIR/labels.json" ] && [ "$labels_drift" -eq 1 ]; then
    while IFS= read -r label; do
        lname=$(echo "$label" | jq -r '.name')
        if gh api "repos/$REPO/labels/$lname" &>/dev/null; then
            gh api "repos/$REPO/labels/$lname" --method PATCH --input <(echo "$label") > /dev/null
            echo "  ✅ updated label: $lname"
        else
            gh api "repos/$REPO/labels" --method POST --input <(echo "$label") > /dev/null
            echo "  ✅ created label: $lname"
        fi
    done < <(jq -c '.[]' "$GITHUB_DIR/labels.json")
    any_applied=1
elif [ -f "$GITHUB_DIR/labels.json" ]; then
    echo "☑️ labels already in sync"
fi

if [ -d "$GITHUB_DIR/rulesets" ]; then
    for file in "$GITHUB_DIR/rulesets"/*.json; do
        [ -f "$file" ] || continue
        name=$(jq -r '.name' "$file")
        key=$(_rs_key "$name")
        drift=$(eval "echo \${rs_drift_${key}:-0}")
        rid=$(eval "echo \${rs_id_${key}:-}")
        if [ "$drift" -eq 1 ]; then
            if [ -n "$rid" ]; then
                gh api "repos/$REPO/rulesets/$rid" --method PUT --input "$file" > /dev/null
                echo "✅ ruleset '$name' applied"
            else
                gh api "repos/$REPO/rulesets" --method POST --input "$file" > /dev/null
                echo "✅ ruleset '$name' created"
            fi
            any_applied=1
        else
            echo "☑️ ruleset '$name' already in sync"
        fi
    done
fi

if [ "$any_applied" -eq 0 ]; then
    echo "☑️ Already in sync — nothing to apply"
fi
