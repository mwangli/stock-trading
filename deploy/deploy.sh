#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
host="${1:-}"
if [ -z "$host" ]; then
  server_ip=""
  server_user=""
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    if [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?(SERVER_IP|SERVER_USER)[[:space:]]*=[[:space:]]*(.*)$ ]]; then
      value="${BASH_REMATCH[3]}"
      value="${value%\"}"; value="${value#\"}"
      value="${value%\'}"; value="${value#\'}"
      case "${BASH_REMATCH[2]}" in
        SERVER_IP) server_ip="$value" ;;
        SERVER_USER) server_user="$value" ;;
      esac
    fi
  done < "$root/.env"
  [[ "$server_ip" =~ ^[A-Za-z0-9._:-]+$ && "$server_user" =~ ^[A-Za-z0-9._-]+$ ]] || { echo 'Configure SERVER_IP and SERVER_USER in .env.' >&2; exit 1; }
  host="$server_user@$server_ip"
fi
selection="${2:-all}"
case "$selection" in
  all) modules=(stock-core stock-server stock-web) ;;
  stock-core|stock-server|stock-web) modules=("$selection") ;;
  *) echo "Unsupported deployment module: $selection" >&2; exit 2 ;;
esac
[ "$#" -le 2 ] || { echo 'Too many arguments.' >&2; exit 2; }

[ "$(git -C "$root" branch --show-current)" = master ] || { echo 'Deploy from master.' >&2; exit 1; }
revision="$(git -C "$root" rev-parse HEAD)"
git -C "$root" cat-file -e "$revision:deploy/deploy.sh" && git -C "$root" cat-file -e "$revision:deploy/install-release.sh" && git -C "$root" diff --quiet "$revision" -- deploy/deploy.sh deploy/install-release.sh || { echo 'Commit deployment script changes first.' >&2; exit 1; }
umask 077
mkdir -p "$root/.tmp"
tmp="$(mktemp -d "$root/.tmp/deploy.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
source_dir="$tmp/source"
payload="$tmp/payload"
mkdir "$source_dir" "$payload"
git -C "$root" archive "$revision" | tar -xf - -C "$source_dir"
release_id="$(date -u +%Y%m%dT%H%M%SZ)-${revision:0:12}-${tmp##*.}"

for module in "${modules[@]}"; do
  mkdir -p "$payload/$module"
  cp "$source_dir/$module/Dockerfile" "$payload/$module/Dockerfile"
  case "$module" in
    stock-core)
      mkdir -p "$payload/stock-core/dist"
      uv build --wheel --out-dir "$payload/stock-core/dist" "$source_dir/stock-core"
      cp "$source_dir/stock-core/pyproject.toml" "$source_dir/stock-core/uv.lock" "$payload/stock-core/"
      ;;
    stock-server)
      (cd "$source_dir" && mvn -B -DskipTests -f stock-server/pom.xml package)
      mkdir -p "$payload/stock-server/target"
      cp "$source_dir/stock-server/target/app.jar" "$payload/stock-server/target/app.jar"
      cp "$source_dir/README.md" "$payload/README.md"
      cp -R "$source_dir/documents" "$payload/documents"
      ;;
    stock-web)
      (cd "$source_dir/stock-web" && npm ci && npm run build)
      cp -R "$source_dir/stock-web/dist" "$payload/stock-web/dist"
      cp "$source_dir/stock-web/nginx.conf" "$payload/stock-web/nginx.conf"
      ;;
  esac
done
cp "$source_dir/docker-compose.yml" "$payload/docker-compose.yml"
cp "$source_dir/deploy/install-release.sh" "$source_dir/deploy/scheduler.sh" "$payload/"

printf -v upload_command 'set -eu; root="$HOME/stock-trading"; mkdir -p "$root/.tmp"; stage="$root/.tmp/incoming-%s"; mkdir -m 700 "$stage"; trap '\''rm -rf -- "$stage"'\'' EXIT; tar -xf - -C "$stage"; trap - EXIT' "$release_id"
tar -cf - -C "$payload" . | ssh -o StrictHostKeyChecking=yes -- "$host" "$upload_command"
printf -v install_command 'exec bash "$HOME/stock-trading/.tmp/incoming-%s/install-release.sh" %q %q %q' "$release_id" "$revision" "$release_id" "$selection"
ssh -o StrictHostKeyChecking=yes -- "$host" "$install_command"
