#!/usr/bin/env bash
set -euo pipefail

mode="${1:---check}"
project_dir="${STOCK_TRADING_PROJECT_DIR:-$HOME/stock-trading}"

check_environment() {
  command -v docker >/dev/null 2>&1 || { echo "Docker is required." >&2; return 1; }
  docker compose version >/dev/null
  command -v crontab >/dev/null 2>&1 || { echo "crontab is required." >&2; return 1; }
  if [ ! -f "$project_dir/docker-compose.yml" ] || [ ! -w "$project_dir" ]; then
    echo "A writable project checkout with docker-compose.yml is required: $project_dir" >&2
    return 1
  fi
}

case "$mode" in
  --check) check_environment ;;
  --apply)
    check_environment
    mkdir -p "$project_dir"/data/{market,models,state,logs} "$project_dir/config" "$project_dir/.tmp"
    ;;
  *) echo "Usage: $0 --check|--apply" >&2; exit 2 ;;
esac
