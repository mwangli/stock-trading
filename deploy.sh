#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
selection="${1:-all}"
case "$selection" in
  all) modules=(stock-core stock-server stock-web) ;;
  stock-core|stock-server|stock-web) modules=("$selection") ;;
  *) echo "Unsupported deployment module: $selection" >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { echo 'Too many arguments.' >&2; exit 2; }

registry=""
namespace=""
username=""
password=""
while IFS= read -r line || [ -n "$line" ]; do
  line="${line%$'\r'}"
  if [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?(ALIYUN_ACR_REGISTRY|ALIYUN_ACR_NAMESPACE|ALIYUN_ACR_USERNAME|ALIYUN_ACR_PASSWORD)[[:space:]]*=[[:space:]]*(.*)$ ]]; then
    key="${BASH_REMATCH[2]}"
    value="${BASH_REMATCH[3]}"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    case "$key" in
      ALIYUN_ACR_REGISTRY) registry="$value" ;;
      ALIYUN_ACR_NAMESPACE) namespace="$value" ;;
      ALIYUN_ACR_USERNAME) username="$value" ;;
      ALIYUN_ACR_PASSWORD) password="$value" ;;
    esac
  fi
done < "$root/.env"
[[ "$registry" =~ ^[a-z0-9.-]+(:[0-9]+)?$ && "$namespace" =~ ^[a-z0-9._-]+$ && -n "$username" && -n "$password" ]] || { echo 'Configure ALIYUN_ACR_REGISTRY, ALIYUN_ACR_NAMESPACE, ALIYUN_ACR_USERNAME and ALIYUN_ACR_PASSWORD in .env.' >&2; exit 1; }

[ "$(git -C "$root" branch --show-current)" = master ] || { echo 'Deploy from master.' >&2; exit 1; }
revision="$(git -C "$root" rev-parse HEAD)"
git -C "$root" cat-file -e "$revision:deploy.sh" && git -C "$root" diff --quiet "$revision" -- deploy.sh || { echo 'Commit deployment script changes first.' >&2; exit 1; }
umask 077
mkdir -p "$root/.tmp"
tmp="$(mktemp -d "$root/.tmp/deploy.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
source_dir="$tmp/source"
payload="$tmp/payload"
mkdir "$source_dir" "$payload"
git -C "$root" archive "$revision" | tar -xf - -C "$source_dir"
release_id="$(date -u +%Y%m%dT%H%M%SZ)-${revision:0:12}"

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
  image="$registry/$namespace/$module"
  docker build --platform linux/amd64 --pull=false --tag "$image:$release_id" --file "$payload/$module/Dockerfile" "$payload"
done

printf '%s' "$password" | docker login "$registry" --username "$username" --password-stdin
unset password
for module in "${modules[@]}"; do
  image="$registry/$namespace/$module"
  docker push "$image:$release_id"
  docker tag "$image:$release_id" "$image:latest"
  docker push "$image:latest"
done
printf 'Images published: %s\n' "$release_id"
