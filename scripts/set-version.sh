#!/bin/sh
# Sets the version line of config.yaml and/or pyproject.toml.
# usage: scripts/set-version.sh VERSION [FILE...]   (default files: config.yaml pyproject.toml)
set -eu
version=$1
shift
[ $# -gt 0 ] || set -- config.yaml pyproject.toml
for f in "$@"; do
    case "$f" in
        *config.yaml) sed -i "s/^version: .*/version: \"$version\"/" "$f" ;;
        *pyproject.toml) sed -i "s/^version = .*/version = \"$version\"/" "$f" ;;
        *) echo "don't know how to set the version in $f" >&2; exit 1 ;;
    esac
    grep -q "^version.*\"$version\"" "$f" || { echo "no version line set in $f" >&2; exit 1; }
done
