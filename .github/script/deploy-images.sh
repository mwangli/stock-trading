#!/usr/bin/env bash
set -euo pipefail

root="${1:?}"
release="${2:?}"
case "${3:?}" in
  all) modules=(stock-core stock-server stock-web) ;;
  stock-web|stock-server|stock-core) modules=("$3") ;;
  *) exit 2 ;;
esac
[ -f "$root/.env" ] || { echo 'Configure the server root .env first.' >&2; exit 1; }
if [ ! -f "$root/docker-compose.yml" ] && [ "$3" != all ]; then
  echo 'The initial three-service deployment requires all modules.' >&2
  exit 1
fi
backup="$release/previous"
mkdir -m 0700 "$backup"
cp "$root/.env" "$backup/runtime.env.before"
[ ! -f "$root/docker-compose.yml" ] || cp "$root/docker-compose.yml" "$backup/docker-compose.yml"
crontab -l > "$backup/crontab" 2>/dev/null || true
legacy_web="$(docker inspect --format '{{.State.Running}}' stock-frontend 2>/dev/null || true)"

rollback() {
  trap - ERR
  if [[ " ${modules[*]} " == *' stock-web '* ]]; then
    docker compose --project-directory "$root" stop stock-web || true
  fi
  cp "$backup/runtime.env.before" "$root/.env"
  crontab "$backup/crontab" || true
  if [ -f "$backup/docker-compose.yml" ]; then
    cp "$backup/docker-compose.yml" "$root/docker-compose.yml"
    docker compose --project-directory "$root" up -d --no-build --no-deps --wait --wait-timeout 240 "${modules[@]}" || true
  elif [ "$legacy_web" = true ]; then
    docker start stock-backend stock-frontend || true
  fi
  echo 'Deployment failed; previous containers retained and database backup preserved.' >&2
  exit 1
}
trap rollback ERR

python3 -I - "$root" "$backup" "${modules[@]}" <<'PY'
import os
from pathlib import Path
import sqlite3
import sys
root, backup = map(Path, sys.argv[1:3])
path = root / 'data/state/trading.db'
if path.exists():
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as source, sqlite3.connect(backup / 'trading.db') as target:
        source.backup(target)
env = root / '.env'
updates = {module.upper().replace('-', '_') + '_IMAGE': os.environ['RELEASE_' + module.removeprefix('stock-').upper() + '_IMAGE'] for module in sys.argv[3:]}
lines = [line for line in env.read_text().splitlines() if line.split('=', 1)[0].strip() not in updates]
lines.extend(key + '=' + value for key, value in updates.items())
env.write_text('\n'.join(lines) + '\n')
env.chmod(0o600)
PY
cp "$release/docker-compose.yml" "$root/docker-compose.yml"
docker compose --project-directory "$root" config --quiet
docker compose --project-directory "$root" pull "${modules[@]}"

if [ "$legacy_web" = true ]; then
  STOCK_WEB_BIND=127.0.0.1 STOCK_WEB_PORT=8088 docker compose --project-directory "$root" up -d --no-build --wait --wait-timeout 240 "${modules[@]}"
  python3 -I - <<'PY'
import json
import urllib.request
with urllib.request.urlopen('http://127.0.0.1:8088/api/system/health', timeout=90) as response:
    data = json.load(response)['data']
assert data['status'] == 'UP'
assert data['market']['available'] and data['trading']['available']
print('STAGING_BUSINESS_HEALTH_OK')
PY
  docker stop stock-frontend
fi
docker compose --project-directory "$root" up -d --no-build --no-deps --wait --wait-timeout 240 "${modules[@]}"
if [[ " ${modules[*]} " == *' stock-core '* ]]; then
  bash "$release/.github/script/scheduler.sh" install "$root" "$release/.github" "$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
fi
if [ "$legacy_web" = true ]; then
  docker stop stock-backend
fi
for module in "${modules[@]}"; do
  container="$(docker compose --project-directory "$root" ps -q "$module")"
  docker inspect --format '{{.Name}} image={{.Config.Image}} created={{.Created}} status={{.State.Status}} health={{.State.Health.Status}}' "$container"
done
trap - ERR
