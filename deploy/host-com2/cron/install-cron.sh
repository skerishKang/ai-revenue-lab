#!/usr/bin/env bash
# Renders the COM2 cron units for one profile. Dry-run by default.
#
# `--apply` copies the scripts into the app root and writes the unit files,
# then runs daemon-reload. It never starts or enables a timer, never edits the
# env file it references, and never touches Cloudflare. Before it overwrites
# anything it saves the current files and units under a dated backup folder and
# writes the command that puts them back.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
profile=staging
schedule=""
purge_schedule=""
render_dir=""
app_root=""
backup_root=""
apply=0
user="padiem-chat"

usage() {
  echo "usage: install-cron.sh [--profile staging|production] --schedule '<OnCalendar>' [--purge-schedule '<OnCalendar>'] [--render-dir DIR] [--app-root DIR] [--backup-root DIR] [--user NAME] [--apply]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) profile=$2; shift 2 ;;
    --schedule) schedule=$2; shift 2 ;;
    --purge-schedule) purge_schedule=$2; shift 2 ;;
    --render-dir) render_dir=$2; shift 2 ;;
    --app-root) app_root=$2; shift 2 ;;
    --backup-root) backup_root=$2; shift 2 ;;
    --user) user=$2; shift 2 ;;
    --dry-run) apply=0; shift ;;
    --apply) apply=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "CRON_INSTALL=REFUSED reason=unknown_argument arg=$1" >&2; exit 2 ;;
  esac
done

conf="$here/profiles/$profile.conf"
if [[ ! -f "$conf" ]]; then
  echo "CRON_INSTALL=REFUSED reason=profile_missing profile=$profile" >&2
  exit 2
fi

# shellcheck disable=SC1090
PROFILE=""; UNIT_NAME=""; PURGE_UNIT_NAME=""; APP_ROOT=""; DATA_ROOT=""; ENV_FILE=""; SERVICE_USER=""; QUEUE_ORIGIN=""; START_TIMEOUT=""; CRON_SCHEDULE=""; PURGE_CRON_SCHEDULE=""
source "$conf"

[[ -n "$schedule" ]] || schedule=$CRON_SCHEDULE
if [[ -z "$schedule" ]]; then
  echo "CRON_INSTALL=REFUSED reason=CRON_SCHEDULE_REQUIRED profile=$profile" >&2
  echo "CRON_INSTALL_HINT=pass the tick period explicitly; the production profile defaults to every minute and the staging period is dashboard-owned" >&2
  exit 2
fi
# The expired-row purge keeps its own period: it is already running on the host
# and a reinstall of the tick must never move its window.
[[ -n "$purge_schedule" ]] || purge_schedule=${PURGE_CRON_SCHEDULE:-}
[[ -n "$purge_schedule" ]] || purge_schedule=$schedule

app_root=${app_root:-$APP_ROOT}
user=${user:-$SERVICE_USER}
render_dir=${render_dir:-/etc/systemd/system}
backup_root=${backup_root:-/var/backups/padiem-chat-cron}

render() {
  local template=$1 destination=$2 calendar=$3
  sed \
    -e "s|@PROFILE@|$PROFILE|g" \
    -e "s|@PURGE_UNIT_NAME@|$PURGE_UNIT_NAME|g" \
    -e "s|@UNIT_NAME@|$UNIT_NAME|g" \
    -e "s|@APP_ROOT@|$app_root|g" \
    -e "s|@DATA_ROOT@|$DATA_ROOT|g" \
    -e "s|@ENV_FILE@|$ENV_FILE|g" \
    -e "s|@SERVICE_USER@|$user|g" \
    -e "s|@QUEUE_ORIGIN@|$QUEUE_ORIGIN|g" \
    -e "s|@START_TIMEOUT@|$START_TIMEOUT|g" \
    -e "s|@CRON_SCHEDULE@|$calendar|g" \
    "$template" > "$destination"
}

# A running purge timer whose period would change is refused before any write:
# the operator decides a period change, an installer never makes one.
purge_timer="$render_dir/$PURGE_UNIT_NAME.timer"
if [[ -f "$purge_timer" ]]; then
  installed_purge=$(sed -n 's/^OnCalendar=//p' "$purge_timer" | head -n 1 || true)
  if [[ -n "$installed_purge" && "$installed_purge" != "$purge_schedule" ]]; then
    echo "CRON_INSTALL=REFUSED reason=PURGE_SCHEDULE_WOULD_CHANGE unit=$PURGE_UNIT_NAME.timer installed=$installed_purge requested=$purge_schedule" >&2
    exit 2
  fi
fi

echo "CRON_INSTALL_PROFILE=$PROFILE"
echo "CRON_INSTALL_UNIT=$UNIT_NAME"
echo "CRON_INSTALL_PURGE_UNIT=$PURGE_UNIT_NAME"
echo "CRON_INSTALL_SCHEDULE=$schedule"
echo "CRON_INSTALL_PURGE_SCHEDULE=$purge_schedule"
echo "CRON_INSTALL_APP_ROOT=$app_root"
echo "CRON_INSTALL_DATA_ROOT=$DATA_ROOT"
echo "CRON_INSTALL_ENV_FILE=$ENV_FILE"
echo "CRON_INSTALL_QUEUE_ORIGIN=$QUEUE_ORIGIN"
echo "CLOUDFLARE_CHANGE=NO"
echo "ENV_FILE_EDIT=NO"

