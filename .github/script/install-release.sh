#!/usr/bin/env bash
set -euo pipefail

repository="${1:?Repository is required}"
revision="${2:?Revision is required}"
selection="${3:?Module is required}"
case "$selection" in
  all) modules=(stock-core stock-server stock-web) ;;
  stock-core|stock-server|stock-web) modules=("$selection") ;;
  *) echo 'Unsupported deployment module.' >&2; exit 2 ;;
esac
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid revision.' >&2; exit 2; }
root="$HOME/stock-trading"
source_dir="$root/source"
mkdir -p "$root"
exec 9>"$root/.deploy.lock"
flock -n 9 || { echo 'Another deployment is running.' >&2; exit 1; }
[ -f "$root/.env" ] || { echo 'Configure the server root .env first.' >&2; exit 1; }
if [ ! -f "$root/docker-compose.yml" ] && [ "$selection" != all ]; then
  echo 'The initial deployment requires all modules.' >&2; exit 1
fi

if [ ! -e "$source_dir" ]; then
  git clone --branch master --single-branch -- "$repository" "$source_dir"
fi
[ -d "$source_dir/.git" ] || { echo 'Source directory is not a Git checkout.' >&2; exit 1; }
[ "$(git -C "$source_dir" remote get-url origin)" = "$repository" ] || { echo 'Source repository does not match.' >&2; exit 1; }
[ "$(git -C "$source_dir" branch --show-current)" = master ] || { echo 'Server checkout must be on master.' >&2; exit 1; }
[ -z "$(git -C "$source_dir" status --porcelain)" ] || { echo 'Server checkout has uncommitted changes.' >&2; exit 1; }
git -C "$source_dir" fetch origin master
[ "$(git -C "$source_dir" rev-parse FETCH_HEAD)" = "$revision" ] || { echo 'Push the selected master revision before deployment.' >&2; exit 1; }
git -C "$source_dir" merge --ff-only FETCH_HEAD
[ "$(git -C "$source_dir" rev-parse HEAD)" = "$revision" ] || { echo 'Server checkout does not match the selected revision.' >&2; exit 1; }

command -v docker >/dev/null
docker compose version >/dev/null
command -v crontab >/dev/null
command -v python3 >/dev/null
release_id="$(date -u +%Y%m%dT%H%M%SZ)-${revision:0:12}-$$"
for module in "${modules[@]}"; do
  case "$module" in
    stock-core) bases=(python:3.12.0-slim) ;;
    stock-server) bases=(maven:3.9.9-eclipse-temurin-17 eclipse-temurin:17-jre-jammy) ;;
    stock-web) bases=(node:22.22.3-alpine nginx:1.27-alpine) ;;
  esac
  for image in "${bases[@]}"; do
    docker image inspect "$image" >/dev/null || { echo "Missing local base image: $image" >&2; exit 1; }
  done
  build_args=()
  if [ "$module" = stock-core ]; then
    build_args+=(--build-arg PYPI_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple)
    build_args+=(--build-arg PYPI_FILES_URL=https://pypi.tuna.tsinghua.edu.cn)
  fi
  DOCKER_BUILDKIT=0 docker build --pull=false "${build_args[@]}" \
    --tag "stock-trading/$module:$release_id" \
    --file "$source_dir/$module/Dockerfile" "$source_dir"
done

backup="$root/releases/$release_id/previous"
mkdir -p -m 0700 "$backup"
cp "$root/.env" "$backup/runtime.env.before"
[ ! -f "$root/docker-compose.yml" ] || cp "$root/docker-compose.yml" "$backup/docker-compose.yml"
[ ! -f "$root/config/scheduler.sh" ] || cp "$root/config/scheduler.sh" "$backup/scheduler.sh"
[ ! -f "$root/config/stock-trading.cron" ] || cp "$root/config/stock-trading.cron" "$backup/stock-trading.cron"
crontab -l > "$backup/crontab" 2>/dev/null || true
python3 -I - "$root" "$backup" <<'PY'
from pathlib import Path
import sqlite3
import sys
root, backup = map(Path, sys.argv[1:])
database = root / 'data/state/trading.db'
if database.exists():
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as source, sqlite3.connect(backup / 'trading.db') as target:
        source.backup(target)
PY
previous_images=()
if [ -f "$backup/docker-compose.yml" ]; then
  for module in "${modules[@]}"; do
    container="$(docker compose --project-directory "$root" ps -q "$module")"
    if [ -n "$container" ]; then
      previous_images+=("$(docker inspect --format '{{.Image}}' "$container")")
    fi
  done
fi
rollback() {
  trap - ERR
  cp "$backup/runtime.env.before" "$root/.env"
  if [ -f "$backup/docker-compose.yml" ]; then
    cp "$backup/docker-compose.yml" "$root/docker-compose.yml"
    docker compose --project-directory "$root" up -d --no-build --no-deps --wait --wait-timeout 240 "${modules[@]}" || true
  else
    docker compose --project-directory "$root" stop "${modules[@]}" || true
  fi
  [ ! -f "$backup/scheduler.sh" ] || cp "$backup/scheduler.sh" "$root/config/scheduler.sh"
  [ ! -f "$backup/stock-trading.cron" ] || cp "$backup/stock-trading.cron" "$root/config/stock-trading.cron"
  crontab "$backup/crontab" || true
  echo 'Deployment failed; attempted rollback. Database backup was not restored.' >&2
  exit 1
}
trap rollback ERR
python3 -I - "$root/.env" "$release_id" "${modules[@]}" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
release = sys.argv[2]
updates = {module.upper().replace('-', '_') + '_IMAGE': f'stock-trading/{module}:{release}' for module in sys.argv[3:]}
lines = [line for line in path.read_text().splitlines() if line.split('=', 1)[0].strip() not in updates]
lines.extend(f'{key}={value}' for key, value in updates.items())
path.write_text('\n'.join(lines) + '\n')
path.chmod(0o600)
PY
cp "$source_dir/docker-compose.yml" "$root/docker-compose.yml"
docker compose --project-directory "$root" config --quiet
docker compose --project-directory "$root" up -d --no-build --no-deps --wait --wait-timeout 240 "${modules[@]}"
if [[ " ${modules[*]} " == *' stock-core '* ]]; then
  bash "$source_dir/.github/script/scheduler.sh" install "$root" "$source_dir/.github" "$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
fi
for module in "${modules[@]}"; do
  container="$(docker compose --project-directory "$root" ps -q "$module")"
  docker inspect --format '{{.Name}} image={{.Config.Image}} created={{.Created}} status={{.State.Status}} health={{.State.Health.Status}}' "$container"
done
trap - ERR

for module in "${modules[@]}"; do
  current="stock-trading/$module:$release_id"
  while IFS= read -r image; do
    [ -n "$image" ] && [ "$image" != "$current" ] || continue
    image_id="$(docker image inspect --format '{{.Id}}' "$image")"
    if [[ " ${previous_images[*]} " != *" $image_id "* ]]; then
      docker image rm "$image" || echo "Retained image still in use: $image" >&2
    fi
  done < <(docker image ls "stock-trading/$module" --format '{{.Repository}}:{{.Tag}}')
done
printf 'Deployment complete: %s\n' "$release_id"
