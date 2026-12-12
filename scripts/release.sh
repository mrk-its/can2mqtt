#!/bin/bash
# Creates a GitHub release from the current `dev` HEAD; .github/workflows/publish.yml then builds the images and offers
# the version in Home Assistant. See docs/specs/releases.md.
#
#   scripts/release.sh 0.2.13-b9   beta: pre-release v0.2.13-b9, notes from "# v0.2.13 - unreleased" in CHANGELOG.md
#   scripts/release.sh 0.2.13      stable: renames that heading to "# v0.2.13 - YYYY-MM-DD", commits and pushes it,
#                                  releases v0.2.13
#
# --yes skips the confirmation (needed without a terminal, e.g. `! scripts/release.sh --yes 0.2.13-b9` in Claude Code).
# Re-running after a failure is fine: an existing tag on HEAD is reused.
# Runs with your own `gh` login: a release created by a workflow (GITHUB_TOKEN) would not trigger publish.yml.
set -euo pipefail

usage() { echo "usage: $0 [--yes] X.Y.Z-bN | X.Y.Z" >&2; exit 1; }
yes=
if [[ "${1:-}" == --yes || "${1:-}" == -y ]]; then
    yes=1
    shift
fi
[[ $# -eq 1 ]] || usage
version=$1
if [[ "$version" =~ ^([0-9]+\.[0-9]+\.[0-9]+)-b[0-9]+$ ]]; then
    channel=beta
elif [[ "$version" =~ ^([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
    channel=stable
else
    usage
fi
base=${BASH_REMATCH[1]}
tag=v$version

cd "$(git rev-parse --show-toplevel)"
[[ "$(git branch --show-current)" == dev ]] || { echo "releases are made from the dev branch" >&2; exit 1; }
git diff --quiet HEAD -- || { echo "uncommitted changes" >&2; exit 1; }
git fetch -q origin dev --tags
[[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/dev)" ]] || { echo "dev is not at origin/dev" >&2; exit 1; }
# the GitHub repository of `origin` (gh can't pick one itself when there are several remotes)
repo=$(git remote get-url origin | sed -E 's#^.*github\.com[:/]##; s#\.git$##')
if gh release view "$tag" --repo "$repo" >/dev/null 2>&1; then
    echo "release $tag exists" >&2
    exit 1
fi
tag_exists=
if git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
    if [[ "$(git rev-parse "$tag^{commit}")" != "$(git rev-parse HEAD)" ]]; then
        echo "tag $tag exists on another commit" >&2
        exit 1
    fi
    tag_exists=1
fi

# the CHANGELOG.md section of $base: from its heading to the next "# v" heading
section() {
    awk -v h="$1" '$0 == h { on = 1; next } on && /^# v/ { exit } on' CHANGELOG.md
}
unreleased="# v$base - unreleased"
released="# v$base - $(date +%F)"
# the section's heading: "# vX.Y.Z - unreleased", or "# vX.Y.Z - <date>" if already renamed
heading=$(grep -m1 -E "^# v${base//./\\.}( - .*)?\$" CHANGELOG.md || true)
[[ -n "$heading" ]] || { echo "CHANGELOG.md has no \"$unreleased\" heading" >&2; exit 1; }
notes=$(section "$heading")
[[ -n "${notes//[[:space:]]/}" ]] || { echo "the CHANGELOG.md section \"$heading\" is empty" >&2; exit 1; }

echo "$channel release $tag from $(git log -1 --format='%h %s')"
[[ "$channel" == stable && "$heading" == "$unreleased" ]] && echo "(after a commit renaming \"$unreleased\" to \"$released\")"
echo "--- release notes ---"
echo "$notes"
echo "---------------------"
if [[ -z "$yes" ]]; then
    [[ -t 0 ]] || { echo "no terminal to confirm on: run with --yes" >&2; exit 1; }
    read -r -p "Create the release in $repo? [y/N] " answer
    [[ "$answer" == y || "$answer" == Y ]] || exit 1
fi

if [[ "$channel" == stable && "$heading" == "$unreleased" && -z "$tag_exists" ]]; then
    sed -i "s/^$unreleased\$/$released/" CHANGELOG.md
    git commit -q -m "changelog: v$base" CHANGELOG.md
    git push -q origin HEAD:dev
fi

flags=()
[[ "$channel" == beta ]] && flags+=(--prerelease)
[[ -n "$tag_exists" ]] || git tag "$tag"
git push -q origin "refs/tags/$tag"
gh release create "$tag" --repo "$repo" --verify-tag --title "$tag" --notes "$notes" "${flags[@]}"
echo "publish.yml is running: gh run watch \$(gh run list --repo $repo --workflow publish.yml --limit 1 --json databaseId --jq '.[0].databaseId')"