if [[ $apply -eq 0 ]]; then
  echo "CRON_INSTALL=DRY_RUN render_dir=$render_dir"
  echo "START_SERVICE=NO"
  echo "ENABLE_SERVICE=NO"
  echo "UNIT_SERVICE=$render_dir/$UNIT_NAME.service"
  echo "UNIT_TIMER=$render_dir/$UNIT_NAME.timer"
  exit 0
fi

# Targets this install overwrites. Everything is saved first, with the command
# that puts it back; a target that does not exist yet is recorded for removal.
unit_service="$render_dir/$UNIT_NAME.service"
unit_timer="$render_dir/$UNIT_NAME.timer"
purge_service="$render_dir/$PURGE_UNIT_NAME.service"
purge_timer="$render_dir/$PURGE_UNIT_NAME.timer"
targets=(
  "$unit_service" "$unit_timer" "$purge_service" "$purge_timer"
  "$app_root/run-cron.sh" "$app_root/run-expired-purge.sh" "$app_root/status-cron.sh"
  "$app_root/check_config_cron.py" "$app_root/README-cron.md"
)

stamp=$(date -u +%Y%m%dT%H%M%SZ)
backup_dir="$backup_root/${stamp}-${PROFILE}-$$"
if ! mkdir -p "$backup_dir/files"; then
  echo "CRON_INSTALL=REFUSED reason=BACKUP_UNWRITABLE dir=$backup_root" >&2
  exit 2
fi
manifest="$backup_dir/manifest.tsv"
: > "$manifest"
index=0
for target in "${targets[@]}"; do
  index=$((index + 1))
  if [[ -e "$target" ]]; then
    saved="files/${index}-$(basename "$target")"
    cp -p -- "$target" "$backup_dir/$saved"
    mode=$(stat -c '%a' "$target" 2>/dev/null || echo 644)
    printf 'RESTORE\t%s\t%s\t%s\n' "$target" "$saved" "$mode" >> "$manifest"
  else
    printf 'REMOVE\t%s\t-\t-\n' "$target" >> "$manifest"
  fi
done
cat > "$backup_dir/restore.sh" <<'RESTORE'
#!/usr/bin/env bash
# Puts back the files and units saved by install-cron.sh. Stop the timer first
# if it was started after the install: this script only restores files and
# reloads unit definitions.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
while IFS=$'\t' read -r action target saved mode; do
  case "$action" in
    RESTORE)
      mkdir -p "$(dirname "$target")"
      cp -p -- "$here/$saved" "$target"
      [[ "$mode" == "-" ]] || chmod "$mode" "$target" 2>/dev/null || true
      ;;
    REMOVE)
      rm -f -- "$target"
      ;;
  esac
done < "$here/manifest.tsv"
if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload || true
fi
echo "CRON_ROLLBACK=DONE backup=$here"
RESTORE
chmod 0755 "$backup_dir/restore.sh"
echo "CRON_BACKUP_DIR=$backup_dir"
echo "CRON_ROLLBACK_SCRIPT=$backup_dir/restore.sh"
echo "CRON_ROLLBACK_COMMAND=sudo bash $backup_dir/restore.sh"

mkdir -p "$render_dir" "$app_root"
install -m 0755 "$here/run-cron.sh" "$app_root/run-cron.sh"
install -m 0755 "$here/run-expired-purge.sh" "$app_root/run-expired-purge.sh"
install -m 0755 "$here/status-cron.sh" "$app_root/status-cron.sh"
install -m 0644 "$here/check_config_cron.py" "$app_root/check_config_cron.py"
install -m 0644 "$here/README.md" "$app_root/README-cron.md"
render "$here/padiem-chat-cron.service.template" "$unit_service" "$schedule"
render "$here/padiem-chat-cron.timer.template" "$unit_timer" "$schedule"
chmod 0644 "$unit_service" "$unit_timer"
# The expired-row purge has no Cloudflare side; its unit name comes from the
# profile's own PURGE_UNIT_NAME and it keeps its own period.
render "$here/padiem-chat-expired-purge.service.template" "$purge_service" "$purge_schedule"
render "$here/padiem-chat-expired-purge.timer.template" "$purge_timer" "$purge_schedule"
chmod 0644 "$purge_service" "$purge_timer"

if [[ "$render_dir" == "/etc/systemd/system" ]] && command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload
  echo "DAEMON_RELOAD=YES"
else
  echo "DAEMON_RELOAD=NO reason=render_dir_not_systemd"
fi

echo "CRON_INSTALL=APPLIED"
echo "START_SERVICE=NO"
echo "ENABLE_SERVICE=NO"
echo "UNIT_SERVICE=$unit_service"
echo "UNIT_TIMER=$unit_timer"
