#!/usr/bin/env bash
# Puts health.sh in place and keeps the script it replaces as health.sh.bak.
# DRY-RUN by default. It never starts, stops, enables or restarts a unit: the timer
# already on the host picks the new script up on its next minute.
#
# A unit file already on the host is never overwritten. When it differs from the one here
# that is reported, and the operator decides.
set -euo pipefail
umask 022
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
apply=0
while (($#)); do
  case "$1" in
    --apply) apply=1; shift ;;
    --dry-run) apply=0; shift ;;
    *) echo 'MESH_HEALTH_INSTALL=INVALID_ARGUMENT' >&2; exit 2 ;;
  esac
done
script=/opt/padiem/bin/health.sh
units_dir=/etc/systemd/system
units=(padiem-mesh-health.service padiem-mesh-health.timer)
fail() { echo "MESH_HEALTH_INSTALL=$1" >&2; exit 1; }

script_state=REPLACE
[[ -e $script ]] || script_state=NEW
if cmp -s -- "$here/health.sh" "$script"; then script_state=SAME; fi
missing=()
if (( apply )); then
  echo 'MESH_HEALTH_INSTALL=APPLY'
else
  echo 'MESH_HEALTH_INSTALL=DRY_RUN'
fi
echo "SCRIPT=$script STATE=$script_state"
for unit in "${units[@]}"; do
  if [[ ! -e $units_dir/$unit ]]; then
    state=NEW
    missing+=("$unit")
  elif cmp -s -- "$here/$unit" "$units_dir/$unit"; then state=SAME
  else state=KEPT_DIFFERS
  fi
  echo "UNIT=$unit STATE=$state"
done
for command in curl ss ps; do
  command -v "$command" >/dev/null || echo "COMMAND_MISSING=$command"
done
printf '%s\n' 'START_SERVICE=NO' 'RESTART_SERVICE=NO' 'ENABLE_SERVICE=NO'
(( apply )) || exit 0

[[ ${EUID} -eq 0 ]] || fail ROOT_REQUIRED
for command in curl ss ps; do
  command -v "$command" >/dev/null || fail COMMAND_MISSING
done
bash -n "$here/health.sh" || fail SCRIPT_INVALID
if [[ $script_state != SAME ]]; then
  install -d -m 0755 "$(dirname -- "$script")"
  if [[ -e $script ]]; then
    # The first .bak is the script from before this kit. A later run never replaces it.
    backup=$script.bak
    [[ ! -e $backup ]] || backup=$script.bak.$(date -u +%Y%m%dT%H%M%SZ)
    cp -p -- "$script" "$backup"
    echo "BACKUP=$backup"
  fi
  # Written beside it and renamed: the timer never starts half a script.
  install -m 0755 "$here/health.sh" "$script.new"
  mv -f -- "$script.new" "$script"
fi
for unit in "${missing[@]}"; do
  install -m 0644 "$here/$unit" "$units_dir/$unit"
done
if (( ${#missing[@]} )); then systemctl daemon-reload; fi
echo 'MESH_HEALTH_INSTALL=PASS'
