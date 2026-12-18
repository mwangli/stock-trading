#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
selection="${1:-all}"
case "$selection" in
  all) modules=(stock-core stock-server stock-web) ;;
  stock-core|stock-server|stock-web) modules=("$selection") ;;
  *) echo "Unsupported deployment module: $selection" >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { echo 'Too many arguments.' >&2; exit 2; }
python -c 'import paramiko' || { echo 'Install Paramiko for the local Python interpreter.' >&2; exit 1; }
if docker info >/dev/null 2>&1; then
  docker_cmd=(docker)
elif command -v wsl.exe >/dev/null 2>&1 && wsl.exe --exec docker info >/dev/null 2>&1; then
  docker_cmd=(wsl.exe --exec docker)
else
  echo 'A local Linux Docker engine is required.' >&2; exit 1
fi

[ "$(git -C "$root" branch --show-current)" = master ] || { echo 'Deploy from master.' >&2; exit 1; }
revision="$(git -C "$root" rev-parse HEAD)"
git -C "$root" cat-file -e "$revision:deploy/deploy.sh" && git -C "$root" cat-file -e "$revision:deploy/install-release.sh" && git -C "$root" diff --quiet "$revision" -- deploy/deploy.sh deploy/install-release.sh || { echo 'Commit deployment script changes first.' >&2; exit 1; }
umask 077
mkdir -p "$root/.tmp"
tmp="$(mktemp -d "$root/.tmp/deploy.XXXXXXXX")"
images=()
cleanup() {
  if [ "${#images[@]}" -gt 0 ]; then
    MSYS_NO_PATHCONV=1 "${docker_cmd[@]}" image rm --no-prune "${images[@]}" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$tmp"
}
trap cleanup EXIT
source_dir="$tmp/source"
context="$tmp/context"
payload="$tmp/payload"
mkdir "$source_dir" "$context" "$payload"
git -C "$root" archive "$revision" | tar -xf - -C "$source_dir"
release_id="$(date -u +%Y%m%dT%H%M%SZ)-${revision:0:12}-${tmp##*.}"

for module in "${modules[@]}"; do
  mkdir -p "$context/$module"
  cp "$source_dir/$module/Dockerfile" "$context/$module/Dockerfile"
  case "$module" in
    stock-core)
      mkdir -p "$context/stock-core/dist"
      uv build --wheel --out-dir "$context/stock-core/dist" "$source_dir/stock-core"
      cp "$source_dir/stock-core/pyproject.toml" "$source_dir/stock-core/uv.lock" "$source_dir/stock-core/Dockerfile.dependencies" "$context/stock-core/"
      cp -R "$context/stock-core" "$payload/stock-core"
      ;;
    stock-server)
      (cd "$source_dir" && mvn -B -DskipTests -f stock-server/pom.xml package)
      mkdir -p "$context/stock-server/target"
      cp "$source_dir/stock-server/target/app.jar" "$context/stock-server/target/app.jar"
      cp "$source_dir/README.md" "$context/README.md"
      cp -R "$source_dir/documents" "$context/documents"
      ;;
    stock-web)
      (cd "$source_dir/stock-web" && npm ci && npm run build)
      cp -R "$source_dir/stock-web/dist" "$context/stock-web/dist"
      cp "$source_dir/stock-web/nginx.conf" "$context/stock-web/nginx.conf"
      ;;
  esac
done
if [ "${docker_cmd[0]}" = wsl.exe ]; then
  build_context="$(MSYS_NO_PATHCONV=1 wsl.exe --exec wslpath -u "$(cygpath -m "$context")" | tr -d '\r')"
  image_archive="$(MSYS_NO_PATHCONV=1 wsl.exe --exec wslpath -u "$(cygpath -m "$payload")" | tr -d '\r')/images.tar"
elif command -v cygpath >/dev/null 2>&1; then
  build_context="$(cygpath -m "$context")"
  image_archive="$(cygpath -m "$payload")/images.tar"
else
  build_context="$context"
  image_archive="$payload/images.tar"
fi
archive_images=()
if [[ " ${modules[*]} " == *' stock-core '* ]]; then
  dependency_hash="$(cd "$context/stock-core" && for file in Dockerfile.dependencies pyproject.toml uv.lock; do tr -d '\r' < "$file" | sha256sum | cut -d' ' -f1; done | sha256sum | cut -d' ' -f1)"
  dependency_image="stock-trading/core-deps:$dependency_hash"
  remote_has_dependencies="$(python - "$root/.env" "$dependency_image" <<'PY'
from pathlib import Path
import sys
import paramiko

values = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines():
    key, sep, value = line.partition("=")
    key = key.strip().removeprefix("export ").strip()
    if sep and key in {"SERVER_IP", "SERVER_USER", "SERVER_PASS"}:
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
if not all(values.get(key) for key in ("SERVER_IP", "SERVER_USER", "SERVER_PASS")):
    raise SystemExit("Configure SERVER_IP, SERVER_USER and SERVER_PASS in .env.")
client = paramiko.SSHClient()
client.load_system_host_keys()
try:
    client.connect(values["SERVER_IP"], username=values["SERVER_USER"], password=values["SERVER_PASS"], timeout=30, allow_agent=False, look_for_keys=False)
    _, stdout, _ = client.exec_command(f"docker info >/dev/null 2>&1 && (docker image inspect {sys.argv[2]} >/dev/null 2>&1 && printf present || printf missing)")
    result = stdout.read().decode()
    if stdout.channel.recv_exit_status() or result not in {"present", "missing"}:
        raise SystemExit("Unable to inspect server dependency image.")
    print(result)
finally:
    client.close()
PY
)"
  if [ "$remote_has_dependencies" = missing ]; then
    if ! MSYS_NO_PATHCONV=1 "${docker_cmd[@]}" image inspect "$dependency_image" >/dev/null 2>&1; then
      MSYS_NO_PATHCONV=1 "${docker_cmd[@]}" build --platform linux/amd64 --pull=false --build-arg PYPI_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple --build-arg PYPI_FILES_URL=https://pypi.tuna.tsinghua.edu.cn --tag "$dependency_image" --file "$build_context/stock-core/Dockerfile.dependencies" "$build_context"
    fi
    archive_images+=("$dependency_image")
  fi
fi
for module in "${modules[@]}"; do
  [ "$module" != stock-core ] || continue
  image="stock-trading/$module:$release_id"
  MSYS_NO_PATHCONV=1 "${docker_cmd[@]}" build --platform linux/amd64 --pull=false --tag "$image" --file "$build_context/$module/Dockerfile" "$build_context"
  images+=("$image")
  archive_images+=("$image")
done
if [ "${#archive_images[@]}" -gt 0 ]; then
  MSYS_NO_PATHCONV=1 "${docker_cmd[@]}" save --output "$image_archive" "${archive_images[@]}"
fi
cp "$source_dir/docker-compose.yml" "$payload/docker-compose.yml"
cp "$source_dir/deploy/install-release.sh" "$source_dir/deploy/scheduler.sh" "$payload/"

printf -v upload_command 'set -eu; root="$HOME/stock-trading"; mkdir -p "$root/.tmp"; stage="$root/.tmp/incoming-%s"; mkdir -m 700 "$stage"; trap '\''rm -rf -- "$stage"'\'' EXIT; tar -xf - -C "$stage"; trap - EXIT' "$release_id"
tar -cf "$tmp/payload.tar" -C "$payload" .
printf -v install_command 'exec bash "$HOME/stock-trading/.tmp/incoming-%s/install-release.sh" %q %q %q' "$release_id" "$revision" "$release_id" "$selection"
python - "$root/.env" "$tmp/payload.tar" "$upload_command" "$install_command" <<'PY'
from pathlib import Path
import sys
import paramiko

values = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines():
    key, sep, value = line.partition("=")
    key = key.strip().removeprefix("export ").strip()
    if sep and key in {"SERVER_IP", "SERVER_USER", "SERVER_PASS"}:
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
if not all(values.get(key) for key in ("SERVER_IP", "SERVER_USER", "SERVER_PASS")):
    raise SystemExit("Configure SERVER_IP, SERVER_USER and SERVER_PASS in .env.")

client = paramiko.SSHClient()
client.load_system_host_keys()
try:
    client.connect(values["SERVER_IP"], username=values["SERVER_USER"], password=values["SERVER_PASS"], timeout=30, allow_agent=False, look_for_keys=False)
    stdin, stdout, _ = client.exec_command(sys.argv[3])
    stdin.channel.set_combine_stderr(True)
    with Path(sys.argv[2]).open("rb") as archive:
        while chunk := archive.read(1024 * 1024):
            stdin.write(chunk)
    stdin.flush()
    stdin.channel.shutdown_write()
    output = stdout.read()
    if stdout.channel.recv_exit_status():
        sys.stderr.buffer.write(output)
        raise SystemExit("Artifact upload failed.")
    _, stdout, _ = client.exec_command(sys.argv[4], get_pty=True)
    while chunk := stdout.channel.recv(32768):
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    raise SystemExit(stdout.channel.recv_exit_status())
finally:
    client.close()
PY
