#!/usr/bin/env bash
# #9942 step 2: apply the four PC_USER_HELPER_* values to the Chat .env.
#
#   bash helper_env_apply.sh <INSTALL_URL> <SHA256> <PARSER_SHA256> <MANIFEST_SHA256>
#   bash helper_env_apply.sh <INSTALL_URL> <SHA256> <PARSER_SHA256> <MANIFEST_SHA256> --apply
#
# The default is a dry run: it prints the current and new value of each key
# and changes nothing. With --apply it takes the shared COM2 deploy lock the
# same way deploy_from_main.sh does, backs the .env up to
# <env>.bak-helper-<UTC timestamp>, replaces only the four keys, restarts the
# Chat service, and checks /health. A failed restart or health check restores
# the backup, restarts again, and exits nonzero. The values are a public URL
# and SHA-256 digests, so printing them is safe; no other .env line is read
# into output or changed.
#
# Configuration (environment; defaults mirror deploy_from_main.sh):
#   PADIEM_COM2_CHAT_ENV_FILE     Chat .env (default /opt/padiem/chat-com2/.env)
#   PADIEM_COM2_DEPLOY_LOCK       shared deploy lock (default /run/lock/padiem-com2-deploy.lock)
#   PADIEM_COM2_DEPLOY_LOCK_WAIT  seconds to wait for the lock (default 900)
#   PADIEM_COM2_SYSTEMCTL         systemctl wrapper (default systemctl)
#   PADIEM_COM2_CHAT_HEALTH_URL   loopback health URL (default http://127.0.0.1:8798/health)
#   PADIEM_HELPER_ENV_CHAT_UNIT / _HEALTH_ATTEMPTS / _HEALTH_INTERVAL / _CURL / _ALLOW_NONROOT
set -euo pipefail
umask 077

install_url=${1:-}
helper_sha=${2:-}
parser_sha=${3:-}
manifest_sha=${4:-}
mode=${5:-}
case $mode in
  ''|--dry-run) apply=0 ;;
  --apply) apply=1 ;;
  *) printf 'HELPER_ENV_REASON=INVALID_ARGUMENT\n' >&2; exit 2 ;;
esac
[[ -n $install_url && -n $helper_sha && -n $parser_sha && -n $manifest_sha ]] \
  || { printf 'HELPER_ENV_REASON=INVALID_ARGUMENT\n' >&2; exit 2; }
helper_sha=$(printf '%s' "$helper_sha" | tr 'A-F' 'a-f')
parser_sha=$(printf '%s' "$parser_sha" | tr 'A-F' 'a-f')
manifest_sha=$(printf '%s' "$manifest_sha" | tr 'A-F' 'a-f')
for digest in "$helper_sha" "$parser_sha" "$manifest_sha"; do
  [[ $digest =~ ^[0-9a-f]{64}$ ]] \
    || { printf 'HELPER_ENV_REASON=INVALID_ARGUMENT\n' >&2; exit 2; }
done
case $install_url in
  *\"*|*\'*|*[[:space:]]*) printf 'HELPER_ENV_REASON=INVALID_ARGUMENT\n' >&2; exit 2 ;;
esac
case $install_url in
  https://*|http://*) ;;
  *) printf 'HELPER_ENV_REASON=INVALID_ARGUMENT\n' >&2; exit 2 ;;
esac

