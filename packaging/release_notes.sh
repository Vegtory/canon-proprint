#!/bin/zsh
# Prints release notes: the commits since the previous release. Usage: release_notes.sh VERSION OWNER/REPO
set -euo pipefail
prev=$(git describe --tags --abbrev=0 --match 'v*' 2>/dev/null || true)
echo "## Changes"
echo
git log --no-merges --format='- %s (%h)' ${prev:+$prev..}HEAD
cat <<N

## Install

Download **ProPrint-$1.dmg**, open it and drag ProPrint to Applications. It needs an Apple silicon Mac with macOS 14 or later and the Canon PRO-10S driver.

The app is not signed with an Apple developer certificate, so macOS blocks the first start. Allow it under System Settings → Privacy & Security → *Open Anyway*.
N
if [ -n "$prev" ]; then echo; echo "**All changes:** https://github.com/$2/compare/$prev...v$1"; fi
