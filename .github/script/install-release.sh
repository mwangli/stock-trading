#!/usr/bin/env bash
set -euo pipefail

project_dir="${1:?Usage: install-release.sh PROJECT_DIR MODULE...}"
shift
if [ "$#" -eq 0 ]; then
  echo "Specify stock-web, stock-server or stock-core explicitly." >&2
  exit 2
fi
for module in "$@"; do
  case "$module" in
    stock-web|stock-server|stock-core) ;;
    *) echo "Unsupported deployment module: $module" >&2; exit 2 ;;
  esac
done

export STOCK_TRADING_PROJECT_DIR="$project_dir"
bash "$project_dir/.github/script/bootstrap-server.sh" --check
docker compose --project-directory "$project_dir" config --quiet
docker compose --project-directory "$project_dir" up -d --build --no-deps "$@"

for module in "$@"; do
  if [ "$module" = "stock-core" ]; then
    system_path="$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    bash "$project_dir/.github/script/scheduler.sh" install "$project_dir" "$project_dir/.github" "$system_path"
  fi
done
printf 'Updated modules: %s\n' "$*"
