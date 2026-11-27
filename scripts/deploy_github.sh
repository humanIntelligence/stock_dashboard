#!/usr/bin/env bash
# Run from the project root after gh auth login. Override GH_BIN if needed.
set -euo pipefail
GH_BIN="${GH_BIN:-gh}"
repo='humanIntelligence/stock_dashboard'
"$GH_BIN" auth status
login=$("$GH_BIN" api user --jq .login)
if [ "$login" != 'humanIntelligence' ]; then
  echo 'Please log in as humanIntelligence before deploying.' >&2
  exit 1
fi
if ! "$GH_BIN" repo view "$repo" >/dev/null 2>&1; then
  "$GH_BIN" repo create "$repo" --public --description '收盘簿：A 股盘后复盘与每日自动更新 Dashboard'
fi
"$GH_BIN" auth setup-git
if git remote get-url origin >/dev/null 2>&1; then
  remote=$(git remote get-url origin)
  if [ "$remote" != "https://github.com/$repo.git" ] && [ "$remote" != "git@github.com:$repo.git" ]; then
    echo 'Existing origin points elsewhere; refusing to change it.' >&2
    exit 1
  fi
else
  git remote add origin "https://github.com/$repo.git"
fi
git push -u origin main
if "$GH_BIN" api "repos/$repo/pages" >/dev/null 2>&1; then
  "$GH_BIN" api --method PUT "repos/$repo/pages" -f build_type=workflow
else
  "$GH_BIN" api --method POST "repos/$repo/pages" -f build_type=workflow
fi
"$GH_BIN" workflow run dashboard.yml --repo "$repo" --ref main
"$GH_BIN" run list --repo "$repo" --workflow dashboard.yml --limit 3
echo 'After the deployment succeeds: https://humanIntelligence.github.io/stock_dashboard/'
