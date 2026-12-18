#!/usr/bin/env bash
set -euo pipefail

install_scheduler() {
  local project_dir="${1:?}"
  local release_dir="${2:?}"
  local system_path="${3:?}"
  local config_dir="$project_dir/config"
  local cron_file="$config_dir/stock-trading.cron"
  local scheduler="$config_dir/scheduler.sh"
  local scheduler_source="$release_dir/scheduler.sh"
  local tmp_dir desired_cron current_cron next_cron installed_cron

  mkdir -p "$config_dir"
  if [ ! -x "$scheduler" ] || ! cmp -s "$scheduler_source" "$scheduler"; then
    install -m 0755 "$scheduler_source" "$scheduler"
  fi

  tmp_dir="$(mktemp -d "$config_dir/.install.XXXXXX")"
  trap "rm -rf -- '$tmp_dir'" EXIT
  desired_cron="$tmp_dir/desired.cron"
  current_cron="$tmp_dir/current.cron"
  next_cron="$tmp_dir/next.cron"
  installed_cron="$tmp_dir/installed.cron"

  cat > "$desired_cron" <<EOF
# STOCK_TRADING_CRON_BEGIN
PATH=$system_path
CRON_TZ=Asia/Shanghai
MAILTO=""

PROJECT_DIR=$project_dir
LOG=$project_dir/data/logs/stock-trading.log
SCHEDULER=$project_dir/config/scheduler.sh

# Check the configured images every five minutes.
*/5 * * * * flock -n "\$PROJECT_DIR/.image-update.lock" "\$SCHEDULER" update >> "\$LOG" 2>&1

# Sell during 09:30-11:30 continuous trading, then buy during 14:00-15:00
30 9 * * 1-5 "\$SCHEDULER" run "stock trade-sell"
0 14 * * 1-5 "\$SCHEDULER" run "stock trade-buy"

# After-close data readiness checks precede next-trading-day ranking.
# If a provider is late, report failure; never reuse a stale execution-date signal.
10 16 * * 1-5 "\$SCHEDULER" run "python -m stock_trading.runtime.client after-close"

# Historical orders and model review
20 20 * * 1-5 "\$SCHEDULER" run "python -m stock_trading.runtime.client order-review"

# Weekly cleanup; the application log rotates daily by date on its own.
0 3 * * 0 "\$SCHEDULER" run "stock system-clean"
# STOCK_TRADING_CRON_END
EOF

  crontab -l > "$current_cron" 2>/dev/null || true
  extract_managed_cron "$current_cron" > "$installed_cron"
  if ! cmp -s "$desired_cron" "$installed_cron"; then
    awk '
      $0 == "# STOCK_TRADING_CRON_BEGIN" { managed = 1; next }
      $0 == "# STOCK_TRADING_CRON_END" { managed = 0; next }
      !managed { print }
    ' "$current_cron" > "$next_cron"
    cat "$desired_cron" >> "$next_cron"
    crontab "$next_cron"
    crontab -l | extract_managed_cron > "$installed_cron"
    cmp "$desired_cron" "$installed_cron"
  fi

  cmp -s "$desired_cron" "$cron_file" || install -m 0644 "$desired_cron" "$cron_file"
}

extract_managed_cron() {
  awk '
    $0 == "# STOCK_TRADING_CRON_BEGIN" { managed = 1 }
    managed { print }
    $0 == "# STOCK_TRADING_CRON_END" { exit }
  ' "$@"
}

run_scheduled() {
  exec > /dev/null 2>> "${LOG:?}"
  cd "${PROJECT_DIR:?}"
  local command_spec
  local -a command_parts
  for command_spec in "$@"; do
    read -r -a command_parts <<< "$command_spec"
    docker compose --project-directory "$PROJECT_DIR" exec -T stock-core "${command_parts[@]}"
  done
}

update_images() {
  cd "${PROJECT_DIR:?}"
  for module in stock-core stock-server stock-web; do
    docker compose --project-directory "$PROJECT_DIR" pull --quiet "$module"
    docker compose --project-directory "$PROJECT_DIR" up -d --no-build --pull never --no-deps --wait --wait-timeout 240 "$module"
  done
}

mode="${1:-}"
shift || true
case "$mode" in
  install) install_scheduler "$@" ;;
  run) run_scheduled "$@" ;;
  update) update_images ;;
  *) echo "Usage: $0 install PROJECT_DIR RELEASE_DIR SYSTEM_PATH | run COMMAND... | update" >&2; exit 2 ;;
esac
