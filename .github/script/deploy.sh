#!/usr/bin/env bash
set -euo pipefail

host="${1:?Usage: deploy.sh SSH_HOST [all|stock-core|stock-server|stock-web]}"
module="${2:-all}"
case "$module" in
  all|stock-core|stock-server|stock-web) ;;
  *) echo "Unsupported deployment module: $module" >&2; exit 2 ;;
esac
[ "$#" -le 2 ] || { echo 'Too many arguments.' >&2; exit 2; }

root="$(git rev-parse --show-toplevel)"
[ "$(git -C "$root" branch --show-current)" = master ] || { echo 'Deploy from master.' >&2; exit 1; }
git -C "$root" diff --quiet HEAD -- .github/script/install-release.sh || { echo 'Commit deployment script changes first.' >&2; exit 1; }
repository="${STOCK_DEPLOY_REPOSITORY:-$(git -C "$root" remote get-url origin)}"
revision="$(git -C "$root" rev-parse HEAD)"
printf -v remote_command 'script=$(base64 -d); exec bash -c "$script" -- %q %q %q </dev/null' "$repository" "$revision" "$module"
base64 < "$root/.github/script/install-release.sh" | ssh -o StrictHostKeyChecking=yes -- "$host" "$remote_command"
