#!/usr/bin/env bash
# Publish site/ (from make report) to the gh-pages branch, which GitHub Pages serves.
# Run on mini1. One-time Pages setup: see docs/DEPLOY.md "Weekly run and GitHub Pages".
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SITE="$REPO/site"
REMOTE="${REMOTE:-origin}"
[[ -f "$SITE/index.html" ]] || { echo "No site/index.html: run make report first" >&2; exit 1; }

WT="$(mktemp -d)"
cleanup() { git -C "$REPO" worktree remove --force "$WT" >/dev/null 2>&1 || rm -rf "$WT"; }
trap cleanup EXIT

cd "$REPO"
git fetch -q "$REMOTE" gh-pages 2>/dev/null || true
if git show-ref -q --verify "refs/remotes/$REMOTE/gh-pages"; then
  git worktree add -q -B gh-pages "$WT" "$REMOTE/gh-pages"
else
  git worktree add -q --detach "$WT"
  git -C "$WT" checkout -q --orphan gh-pages
  git -C "$WT" rm -rfq . >/dev/null 2>&1 || true
fi

cp "$SITE/index.html" "$WT/index.html"
[[ -f "$SITE/data.json" ]] && cp "$SITE/data.json" "$WT/data.json"
touch "$WT/.nojekyll"

git -C "$WT" add -A
if git -C "$WT" diff --cached --quiet; then
  echo "Report unchanged; nothing to publish"
  exit 0
fi
git -C "$WT" commit -qm "Report $(date -u +%Y-%m-%dT%H:%MZ)"
git -C "$WT" push -q "$REMOTE" gh-pages
echo "Published to gh-pages"
