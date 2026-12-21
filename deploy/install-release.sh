#!/usr/bin/env bash
set -euo pipefail

revision="${1:?Revision is required}"
release_id="${2:?Release ID is required}"
selection="${3:?Module is required}"
case "$selection" in
  all) modules=(stock-core stock-server stock-web) ;;
  stock-core|stock-server|stock-web) modules=("$selection") ;;
  *) echo 'Unsupported deployment module.' >&2; exit 2 ;;
esac
[[ "$revision" =~ ^[0-9a-f]{40}$ && "$release_id" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}-[a-zA-Z0-9]{8}$ && "$release_id" == *"-${revision:0:12}-"* ]] || { echo 'Invalid release.' >&2; exit 2; }
root="$HOME/stock-trading"
stage="$root/.tmp/incoming-$release_id"
[ -d "$stage" ] || { echo 'Release staging directory is missing.' >&2; exit 1; }
umask 077
env_tmp=""
trap 'rm -f -- "$env_tmp"; rm -rf -- "$stage"' EXIT
exec 9>"$root/.deploy.lock"
flock -n 9 || { echo 'Another deployment is running.' >&2; exit 1; }
[ -f "$root/.env" ] || { echo 'Configure the server root .env first.' >&2; exit 1; }
if [ ! -f "$root/docker-compose.yml" ] && [ "$selection" != all ]; then
  echo 'The initial deployment requires all modules.' >&2; exit 1
fi

for module in "${modules[@]}"; do
  build_args=()
  if [ "$module" = stock-core ]; then
    python_base_image="docker.m.daocloud.io/library/python@sha256:19a6235339a74eca01227b03629f63b6f5020abc21142436eced6ec3a9839a76"
    dependency_hash="$(cd "$stage/stock-core" && { for file in Dockerfile.dependencies pyproject.toml uv.lock; do tr -d '\r' < "$file" | sha256sum | cut -d' ' -f1; done; printf '%s\n' "$python_base_image"; } | sha256sum | cut -d' ' -f1)"
    dependency_image="stock-trading/core-deps:$dependency_hash"
    if ! docker image inspect "$dependency_image" >/dev/null 2>&1; then
      docker build --platform linux/amd64 --pull=false --build-arg "PYTHON_BASE_IMAGE=$python_base_image" --build-arg PYPI_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple --build-arg PYPI_FILES_URL=https://pypi.tuna.tsinghua.edu.cn --tag "$dependency_image" --file "$stage/stock-core/Dockerfile.dependencies" "$stage"
    fi
    build_args+=(--build-arg "DEPENDENCY_IMAGE=$dependency_image")
  fi
  docker build --platform linux/amd64 --pull=false "${build_args[@]}" --tag "stock-trading/$module:$release_id" --file "$stage/$module/Dockerfile" "$stage"
  docker image inspect "stock-trading/$module:$release_id" >/dev/null
done

backup="$root/.deploy-previous"
mkdir -p -m 0700 "$backup"
cp "$root/.env" "$backup/runtime.env.before"
[ ! -f "$root/docker-compose.yml" ] || cp "$root/docker-compose.yml" "$backup/docker-compose.yml"
previous_images=()
if [ -f "$root/docker-compose.yml" ]; then
  configured_images="$(docker compose --project-directory "$root" config --images)"
  while IFS= read -r image; do
    image_id="$(docker image inspect --format '{{.Id}}' "$image" 2>/dev/null)" || continue
    previous_images+=("$image_id")
  done <<< "$configured_images"
  for module in "${modules[@]}"; do
    container="$(docker compose --project-directory "$root" ps -q "$module")"
    [ -z "$container" ] || previous_images+=("$(docker inspect --format '{{.Image}}' "$container")")
  done
fi
keys=" "
for module in "${modules[@]}"; do
  key="${module^^}"
  keys+="${key//-/_}_IMAGE "
done
env_tmp="$(mktemp "$root/.env.deploy.XXXXXXXX")"
awk -F= -v keys="$keys" '{ key=$1; gsub(/^[ \t]+|[ \t]+$/, "", key); if (index(keys, " " key " ") == 0) print }' "$root/.env" > "$env_tmp"
for module in "${modules[@]}"; do
  key="${module^^}"
  printf '%s_IMAGE=stock-trading/%s:%s\n' "${key//-/_}" "$module" "$release_id" >> "$env_tmp"
done
mv -f -- "$env_tmp" "$root/.env"
env_tmp=""
cp "$stage/docker-compose.yml" "$root/docker-compose.yml"
docker compose --project-directory "$root" config --quiet
docker compose --project-directory "$root" up -d --no-build --pull never --no-deps --wait --wait-timeout 240 "${modules[@]}"
if [[ " ${modules[*]} " == *' stock-core '* ]]; then
  bash "$stage/scheduler.sh" install "$root" "$stage" "$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
fi
for module in "${modules[@]}"; do
  container="$(docker compose --project-directory "$root" ps -q "$module")"
  docker inspect --format '{{.Name}} image={{.Config.Image}} created={{.Created}} status={{.State.Status}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container"
done

container_images=()
containers="$(docker ps -aq)"
while IFS= read -r container; do
  [ -z "$container" ] || container_images+=("$(docker inspect --format '{{.Image}}' "$container")")
done <<< "$containers"
for module in "${modules[@]}"; do
  current="stock-trading/$module:$release_id"
  while IFS= read -r image; do
    tag="${image##*:}"
    [[ "$tag" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}-[a-zA-Z0-9]{8}$ ]] || continue
    [ "$image" != "$current" ] || continue
    image_id="$(docker image inspect --format '{{.Id}}' "$image")"
    if [[ " ${previous_images[*]} ${container_images[*]} " != *" $image_id "* ]]; then
      docker image rm --no-prune "$image" || echo 'Retained an image still in use.' >&2
    fi
  done < <(docker image ls "stock-trading/$module" --format '{{.Repository}}:{{.Tag}}')
done
printf 'Deployment complete: %s\n' "$release_id"
