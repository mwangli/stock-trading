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
      cp "$source_dir/stock-core/pyproject.toml" "$source_dir/stock-core/uv.lock" "$source_dir/stock-core/Dockerfile.dependencies" "$payload/stock-core/"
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
