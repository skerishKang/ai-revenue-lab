#!/usr/bin/env bash
# #9422: render and (only with explicit confirmation) place the staged failover units.
#
# Default mode is --check: it validates the inputs, prints the plan and a diff
# against any unit that already exists, and writes NOTHING. It never runs
# systemctl, never enables or starts a unit and never overwrites an existing
# file. Starting anything is a separately approved step printed at the end.
#
#   install_failover_units.sh [--check | --stage OUTDIR | --apply]
#       --release-root DIR  --env-dir DIR  --log-dir DIR  --user NAME
#       [--group NAME] [--unit-dir DIR] [--units failover|executor|both]
#
# --apply additionally needs PADIEM_FAILOVER_INSTALL_CONFIRM=I-HAVE-APPROVAL.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mode=check
stage_dir=""
release_root="" env_dir="" log_dir="" user="" group="" unit_dir="/etc/systemd/system"
units=failover

die() { echo "install_failover_units: $*" >&2; exit "${2:-2}"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --check) mode=check ;;
    --stage) mode=stage; stage_dir="${2:-}"; shift ;;
    --apply) mode=apply ;;
    --release-root) release_root="${2:-}"; shift ;;
    --env-dir) env_dir="${2:-}"; shift ;;
    --log-dir) log_dir="${2:-}"; shift ;;
    --user) user="${2:-}"; shift ;;
    --group) group="${2:-}"; shift ;;
    --unit-dir) unit_dir="${2:-}"; shift ;;
    --units) units="${2:-}"; shift ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done

abs_path() { [[ "$1" =~ ^/[A-Za-z0-9._/-]+$ ]] && [[ "$1" != *..* ]]; }
name_ok() { [[ "$1" =~ ^[a-z_][a-z0-9_-]*$ ]]; }

for pair in "release-root:$release_root" "env-dir:$env_dir" "log-dir:$log_dir" "unit-dir:$unit_dir"; do
  abs_path "${pair#*:}" || die "--${pair%%:*} must be an absolute path of plain characters"
done
name_ok "$user" || die "--user is required and must be a plain account name"
group="${group:-$user}"
name_ok "$group" || die "--group must be a plain group name"
case "$units" in
  failover) files="padiem-mesh-failover.service padiem-mesh-failover.timer" ;;
  executor) files="padiem-oracle-mesh-executor.service" ;;
  both) files="padiem-mesh-failover.service padiem-mesh-failover.timer padiem-oracle-mesh-executor.service" ;;
  *) die "--units must be failover, executor or both" ;;
esac
if [ "$mode" = stage ]; then
  abs_path "$stage_dir" || die "--stage needs an absolute output directory"
fi

src="$release_root/repo/apps/korean-ai-code-agent/src"
pythonpath="$src:$release_root/repo/packages/padiem-ai-core:$release_root/repo/packages/padiem-control-plane"

render() {
  sed -e "s|@SERVICE_USER@|$user|g" -e "s|@SERVICE_GROUP@|$group|g" \
      -e "s|@RELEASE_SRC@|$src|g" -e "s|@PYTHONPATH@|$pythonpath|g" \
      -e "s|@ENV_DIR@|$env_dir|g" -e "s|@LOG_DIR@|$log_dir|g" \
      -e "s|@VENV_PYTHON@|$release_root/venv/bin/python|g" "$here/$1"
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
for file in $files; do
  render "$file" > "$work/$file"
  if grep -Eq '@[A-Z_]+@' "$work/$file"; then die "unresolved placeholder in $file"; fi
done

case "$mode" in
  check)
    for file in $files; do
      if [ -e "$unit_dir/$file" ]; then
        echo "EXISTS  $file (an install would refuse to overwrite it); difference follows"
        diff -u "$unit_dir/$file" "$work/$file" || true
      else
        echo "NEW     $file"
      fi
    done
    echo "CHECK_ONLY: nothing was written"
    ;;
  stage)
    mkdir -p "$stage_dir"
    for file in $files; do
      [ ! -e "$stage_dir/$file" ] || die "$stage_dir/$file already exists" 3
      install -m 0644 "$work/$file" "$stage_dir/$file"
    done
    echo "STAGED: $files"
    ;;
  apply)
    [ "${PADIEM_FAILOVER_INSTALL_CONFIRM:-}" = "I-HAVE-APPROVAL" ] \
      || die "--apply needs PADIEM_FAILOVER_INSTALL_CONFIRM=I-HAVE-APPROVAL" 4
    for file in $files; do
      [ ! -e "$unit_dir/$file" ] || die "$unit_dir/$file already exists; it is never overwritten" 3
    done
    for file in $files; do
      install -m 0644 "$work/$file" "$unit_dir/$file"
    done
    echo "PLACED: $files"
    echo "NOT DONE (each needs its own approval): daemon-reload, enable, start."
    ;;
esac