chat_root=${PADIEM_COM2_CHAT_ROOT:-/opt/padiem/chat-com2}
env_file=${PADIEM_COM2_CHAT_ENV_FILE:-$chat_root/.env}
lock_path=${PADIEM_COM2_DEPLOY_LOCK:-/run/lock/padiem-com2-deploy.lock}
lock_wait=${PADIEM_COM2_DEPLOY_LOCK_WAIT:-900}
[[ $lock_wait =~ ^[0-9]+$ ]] || lock_wait=900
systemctl_bin=${PADIEM_COM2_SYSTEMCTL:-systemctl}
chat_unit=${PADIEM_HELPER_ENV_CHAT_UNIT:-padiem-chat-com2.service}
health_url=${PADIEM_COM2_CHAT_HEALTH_URL:-http://127.0.0.1:8798/health}
health_attempts=${PADIEM_HELPER_ENV_HEALTH_ATTEMPTS:-60}
health_interval=${PADIEM_HELPER_ENV_HEALTH_INTERVAL:-1}
curl_bin=${PADIEM_HELPER_ENV_CURL:-curl}

fail() { printf 'HELPER_ENV_REASON=%s\n' "$1" >&2; exit "${2:-2}"; }
say() { printf 'HELPER_ENV_%s\n' "$*"; }

[[ -f $env_file ]] || fail ENV_FILE_MISSING
command -v flock >/dev/null 2>&1 || fail FLOCK_MISSING

# Same shared lock as deploy_from_main.sh acquire_deploy_lock: fd 9 on the
# lock file, bounded wait, held for the whole run.
exec 9>>"$lock_path" || fail DEPLOY_LOCK_UNWRITABLE
if ! flock -w "$lock_wait" 9; then
  say "LOCK=timeout PATH=$lock_path"
  fail DEPLOY_LOCK_TIMEOUT
fi
say "LOCK=ACQUIRED PATH=$lock_path"

keys=(PC_USER_HELPER_INSTALL_URL PC_USER_HELPER_SHA256
      PC_USER_HELPER_PARSER_SHA256 PC_USER_HELPER_MANIFEST_SHA256)
values=("$install_url" "$helper_sha" "$parser_sha" "$manifest_sha")

current_of() {
  local value
  value=$(sed -n "s/^$1=//p" -- "$env_file" | head -n 1 || true)
  printf '%s' "$value"
}

for i in 0 1 2 3; do
  printf 'HELPER_ENV_KEY=%s CURRENT=%s NEW=%s\n' \
    "${keys[$i]}" "$(current_of "${keys[$i]}")" "${values[$i]}"
done

if (( ! apply )); then
  say 'MODE=DRY_RUN'
  exit 0
fi

if [[ ${PADIEM_HELPER_ENV_ALLOW_NONROOT:-0} != 1 && ${EUID} -ne 0 ]]; then
  fail ROOT_REQUIRED
fi

ts=$(date -u +%Y%m%dT%H%M%S)
backup="$env_file.bak-helper-$ts"
cp -p -- "$env_file" "$backup" || fail BACKUP_FAILED

rollback() {
  local reason=$1
  cp -p -- "$backup" "$env_file" || true
  "$systemctl_bin" restart "$chat_unit" >/dev/null 2>&1 || true
  say "ROLLBACK=YES REASON=$reason BACKUP=$backup"
  exit 1
}

tmp_file=$(mktemp "$(dirname -- "$env_file")/.env.helper.XXXXXX") || fail TEMPFILE_FAILED
trap 'rm -f -- "$tmp_file"' EXIT
seen=' '
while IFS= read -r line || [[ -n $line ]]; do
  replaced=0
  for i in 0 1 2 3; do
    case $line in
      "${keys[$i]}="*)
        printf '%s=%s\n' "${keys[$i]}" "${values[$i]}" >> "$tmp_file"
        seen+="${keys[$i]} "
        replaced=1
        ;;
    esac
  done
  (( replaced )) || printf '%s\n' "$line" >> "$tmp_file"
done < "$env_file"
for i in 0 1 2 3; do
  case $seen in
    *" ${keys[$i]} "*) ;;
    *) printf '%s=%s\n' "${keys[$i]}" "${values[$i]}" >> "$tmp_file" ;;
  esac
done
cat -- "$tmp_file" > "$env_file" || rollback WRITE_FAILED
rm -f -- "$tmp_file"
trap - EXIT

"$systemctl_bin" restart "$chat_unit" || rollback RESTART_FAILED

healthy=0
for ((attempt = 1; attempt <= health_attempts; attempt++)); do
  if "$curl_bin" -fsS --max-time 5 -- "$health_url" >/dev/null 2>&1; then
    healthy=1
    break
  fi
  if (( attempt < health_attempts )); then sleep "$health_interval"; fi
done
(( healthy )) || rollback HEALTH_FAILED

say "APPLIED=YES BACKUP=$backup"
exit 0
