#!/bin/bash
# Creates a GitHub release from the current `dev` HEAD; .github/workflows/publish.yml then builds the images and offers
# the version in Home Assistant. See docs/specs/releases.md.
#
#   scripts/release.sh 0.2.13-b9   beta: pre-release v0.2.13-b9, notes from "# v0.2.13 - unreleased" in CHANGELOG.md
#   scripts/release.sh 0.2.13      stable: renames that heading to "# v0.2.13 - YYYY-MM-DD", commits and pushes it,
#                                  releases v0.2.13
#
# Runs with your own `gh` login: a release created by a workflow (GITHUB_TOKEN) would not trigger publish.yml.
set -euo pipefail

usage() { echo "usage: $0 X.Y.Z-bN | X.Y.Z" >&2; exit 1; }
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
if git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
    echo "tag $tag exists" >&2
    exit 1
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
read -r -p "Create the release? [y/N] " answer
[[ "$answer" == y || "$answer" == Y ]] || exit 1

if [[ "$channel" == stable && "$heading" == "$unreleased" ]]; then
    sed -i "s/^$unreleased\$/$released/" CHANGELOG.md
    git commit -q -m "changelog: v$base" CHANGELOG.md
    git push -q origin HEAD:dev
fi

flags=()
[[ "$channel" == beta ]] && flags+=(--prerelease)
git tag "$tag"
git push -q origin "refs/tags/$tag"
gh release create "$tag" --verify-tag --title "$tag" --notes "$notes" "${flags[@]}"
echo "publish.yml is running: gh run watch \$(gh run list --workflow publish.yml --limit 1 --json databaseId --jq '.[0].databaseId')"
