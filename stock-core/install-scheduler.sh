#!/usr/bin/env bash
set -euo pipefail

root="$HOME/stock-trading"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$root/.env" ] && [ -f "$root/docker-compose.yml" ] || { echo 'Configure .env and docker-compose.yml in the server runtime directory first.' >&2; exit 1; }
mkdir -p "$root/data/logs"
bash "$script_dir/scheduler.sh" install "$root" "$script_dir" "$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
printf 'Scheduler installed. Image updates run every five minutes.\n'
