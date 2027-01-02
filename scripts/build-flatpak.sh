#!/usr/bin/env bash
# Build the local checkout and test its AppStream export without publishing.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
id=io.github.yeager.signal-lantern
manifest="$root/packaging/flatpak/$id.yml"
out="${XDG_CACHE_HOME:-$HOME/.cache}/signal-lantern/flatpak"
mkdir -p "$out"
cd "$out"

builder=(flatpak run --user org.flatpak.Builder)
lint=(flatpak run --user --command=flatpak-builder-lint org.flatpak.Builder)
"${lint[@]}" manifest "$manifest"
# Match flathub-build's media layout when testing the exported repository.
# The images are stored locally. This command does not upload them.
"${builder[@]}" --user --disable-rofiles-fuse --force-clean \
    --mirror-screenshots-url=https://dl.flathub.org/media \
    --compose-url-policy=full --repo=repo build "$manifest"
"${lint[@]}" repo repo
flatpak build-bundle repo "$id.flatpak" "$id"
printf 'Local bundle: %s/%s.flatpak\n' "$out" "$id"
