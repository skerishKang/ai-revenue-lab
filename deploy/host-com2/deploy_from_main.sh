#!/usr/bin/env bash
# Standard COM2 deployment after the 2026-10-31 cutover: merging to main no
# longer reaches the host by itself.
#
#   bash deploy_from_main.sh <main-sha>             plan only (the default)
#   bash deploy_from_main.sh <main-sha> --apply     move, reinstall, restart, health
#   bash deploy_from_main.sh <main-sha> --stage-only  mirror + permission checks only
#
# The services read their code as their own user, and over the 9p (D:) mount a
# file can stay unreadable there no matter what chmod says — the Windows ACL
# decides. So nothing is installed from the checkout: the target tree is first
# mirrored onto Linux storage, made world-readable, and only then does a single
# service get touched. Each mirror, release and rollback snapshot must report
# zero files the service user cannot read, or the run stops before that point.
#
# The production checkout is an operator setting, never a shared folder. The
# script refuses a SHA that is not part of origin/main history, a checkout that is the staging
# checkout, a dirty tracked tree, a Chat database it cannot read, and a new
  # but an --apply run backs the Chat database up and applies it first.
#
# It never edits .env or any secret, never touches Cloudflare, the tunnel or the
# Windows 18731 release, and never enables a unit.
#
# Configuration (environment; every path is the operator's, none is guessed):
#   PADIEM_COM2_OPS_CHECKOUT     production checkout (required)
#   PADIEM_COM2_STAGING_CHECKOUT staging checkout to stay apart (default below)
#   PADIEM_COM2_STATE_DIR        private execution state (default below)
#   PADIEM_COM2_DEPLOY_LOCK      shared COM2 deploy lock (default
#                                /run/lock/padiem-com2-deploy.lock; every COM2
#                                auto-deploy takes this same file — see the
#                                "동시 실행" section of this folder's README)
#   PADIEM_COM2_DEPLOY_LOCK_WAIT seconds to wait for that lock (default 900);
#                                on timeout the run stops with LOCK=timeout
#   PADIEM_COM2_PREVIOUS_DIR     root-owned, service-readable rollback worktrees
#   PADIEM_COM2_COPY_PRUNE       after a successful apply, old per-release copies (#9696):
#                                1 or on (default) removes them; dry-run only reports what
#                                would go and deletes nothing; 0 or off disables it. Any
#                                other value is treated as dry-run
#   PADIEM_COM2_KEEP_SOURCE_COPIES    newest source mirrors and executor releases kept (20)
#   PADIEM_COM2_KEEP_PREVIOUS_COPIES  newest rollback worktrees kept (5)
#   PADIEM_COM2_DEPLOY_BASE      the deploy work folder retention must stay inside
#                                (default: the parent of PADIEM_COM2_PREVIOUS_DIR)
#   PADIEM_COM2_SOURCE_DIR       Linux-side staging mirror the services install from
#   PADIEM_COM2_READ_CHECK_USER  user the readability checks run as (default padiem-chat)
#   PADIEM_COM2_CHAT_HEALTH_ATTEMPTS / PADIEM_COM2_CHAT_HEALTH_INTERVAL
#   PADIEM_COM2_CHAT_HEALTH_TIMEOUT
#   PADIEM_COM2_CHAT_DB          Chat SQLite file holding the migration ledger
#   PADIEM_COM2_CHAT_DB_USER     owner the Chat migration backup and apply run as (default padiem-chat)
#   PADIEM_COM2_P01_APP          P01 install root (#6442 releases/rollback)
#   PADIEM_COM2_B14_APP          B14 app tree (a link into the mirror)
#   PADIEM_COM2_CHAT_APP         Chat app tree (a link into the mirror)
#   PADIEM_COM2_MESH_QUEUE_APP   the PC queue install root (its code also from the mirror)
#   PADIEM_COM2_MESH_QUEUE_USER  the account that owns that root
#   PADIEM_COM2_QUEUE_UNIT_DIR   where the queue units are installed (/etc/systemd/system)
#   PADIEM_COM2_EXECUTOR_UNIT_DIR  where the executor's unit is installed (/etc/systemd/system)
#   PADIEM_COM2_EXECUTOR_UNIT_SYNC 1 copies a differing executor unit; default 0
#                                reports EXECUTOR_UNIT_DRIFT and changes nothing
#   PADIEM_COM2_INSTALLED_ROOT  prefix for the sidecar drift report's installed paths
#                                (empty on the host; the offline test points it at a temp dir)
#   PADIEM_COM2_HEALTH_TIMEOUT / PADIEM_COM2_HEALTH_INTERVAL
#                                how long a start or a rollback may take to become
#                                healthy (240s, 2s)
#   PADIEM_COM2_UNIT_WAIT_TIMEOUT / PADIEM_COM2_PORT_WAIT_TIMEOUT
#                                how long systemctl is-active and the port bind may
#                                take before the health contract is even probed (30s, 240s)
#   PADIEM_COM2_STOP_WAIT_TIMEOUT  how long the previous process may take to release
#                                MainPID 0 and its port (30s)
#   PADIEM_COM2_WAIT_POLL_INTERVAL  poll gap inside every wait stage (1s)
#   PADIEM_COM2_SS               ss wrapper
#   PADIEM_COM2_CHAT_PORT / PADIEM_COM2_P01_PORT / PADIEM_COM2_B14_PORT
#                                the loopback ports the ladders watch (8798/8811/8789)
#   PADIEM_COM2_SYSTEMCTL        systemctl wrapper
#   PADIEM_COM2_LOGGER           logger wrapper for the one-line RESTART_TIMING journal record
#                                (#9705); a missing or failing logger changes no result
#   PADIEM_COM2_PYTHON           python3
#   PADIEM_COM2_GIT              git
#   PADIEM_COM2_MESH_MAINTENANCE_COMMAND  executable forwarding the marker commands
#   QA_DEPLOY_USERNAME / QA_DEPLOY_PASSWORD  existing QA account
#                                (also auto-loaded from the root-only
#                                /etc/padiem/qa-smoke.env below)
#   PADIEM_COM2_CHAT_VENV_PYTHON  the chat service's own venv interpreter
#                                (default /opt/padiem/chat-com2/venv/bin/python)
#   PADIEM_COM2_AI_CHECK_BASE_URL  target Chat origin (default https://chat.padiem.net)
#   COM2_CHAT_HEALTH_URL / COM2_P01_HEALTH_URL / COM2_B14_HEALTH_URL
set -euo pipefail
umask 077
# Root-run import checks must not leave __pycache__ in the staged tree; the
# service user cannot read a root-owned bytecode directory.
export PYTHONDONTWRITEBYTECODE=1

# The QA smoke account (provision_qa_smoke_account.ps1 writes it root-only
# 0600) reaches this systemd-run script only through the environment, so one
# source line connects the file to the AI answer gate's QA_DEPLOY_* pair.
qa_smoke_env=${PADIEM_COM2_QA_SMOKE_ENV:-/etc/padiem/qa-smoke.env}
if [[ -r $qa_smoke_env ]]; then
  set -a
  # shellcheck disable=SC1090
  . "$qa_smoke_env"
  set +a
fi

ops_checkout=${PADIEM_COM2_OPS_CHECKOUT:-}
staging_checkout=${PADIEM_COM2_STAGING_CHECKOUT:-/mnt/d/work/ai-revenue-lab-staging-chat}
state_dir=${PADIEM_COM2_STATE_DIR:-/var/lib/padiem-com2-deploy}
previous_dir=${PADIEM_COM2_PREVIOUS_DIR:-/opt/padiem/com2-deploy/previous}
# Beside the rollback worktrees by default: the same Linux-side storage, so a
# test run never writes into /opt and a host needs no second knob.
source_stage_dir=${PADIEM_COM2_SOURCE_DIR:-"${previous_dir%/*}/src"}
# Retention (#9696): each deploy leaves one source mirror per SHA and one rollback
# worktree behind, and nothing removed them. After a successful run only the newest
# few of each stay. Never removed: the SHA this run deployed, the one it replaced
# (the rollback source) and any SHA a service link still points into. The helper
# refuses a folder outside deploy_base and never follows a link. Removal is on by
# default (PADIEM_COM2_COPY_PRUNE=1); only an explicit dry-run, or a value this
# script does not know, reports what would go and deletes nothing.
copy_prune=${PADIEM_COM2_COPY_PRUNE:-1}
keep_source_copies=${PADIEM_COM2_KEEP_SOURCE_COPIES:-20}  # tier-limit-keep: 4 디스크 보호: 배포마다 쌓이는 SHA별 소스 사본의 보관 개수, 환경변수로 바꾸거나 끈다
keep_previous_copies=${PADIEM_COM2_KEEP_PREVIOUS_COPIES:-5}  # tier-limit-keep: 4 디스크 보호: 롤백용 이전 버전 보관 개수, 직전 한 개가 롤백 대상이고 나머지는 여유분
deploy_base=${PADIEM_COM2_DEPLOY_BASE:-${previous_dir%/*}}
read_check_user=${PADIEM_COM2_READ_CHECK_USER:-padiem-chat}
staged=''
stage_only=0
# A service that has not finished binding its loopback port is not an unhealthy
# service. One probe used to be enough to call a rollback, so every service except
# Chat (which already had its own patience) retries until this deadline. 11-02:
# the deadline is the whole readiness budget now, and Chat walks the same ladder
# instead of carrying separate attempt caps.
# 11-06: the same shape of the 11-02 B14 case, measured on Chat. Under the
# staging copy and a neighbouring restart, a cold import took 56 s while the
# port was still unbound; a 30 s wait rolled a good release back, and the
# rollback release then bound in 5 s. A start that has not bound is not an
# unhealthy release, so both remaining readiness deadlines default to 240 s.
# An explicit value always wins.
health_timeout=${PADIEM_COM2_HEALTH_TIMEOUT:-240}
health_interval=${PADIEM_COM2_HEALTH_INTERVAL:-2}
# 11-02 B14: the release was fine, but the probe ran while the unit was still
# activating and the port did not exist yet, so a good tree rolled itself back.
# Each readiness stage therefore has its own bound, and the previous process
# must be provably gone before the new one starts.
unit_wait_timeout=${PADIEM_COM2_UNIT_WAIT_TIMEOUT:-30}
port_wait_timeout=${PADIEM_COM2_PORT_WAIT_TIMEOUT:-240}
stop_wait_timeout=${PADIEM_COM2_STOP_WAIT_TIMEOUT:-30}
wait_poll_interval=${PADIEM_COM2_WAIT_POLL_INTERVAL:-1}
# How long a tick that is already running may finish before the deploy gives up
# before changing anything. Same bound as every other unit wait.
# Empty means: ask the service unit how long it may run (TimeoutStartUSec) and
# fall back to the unit wait value only when that cannot be read.
cron_run_wait_timeout=${PADIEM_COM2_CRON_WAIT_TIMEOUT:-}
ss_bin=${PADIEM_COM2_SS:-ss}
chat_port=${PADIEM_COM2_CHAT_PORT:-8798}
p01_port=${PADIEM_COM2_P01_PORT:-8811}
b14_port=${PADIEM_COM2_B14_PORT:-8789}
chat_db=${PADIEM_COM2_CHAT_DB:-/mnt/d/padiem/chat-com2/chat.sqlite3}
chat_db_user=${PADIEM_COM2_CHAT_DB_USER:-padiem-chat}
p01_root=${PADIEM_COM2_P01_APP:-/opt/padiem/p01}
b14_app=${PADIEM_COM2_B14_APP:-/opt/padiem/b14/app}
chat_app=${PADIEM_COM2_CHAT_APP:-/opt/padiem/chat-com2/app}
queue_root=${PADIEM_COM2_MESH_QUEUE_APP:-/opt/padiem/mesh-queue}
queue_account=${PADIEM_COM2_MESH_QUEUE_USER:-padiem-mesh}
queue_unit_dir=${PADIEM_COM2_QUEUE_UNIT_DIR:-/etc/systemd/system}
# The Oracle mesh executor ran from a hand copy of this repository that no
# deploy updated. Its tree is a commit directory now, with the PYTHONPATH
# path the unit already names pointing at it.
executor_root=${PADIEM_COM2_ORACLE_MESH_ROOT:-/opt/padiem/oracle-mesh}
executor_src=$executor_root/kagent-src
executor_releases=$executor_root/src
executor_unit_dir=${PADIEM_COM2_EXECUTOR_UNIT_DIR:-/etc/systemd/system}
executor_unit_sync=${PADIEM_COM2_EXECUTOR_UNIT_SYNC:-0}
# Every installed path the sidecar drift report reads is absolute on the host.
aux_root=${PADIEM_COM2_INSTALLED_ROOT:-}
systemctl_bin=${PADIEM_COM2_SYSTEMCTL:-systemctl}
journalctl_bin=${PADIEM_COM2_JOURNALCTL:-journalctl}
python_bin=${PADIEM_COM2_PYTHON:-python3}
git_bin=${PADIEM_COM2_GIT:-git}
chat_health_url=${PADIEM_COM2_CHAT_HEALTH_URL:-http://127.0.0.1:8798/health}
p01_health_url=${PADIEM_COM2_P01_HEALTH_URL:-http://127.0.0.1:8811/internal/v1/health}
b14_health_url=${PADIEM_COM2_B14_HEALTH_URL:-http://127.0.0.1:8789/health}
apply=0
ai_check=warn
extended_smoke=0
ai_base_url=${PADIEM_COM2_AI_CHECK_BASE_URL:-https://chat.padiem.net}
chat_venv_python=${PADIEM_COM2_CHAT_VENV_PYTHON:-/opt/padiem/chat-com2/venv/bin/python}
chat_root=${PADIEM_COM2_CHAT_ROOT:-/opt/padiem/chat-com2}
chat_env_file=${PADIEM_COM2_CHAT_ENV_FILE:-$chat_root/.env}
requested=''
resolved=''
old=''

CHAT_UNIT=padiem-chat-com2.service
P01_UNIT=padiem-p01.service
B14_UNIT=padiem-b14.service
QUEUE_UNIT=padiem-mesh-queue.service
EXECUTOR_UNIT=padiem-oracle-mesh-executor.service
# The COM2 scheduled automation timer and its oneshot service. The deploy pauses
# the timer while it changes the host and puts it back only if it was running.
CRON_TIMER_UNIT=padiem-chat-cron-com2.timer
CRON_SERVICE_UNIT=padiem-chat-cron-com2.service

# The files the queue's own installer installs from deploy/ (#6892 follow-up).
# The code mirror excludes them, so they follow the deployed commit through
# sync_queue_installer_files instead of a hand run of install.sh.
QUEUE_INSTALLER_FILES=(
  padiem-mesh-queue.service
  padiem-mesh-queue-health.service
  padiem-mesh-queue-health.timer
  provision_service_secret.sh
)

fail() { printf 'COM2_DEPLOY=STOP\nCOM2_DEPLOY_REASON=%s\n' "$1" >&2; exit "${2:-2}"; }
say() { printf 'COM2_DEPLOY_%s\n' "$*"; }

# #9705: one journal line per service restart, so how long a service was away (stop,
# install, start until ready) is read back from the journal instead of guessed. Whole
# seconds, the same clock the readiness deadlines above use. The record never changes
# a result: the status passes through, and a missing or failing logger is ignored.
# deploy_chat and rollback_chat fill the marks; every other service reports its total only.
#   total           the whole step, including any preparation done beside the running unit
#   prepare         work done BEFORE the stop (only when the step has such a part)
#   down            from the stop until ready: the window the service was away
#   stop            stop command plus waiting for the old process and its port to go
#   install         what runs between the stop and the start (the link switch)
#   start_to_ready  start command until the readiness ladder passes
# A step that also marks these splits two of the parts above (the queue does):
#   check           the readability check inside prepare
#   start, health   start_to_ready: the start command, then the wait for the health answer
restart_prepared_at=''
restart_stopped_at=''
restart_installed_at=''
restart_checked_at=''
restart_started_at=''
logger_bin=${PADIEM_COM2_LOGGER:-logger}
# What a deploy_* function returns when it failed before it touched the running service:
# the loop must not roll back (a rollback stops the unit), and it ends the run as failed.
deploy_untouched_rc=3
timed_restart() {
  local label=$1 began=$SECONDS status=0 ended line down_from
  shift
  restart_prepared_at=''
  restart_stopped_at=''
  restart_installed_at=''
  restart_checked_at=''
  restart_started_at=''
  "$@" || status=$?
  ended=$SECONDS
  line="RESTART_TIMING=$label total=$((ended - began))"
  if [[ -n $restart_stopped_at && -n $restart_installed_at ]]; then
    down_from=$began
    if [[ -n $restart_prepared_at ]]; then
      down_from=$restart_prepared_at
      line+=" prepare=$((restart_prepared_at - began))"
    fi
    line+=" down=$((ended - down_from))"
    line+=" stop=$((restart_stopped_at - down_from))"
    line+=" install=$((restart_installed_at - restart_stopped_at))"
    line+=" start_to_ready=$((ended - restart_installed_at))"
    if [[ -n $restart_checked_at ]]; then line+=" check=$((restart_checked_at - began))"; fi
    if [[ -n $restart_started_at ]]; then
      line+=" start=$((restart_started_at - restart_installed_at)) health=$((ended - restart_started_at))"
    fi
  fi
  line+=" status=$status"
  say_journal "$line"
  return "$status"
}

# One result line on stdout (the deploy unit's journal) and, under the padiem-restart tag,
# in the journal itself, so a run started by hand leaves the record too. A missing or
# failing logger changes no result.
say_journal() {
  say "$1"
  if command -v -- "$logger_bin" >/dev/null 2>&1; then
    "$logger_bin" -t padiem-restart -- "$1" >/dev/null 2>&1 || true
  fi
}

usage() {
  cat >&2 <<'USAGE'
usage: deploy_from_main.sh <main-sha> [--apply] [--dry-run] [--stage-only]
       [--ops-checkout PATH] [--state-dir PATH] [--chat-db PATH] [--ai-check=required|warn] [--smoke]
USAGE
}

parse_args() {
  while (($#)); do
    case "$1" in
      --apply) apply=1; shift ;;
      --dry-run) apply=0; shift ;;
      --smoke) extended_smoke=1; shift ;;
      --stage-only) stage_only=1; shift ;;
      --ai-check=warn) ai_check=warn; shift ;;
      --ai-check=required) ai_check=required; shift ;;
      --ops-checkout) ops_checkout=${2:?path required}; shift 2 ;;
      --state-dir) state_dir=${2:?path required}; shift 2 ;;
      --chat-db) chat_db=${2:?path required}; shift 2 ;;
      -h|--help) usage; exit 0 ;;
      -*) fail INVALID_ARGUMENT ;;
      *)
        [[ -z $requested ]] || fail INVALID_ARGUMENT
        requested=$1; shift
        ;;
    esac
  done
  [[ -n $requested ]] || { usage; exit 2; }
}

# Only one run may read or move the operating checkout at a time. A plan that
# runs while an apply is moving HEAD reads the new commit as PREVIOUS and turns
# the missing diff into a false SKIP (2026-11-07 05:34: another lane's apply had
# already moved the checkout to 80be22ee, so the plan reported chat:SKIP).
# Every mode takes the same exclusive lock. flock releases it even when the
# holder is killed; the directory fallback covers shells without util-linux and
# records the holder PID there.
deploy_lock_dir=''
release_deploy_lock() {
  if [[ -n $deploy_lock_dir ]]; then rm -rf -- "$deploy_lock_dir"; fi
  return 0
}

maintenance_id=''
maintenance_warned=0

send_maintenance() {
  local command=${PADIEM_COM2_MESH_MAINTENANCE_COMMAND:-"$state_dir/mesh-maintenance"}
  # Bound both phases even if the connection has already been established.
  # The command's output can contain connection details, so keep it private.
  if ! timeout --kill-after="$unit_wait_timeout" "$unit_wait_timeout" \
      "$command" "$@" --operation-id "$maintenance_id" 9>&- >/dev/null 2>&1; then
    if (( ! maintenance_warned )); then
      say 'MESH_MAINTENANCE=WARN'
      maintenance_warned=1
    fi
  fi
}

begin_deploy_maintenance() {
  maintenance_id="$resolved-$BASHPID-${EPOCHREALTIME/./}"
  send_maintenance begin max deploy
}

end_deploy_maintenance() {
  [[ -n $maintenance_id ]] || return 0
  # A connection can fail after begin reached the supervisor. Always try end.
  send_maintenance end
  maintenance_id=''
}

# --- no service stays off that was on before the run -------------------------
# The service this run is working on right now, and whether its stop has begun. A run
# that ends in between (a signal, a lost connection, a failed command) takes that one
# service back from the EXIT trap; every other service is up, on the old or new release.
run_service=''
run_touched=0
# 1 for a service that was running when the run began, before anything started it.
declare -A on_before=()

service_unit() {
  case $1 in
    chat) printf '%s' "$CHAT_UNIT" ;;
    p01) printf '%s' "$P01_UNIT" ;;
    b14) printf '%s' "$B14_UNIT" ;;
    queue) printf '%s' "$QUEUE_UNIT" ;;
    executor) printf '%s' "$EXECUTOR_UNIT" ;;
  esac
}

# The code half of a rollback alone, for a rollback that stopped before or inside its
# install. Same sources as the rollback_* functions; nothing here picks another release.
put_last_good_code() {
  local base=${rollback_base[$1]:-} source
  case $1 in
    chat)
      source="$previous_dir/$base"
      [[ -n $base && -d $source/deploy/host-com2/chat ]] || return 1
      bash "$source/deploy/host-com2/chat/install.sh" --switch --source-root "$source" ;;
    p01)
      # The very tree the engine ran before this run. A real directory was replaced
      # by a link, so its old path no longer names it.
      [[ -n $p01_live_before && -d $p01_live_before ]] || return 1
      [[ $(readlink -f -- "$p01_live_before") == "$p01_live_before" ]] || return 1
      if p01_app_unchanged; then return 0; fi
      link_p01_app "$p01_live_before" ;;
    b14)
      source=$(b14_rollback_source) || return 1
      link_b14_app "$source" ;;
    queue)
      source=$(queue_rollback_source) || return 1
      stage_queue_code "$source" "${source%/apps/padiem-mesh-queue}" || return 1
      restore_queue_installer_files "$resolved" ;;
    executor)
      source=$(executor_rollback_source) || return 1
      link_executor_source "$source" || return 1
      restore_executor_unit_file "$resolved" ;;
  esac
}

# $1 a service whose rollback failed. When that left it stopped, put the last good code
# in place and start it, once. Without that code it starts on what its link holds, as
# the B14 and queue rollbacks already do. The step stays ROLLBACK_FAILED either way.
start_stopped_service() {
  local service=$1 unit
  unit=$(service_unit "$service")
  (( ${on_before[$service]:-0} )) || return 0
  if unit_running_or_restarting "$unit"; then return 0; fi
  # Never a second process beside one that has not gone yet: one more bounded wait.
  wait_main_pid_gone "${service^^}_LAST_TRY" "$unit" || return 0
  if put_last_good_code "$service"; then
    say "LAST_GOOD_CODE=$service"
  else
    say "LAST_GOOD_CODE_FAILED=$service"
  fi
  if "$systemctl_bin" start "$unit"; then
    wait_for_health "${service^^}_LAST_TRY" running_service_healthy "$service" || true
  fi
  return 0
}

# One line per service of this run: what is up and what is not when it ends badly.
report_services_up() {
  local service release
  for service in b14 p01 chat queue executor; do
    [[ -n ${on_before[$service]:-} ]] || continue
    release=$(running_release "$service")
    if [[ $service == p01 ]]; then release=$(readlink -f -- "$p01_root/app" 2>/dev/null || true); fi
    release="release=${release:-UNKNOWN}"
    if (( ! on_before[$service] )) && ! unit_active "$(service_unit "$service")"; then
      say_journal "SERVICE_OFF=$service reason=OFF_BEFORE_THIS_RUN"
    elif ! unit_active "$(service_unit "$service")"; then
      say_journal "SERVICE_DOWN=$service $release"
    elif running_service_healthy "$service" >/dev/null 2>&1; then
      say_journal "SERVICE_UP=$service $release"
    else
      say_journal "SERVICE_UP=$service $release health=FAIL"
    fi
  done
}

# From the EXIT trap only, so once per run.
recover_cut_off_service() {
  local service=$run_service
  [[ -n $service ]] || return 0
  run_service=''
  (( run_touched )) || return 0
  # The reader of the output may be what went away. The installers stop on a failed
  # write, so everything from here goes to a file instead.
  if ! say "INTERRUPTED=$service" 2>/dev/null; then
    exec >"$state_dir/last-interrupted-run.log" 2>&1 || exec >/dev/null 2>&1
  fi
  if (( ${on_before[$service]:-0} )); then
    if [[ $service == p01 ]]; then find_p01_run_snapshot; fi
    if timed_restart "$service-rollback" "rollback_$service"; then
      record_rolled_back "$service"
      report_rollback done "$service" run_interrupted
    else
      report_rollback failed "$service" run_interrupted
      start_stopped_service "$service"
    fi
  fi
  report_services_up
}

arm_exit_traps() {
  trap cleanup_deploy EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 141' PIPE
  trap 'exit 143' TERM
}

cleanup_deploy() {
  # A second signal, or a failed step, must not end the way back half way.
  trap '' HUP INT PIPE TERM
  set +e
  recover_cut_off_service
  end_deploy_maintenance
  resume_cron_timer
  release_deploy_lock
  rm -f -- "$PADIEM_COM2_DEPLOY_REEXEC_COPY"
}

acquire_deploy_lock() {
  # #9894: one shared lock for every COM2 auto-deploy (this unit and the
  # other service's periodic deploy alike). Wait bounded instead of walking
  # away: the other lane's deploy finishes in minutes, and a second lane
  # that stops at once would either retry-storm or, worse, race the switch.
  # The lock is held from here until the EXIT trap, i.e. across the whole
  # run including any rollback at its end.
  local lock_path=${PADIEM_COM2_DEPLOY_LOCK:-/run/lock/padiem-com2-deploy.lock}
  local wait=${PADIEM_COM2_DEPLOY_LOCK_WAIT:-900}
  [[ $wait =~ ^[0-9]+$ ]] || wait=900
  if command -v flock >/dev/null 2>&1; then
    exec 9>>"$lock_path" || fail DEPLOY_LOCK_UNWRITABLE
    if ! flock -w "$wait" 9; then
      say "LOCK=timeout PATH=$lock_path"
      fail DEPLOY_LOCK_TIMEOUT
    fi
    say "LOCK=ACQUIRED PATH=$lock_path"
    return 0
  fi
  deploy_lock_dir="$lock_path.d"
  local deadline=$((SECONDS + wait)) holder=''
  while ! mkdir -- "$deploy_lock_dir" 2>/dev/null; do
    holder=$(cat -- "$deploy_lock_dir/pid" 2>/dev/null || true)
    if [[ -z $holder ]]; then
      # The holder may be between mkdir and writing its PID; never steal it.
      sleep 0.2
      holder=$(cat -- "$deploy_lock_dir/pid" 2>/dev/null || true)
    fi
    # A killed holder cannot keep the lock forever.
    if [[ -n $holder && $holder =~ ^[0-9]+$ ]] && ! kill -0 -- "$holder" 2>/dev/null; then
      rm -rf -- "$deploy_lock_dir"
      continue
    fi
    if (( SECONDS >= deadline )); then
      say "LOCK=timeout PATH=$lock_path${holder:+ HOLDER=$holder}"
      fail DEPLOY_LOCK_TIMEOUT
    fi
    sleep 0.2
  done
  if ! printf '%s\n' "$$" > "$deploy_lock_dir/pid"; then
    release_deploy_lock
    fail DEPLOY_LOCK_UNWRITABLE
  fi
  say "LOCK=ACQUIRED PATH=$lock_path"
}

# Which release a rollback goes back to.
#
# The checkout moves to the target before any service is switched and stays there when
# the run fails, so its HEAD only says what was tried last. Each service therefore keeps
# its own record, $state_dir/service-releases/<service>:
#   good=     the release this service last answered its health contract on
#   tried=    releases that were on their way in since then and never confirmed
#   pending=  1 until the last wanted release has landed; the next plan selects the
#             service again even when the changed-file list no longer names it
# It is written before the checkout moves, so a run that is killed leaves it behind.
# The record is believed only while the running code agrees with it: the service's link
# has to name `good`, or a release in `tried`.
declare -A release_good=() release_tried=() release_pending=()
declare -A rollback_base=() rollback_from=()
# The releases that were on their way in when this run began, plus its own.
declare -A tried_before=() tried_chain=()

is_release_sha() { [[ $1 =~ ^[0-9a-f]{40}$ ]]; }

load_release_record() {
  local service=$1 file="$state_dir/service-releases/$1" key value word
  release_good[$service]=''
  release_tried[$service]=''
  release_pending[$service]=0
  [[ -f $file && ! -L $file && -r $file ]] || return 0
  while IFS='=' read -r key value; do
    case $key in
      good)
        if is_release_sha "$value" || [[ $value == path:/* ]]; then release_good[$service]=$value; fi ;;
      tried)
        for word in $value; do
          if is_release_sha "$word"; then
            release_tried[$service]+="${release_tried[$service]:+ }$word"
          fi
        done ;;
      pending) if [[ $value == 1 ]]; then release_pending[$service]=1; fi ;;
    esac
  done < "$file"
  return 0
}

# $1 a name under the state directory, $2 the whole content. Replaced in one step: a
# killed run leaves the old file or the new one, never half of either.
write_state_file() {
  local target="$state_dir/$1" temp
  mkdir -p -- "${target%/*}" || return 1
  temp=$(mktemp "${target%/*}/.${target##*/}-XXXXXX") || return 1
  if ! printf '%s\n' "$2" > "$temp" || ! sync -- "$temp" || ! mv -fT -- "$temp" "$target"; then
    rm -f -- "$temp"
    return 1
  fi
}

save_release_record() {
  local service=$1
  write_state_file "service-releases/$service" \
    "good=${release_good[$service]}"$'\n'"tried=${release_tried[$service]}"$'\n'"pending=${release_pending[$service]}" \
    || { say "RELEASE_RECORD=UNWRITABLE service=$service"; return 1; }
}

# What the service's own link points into: a commit, "path:<directory>" for an operator
# copy B14 or the executor was linked back to, or nothing when no release can be named.
running_release() {
  local link suffix='' actual release sha root
  local -a roots=("$source_stage_dir" "$previous_dir")
  case $1 in
    chat) link=$chat_app; suffix=/apps/padiem-chat/app ;;
    b14) link=$b14_app; suffix=/apps/korean-ai-platform ;;
    queue) link=$queue_root/app; suffix=/apps/padiem-chat/app ;;
    executor) link=$executor_src; roots=("$executor_releases") ;;
    *) return 0 ;;
  esac
  [[ -L $link ]] || return 0
  actual=$(readlink -f -- "$link") || return 0
  [[ -d $actual ]] || return 0
  release=${actual%"$suffix"}
  sha=${release##*/}
  if is_release_sha "$sha" && [[ $actual == "$release$suffix" ]]; then
    for root in "${roots[@]}"; do
      root=$(readlink -f -- "$root") || continue
      if [[ $release == "$root/$sha" ]]; then printf '%s' "$sha"; return 0; fi
    done
  fi
  case $1 in b14|executor) printf 'path:%s' "$actual" ;; esac
  return 0
}

# One look at the health contract of the code that runs now, before anything changes.
running_service_healthy() {
  case $1 in
    chat) unit_active "$CHAT_UNIT" && "$python_bin" \
      "$ops_checkout/deploy/host-com2/chat/health.py" --url "$chat_health_url" ;;
    b14) unit_active "$B14_UNIT" && "$python_bin" \
      "$ops_checkout/deploy/host-com2/b14/health.py" --url "$b14_health_url" ;;
    queue) unit_active "$QUEUE_UNIT" && queue_health_ok bash "$queue_root/deploy/health_check.sh" ;;
    executor) executor_process_alive ;;
    p01) unit_active "$P01_UNIT" && "$python_bin" \
      "$ops_checkout/deploy/host-com2/p01/health.py" --url "$p01_health_url" ;;
    *) return 1 ;;
  esac
}

# Sets rollback_base[$1] and rollback_from[$1]:
#   RECORD    the recorded good release, and the running code agrees with the record
#   CHECKOUT  no record yet and nothing contradicts the checkout: the release it is on
#   RUNNING   the record is missing or contradicted, and the code that runs now answers
#             its health contract at this moment
#   NONE      nothing proves a good release. The deploy still goes forward, but a
#             rollback stops and asks for a person instead of picking one
# P01 is not here: its installer snapshots the live app in the same run.
resolve_rollback_base() {
  local service=$1 running good tried base='' from=NONE
  running=$(running_release "$service")
  good=${release_good[$service]}
  tried=" ${release_tried[$service]} "
  if [[ -n $good && -n $running ]] && [[ $running == "$good" || $tried == *" $running "* ]]; then
    base=$good; from=RECORD
  elif [[ -z $good && -z ${release_tried[$service]} ]] && [[ -z $running || $running == "$old" ]]; then
    base=$old; from=CHECKOUT
  elif [[ -n $running && $tried != *" $running "* ]] && running_service_healthy "$service" >/dev/null; then
    base=$running; from=RUNNING
  fi
  if is_release_sha "$base"; then
    "$git_bin" -C "$ops_checkout" rev-parse --verify --quiet "$base^{commit}" >/dev/null || base=''
  elif [[ -n $base && ! -d ${base#path:} ]]; then
    base=''
  fi
  [[ -n $base ]] || from=NONE
  rollback_base[$service]=$base
  rollback_from[$service]=$from
  say "GOOD_RELEASE_${service^^}=${base:-UNKNOWN} source=$from"
}

# Called with the checkout still on the old commit. From here a kill at any point leaves
# a record that names the good release and the one that was on its way in.
record_run_start() {
  local service
  write_state_file last_applied_sha "$diff_base" || fail RELEASE_RECORD_UNWRITABLE
  for service in b14 p01 chat queue executor; do
    (( wanted[$service] )) || continue
    if [[ ${rollback_from[$service]:-NONE} != RECORD && " ${release_tried[$service]} " != *" $(running_release "$service") "* ]]; then
      release_tried[$service]=''
    fi
    release_good[$service]=${rollback_base[$service]:-}
    # An operator copy that is not linked yet is no commit: the checkout's one is only
    # a stand-in for it, and a rollback records the copy itself.
    if [[ $service == executor && ${rollback_from[executor]} == CHECKOUT \
          && ! -d $executor_releases/$old ]]; then release_good[executor]=''; fi
    tried_before[$service]=${release_tried[$service]}
    if [[ " ${release_tried[$service]} " != *" $resolved "* ]]; then
      release_tried[$service]+="${release_tried[$service]:+ }$resolved"
    fi
    release_pending[$service]=1
    tried_chain[$service]=${release_tried[$service]}
    save_release_record "$service" || fail RELEASE_RECORD_UNWRITABLE
  done
}

# The service answered its health contract on this run's release.
record_landed() {
  release_good[$1]=$resolved
  release_tried[$1]=''
  release_pending[$1]=0
  save_release_record "$1" || true
}

# The service never left the release it ran, so this run's commit was not tried on it.
record_untouched() {
  release_tried[$1]=${tried_before[$1]}
  save_release_record "$1" || true
}

# A service that already landed goes back after a failed check. The record says so first:
# a run killed on the way must not leave a record that calls this release good.
take_service_back() {
  release_good[$1]=${rollback_base[$1]:-}
  release_tried[$1]=${tried_chain[$1]}
  release_pending[$1]=1
  save_release_record "$1" || true
  timed_restart "$1-rollback" "rollback_$1"
}

# The rollback answered the health contract: what runs now is a good release, and this
# run's release still has to land.
record_rolled_back() {
  local running
  running=$(running_release "$1")
  release_good[$1]=${running:-${rollback_base[$1]:-}}
  release_tried[$1]=''
  release_pending[$1]=1
  save_release_record "$1" || true
}

# Nothing left to land: the next run compares files from here.
record_run_end() {
  local service
  for service in b14 p01 chat queue executor; do
    if (( release_pending[$service] )); then return 0; fi
  done
  write_state_file last_applied_sha "$resolved" || say 'RELEASE_RECORD=UNWRITABLE service=all'
}

# One result line per attempted rollback, next to the SUMMARY tokens.
report_rollback() { printf 'ROLLBACK=%s service=%s reason=%s\n' "$1" "$2" "$3"; }

# #10022: the restart order b14 -> p01 -> chat -> queue -> executor is a dependency
# order, so the services on the new release must always be a front part of it: a new
# B14 under the old Chat is the safe mix, a new Chat on the old B14 is the one the
# order exists to prevent. The run keeps that shape with two rules:
#   * forward: the first service that fails ends the run. It is rolled back (or left
#     untouched, PREPARE_FAILED) and every service behind it stays on its previous
#     release, NOT_ATTEMPTED. The services in front of it keep the new release.
#   * back (a failed post-deploy check): this run's services go back in the exact
#     reverse order, the executor first. A rollback that fails stops the walk: the
#     services in front of it stay on the new release (HELD), since putting them back
#     under a service whose state is unknown could make exactly the mix above.
# Both stops print one HALT line and a "halt:<service>" token in SUMMARY, and a
# service the script could not put back asks for a person (ROLLBACK_ACTION).
# These helpers read and set run_deploy's result, was_active and halt_service
# (bash dynamic scope).

# $1 the reason recorded with each rollback.
rollback_this_run() {
  local reason=$1 line held=''
  for line in executor queue chat p01 b14; do
    [[ ${result[$line]} == PASS ]] || continue
    run_touched=0
    if [[ -n $halt_service ]]; then
      result[$line]=HELD
      held+="${held:+,}$line"
    elif (( ! was_active[$line] )); then
      # Not running before this run: a rollback would start it, so the code stays
      # for a person to put back, as before.
      result[$line]=ROLLBACK_REQUIRED
    elif run_service=$line && take_service_back "$line"; then
      run_service=''
      result[$line]=ROLLBACK
      record_rolled_back "$line"
      report_rollback done "$line" "$reason"
    else
      result[$line]=ROLLBACK_FAILED
      report_rollback failed "$line" "$reason"
      start_stopped_service "$line"
      run_service=''
      halt_service=$line
    fi
  done
  if [[ -n $halt_service ]]; then
    say_journal "HALT=$halt_service result=${result[$halt_service]} stage=rollback held=${held:-none}"
  fi
}

# Which release each service runs when the run ends, in the restart order:
#   new        this run's release (PASS, HELD, ROLLBACK_REQUIRED)
#   previous   what it ran before this run (ROLLBACK; PREPARE_FAILED and NOT_ATTEMPTED
#              were never switched)
#   unknown    its rollback failed part way; only a person can tell
#   unchanged  not part of this run (SKIP)
final_state_line() {
  local line word out='' other=''
  for line in b14 p01 chat queue executor; do
    case ${result[$line]} in
      PASS|HELD|ROLLBACK_REQUIRED) word=new ;;
      ROLLBACK|PREPARE_FAILED|NOT_ATTEMPTED) word=previous ;;
      ROLLBACK_FAILED) word=unknown ;;
      *) word=unchanged ;;
    esac
    out+="${out:+ }$line:$word"
    # After an earlier failed run "previous" is not the checkout's commit: name it.
    if [[ $word == previous && -n ${rollback_base[$line]:-} && ${rollback_base[$line]} != "$old" ]]; then
      other+="${other:+,}$line:${rollback_base[$line]}"
    fi
  done
  printf 'FINAL_STATE=%s new=%s previous=%s%s' "$out" "$resolved" "$old" "${other:+ previous_by_service=$other}"
}

# The script moves the checkout it lives in, and bash keeps reading this file as
# it runs. Execute an immutable copy from the state directory instead.
main() {
  parse_args "$@"
  if [[ -n ${PADIEM_COM2_DEPLOY_REEXEC_COPY:-} ]]; then
    # This process is the immutable copy; remove it when the run ends.
    arm_exit_traps
  fi
  if [[ -z ${PADIEM_COM2_DEPLOY_REEXEC:-} ]]; then
    export PADIEM_COM2_DEPLOY_REEXEC=1
    mkdir -p -- "$state_dir" || fail STATE_DIR_UNWRITABLE
    copy="$state_dir/deploy_from_main.$$.sh"
    cp -- "${BASH_SOURCE[0]}" "$copy" || fail STATE_DIR_UNWRITABLE
    export PADIEM_COM2_DEPLOY_REEXEC_COPY="$copy"
    exec bash "$copy" "$@"
  fi
  [[ -n $ops_checkout ]] || fail OPS_CHECKOUT_REQUIRED
  ops_checkout=$(readlink -f -- "$ops_checkout") || fail OPS_CHECKOUT_INVALID
  [[ -d $ops_checkout ]] || fail OPS_CHECKOUT_MISSING
  [[ -e $ops_checkout/.git ]] || fail OPS_CHECKOUT_NOT_A_REPO
  if [[ -e $staging_checkout ]] \
    && [[ $(readlink -f -- "$staging_checkout") == "$ops_checkout" ]]; then
    fail OPS_CHECKOUT_IS_STAGING
  fi
  # Before any mode reads HEAD or stages the mirror: a second run must stop
  # here, not after it has already planned against a moving checkout.
  acquire_deploy_lock
  if (( apply )); then
    [[ $(uname -s) == Linux ]] || fail LINUX_REQUIRED
    [[ ${EUID} -eq 0 ]] || fail ROOT_REQUIRED
    command -v -- "$systemctl_bin" >/dev/null 2>&1 || fail SYSTEMD_MISSING
  fi
  run_deploy "$requested"
}

# Test, documentation and sample-environment changes do not justify a
# service restart. Return a stable reason so the deploy plan can account for
# every excluded path without weakening runtime/configuration changes.
deploy_path_exclusion() {
  local path=$1 base
  base=${path##*/}
  case "/$path/" in
    */tests/*|*/test/*) printf 'TEST_DIRECTORY'; return 0 ;;
  esac
  case "$base" in
    test_*.py|*_test.py|conftest.py|pytest.ini|*.test.mjs)
      printf 'TEST_FILE'; return 0 ;;
    .env.example)
      printf 'EXAMPLE_CONFIG'; return 0 ;;
    .gitignore|progress.md)
      printf 'REPO_META'; return 0 ;;
  esac
  case "/$path/" in
    */docs/*) printf 'DOCUMENTATION'; return 0 ;;
  esac
  case "$path" in
    *.md) printf 'DOCUMENTATION'; return 0 ;;
  esac
  return 1
}

# Service path rules. Shared packages are Chat inputs; packages installed into
# the P01 release also select P01. p01_matches_target remains an independent
# fail-safe for live code that is missing or cannot be verified.
service_for_path() {
  case "$1" in
    apps/padiem-chat/*|apps/padiem-council-apps/static/*|packages/*|deploy/host-com2/chat/*)
      printf '%s\n' chat ;;
    *) : ;;
  esac
  case "$1" in
    apps/padiem-ai-engine/*|deploy/host-com2/p01/*|packages/padiem-ai-core/*|packages/padiem-control-plane/*|apps/korean-ai-code-agent/src/kagent/*)
      printf '%s\n' p01 ;;
    deploy/host-com2/restart-policy/*)
      printf '%s\n' chat
      printf '%s\n' p01
      printf '%s\n' b14
      printf '%s\n' queue ;;
    # The executor's unit source: only its sync step reads it, so a change here
    # has to select the executor or the new file never reaches the check.
    deploy/host-com2/oracle-mesh/*)
      printf '%s\n' executor ;;
    *) : ;;
  esac
  case "$1" in
    apps/korean-ai-platform/*|deploy/host-com2/b14/*)
      printf '%s\n' b14 ;;
    *) : ;;
  esac
  case "$1" in
    apps/padiem-mesh-queue/*)
      printf '%s\n' queue ;;
    *) : ;;
  esac
  # The executor stages this app tree plus the Core modules it imports, so the
  # app path selects it directly; the Core modules come from the import list.
  case "$1" in
    apps/korean-ai-code-agent/*)
      printf '%s
' executor ;;
    *) : ;;
  esac
}

# Migrations that exist in the target tree but are not in this host's ledger.
# The Chat host applies pending migrations on start, so this check runs before
# any code moves; an unreadable database is not a reason to assume none.
pending_migrations() {
  "$python_bin" - "$ops_checkout" "$resolved" "$chat_db" "$git_bin" <<'PY'
import os
import sqlite3
import subprocess
import sys

checkout, sha, db, git = sys.argv[1:5]
tree = subprocess.run(
    [git, "-C", checkout, "ls-tree", "--name-only", sha, "apps/padiem-chat/migrations/"],
    capture_output=True, text=True, check=True,
).stdout.split()
names = sorted(os.path.basename(path) for path in tree if path.endswith(".sql"))
try:
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
except sqlite3.Error:
    sys.exit(4)
try:
    applied = {row[0] for row in con.execute("SELECT name FROM padiem_local_migration_ledger")}
except sqlite3.Error:
    # No ledger yet: nothing is proven applied, so every migration is pending.
    applied = set()
finally:
    con.close()
for name in names:
    if name not in applied:
        print(name)
PY
}

unit_active() { "$systemctl_bin" is-active --quiet "$1"; }

# A unit that crashed and waits out RestartSec reports `activating`, where
# is-active is false while systemd still holds the next attempt. It is running
# work: the stop has to cancel that attempt, and the unit has to come back.
unit_running_or_restarting() {
  local state
  state=$("$systemctl_bin" show -p ActiveState --value "$1" 2>/dev/null || true)
  [[ $state == active || $state == activating ]]
}

unit_loaded() {
  local state
  state=$("$systemctl_bin" show -p LoadState --value "$1" 2>/dev/null || true)
  [[ $state == loaded ]]
}

# Display only: the ActiveState systemd reports, so a plan shows a unit waiting
# out RestartSec as `activating` instead of the `inactive` that is-active implies.
unit_state() {
  local state
  state=$("$systemctl_bin" show -p ActiveState --value "$1" 2>/dev/null || true)
  printf '%s' "${state:-unknown}"
}

# --- scheduled automation timer ---------------------------------------------
# A tick reads the very trees this run swaps, so the timer is paused for the
# length of the run. A tick already in flight is waited for (bounded) and never
# killed; when the wait runs out the run stops before it changes anything. The
# timer is put back only when it was running when the run started — a timer
# that was off is never switched on, and no unit is ever enabled here.
cron_timer_was_on=0
cron_timer_paused=0
cron_timer_result=SKIP

cron_timer_on() {
  unit_running_or_restarting "$CRON_TIMER_UNIT"
}

cron_run_active() {
  local state
  state=$(unit_state "$CRON_SERVICE_UNIT")
  [[ $state == active || $state == activating || $state == reloading ]]
}

resume_cron_timer() {
  (( cron_timer_paused )) || return 0
  cron_timer_paused=0
  (( cron_timer_was_on )) || return 0
  if "$systemctl_bin" start "$CRON_TIMER_UNIT"; then
    cron_timer_result=PASS
    say "CRON_TIMER_RESTORE=PASS"
    return 0
  fi
  # A restore failure is a warning, not a failed deploy: the services on the
  # host already run the new release, and a later release step must not be
  # stopped by it. The summary names it as cron_timer:ERROR and the end of the
  # run prints the command that starts the timer again.
  cron_timer_result=ERROR
  say_journal "CRON_TIMER_RESTORE=ERROR unit=$CRON_TIMER_UNIT"
  return 1
}

# The scheduler's own start timeout, as the unit declares it. No new number is
# invented here: the wait bound is what the unit itself is allowed to run for.
systemd_timespan_seconds() {
  local raw=${1:-}
  [[ -n $raw && $raw != infinity ]] || return 1
  printf '%s\n' "$raw" | awk '{
    for (i = 1; i <= NF; i++) {
      t = $i
      if (!match(t, /^[0-9]+(\.[0-9]+)?/)) exit 1
      n = substr(t, 1, RLENGTH); u = substr(t, RLENGTH + 1)
      if (u == "" || u == "s" || u == "sec") s += n
      else if (u == "ms" || u == "us" || u == "usec") s += n / 1000
      else if (u == "m" || u == "min") s += n * 60
      else if (u == "h") s += n * 3600
      else if (u == "d") s += n * 86400
      else exit 1
    }
    printf "%d", s
  }' 2>/dev/null || return 1
}

cron_run_wait_limit() {
  local raw seconds
  if [[ -n ${cron_run_wait_timeout:-} ]]; then
    printf '%s' "$cron_run_wait_timeout"
    return 0
  fi
  raw=$("$systemctl_bin" show -p TimeoutStartUSec --value "$CRON_SERVICE_UNIT" 2>/dev/null || true)
  seconds=$(systemd_timespan_seconds "$raw") || seconds=''
  if [[ -n $seconds && $seconds -gt 0 ]]; then
    printf '%s' "$seconds"
    return 0
  fi
  printf '%s' "$unit_wait_timeout"
}

pause_cron_timer() {
  local deadline limit waited=0
  cron_timer_result=SKIP
  if ! cron_timer_on; then
    say 'CRON_TIMER=OFF'
    return 0
  fi
  if ! "$systemctl_bin" stop "$CRON_TIMER_UNIT"; then
    cron_timer_result=ERROR
    say_journal "CRON_TIMER_STOP=FAIL unit=$CRON_TIMER_UNIT"
    fail CRON_TIMER_STOP_FAILED
  fi
  cron_timer_was_on=1
  cron_timer_paused=1
  say 'CRON_TIMER=PAUSED'
  # A fail() after this point must still put the timer back.
  if [[ -z $(trap -p EXIT) ]]; then
    trap 'resume_cron_timer || true' EXIT
  fi
  limit=$(cron_run_wait_limit)
  deadline=$((SECONDS + limit))
  while cron_run_active; do
    if (( SECONDS >= deadline )); then
      say_journal "CRON_RUN_ACTIVE=YES waited=${limit}s unit=$CRON_SERVICE_UNIT"
      resume_cron_timer || true
      fail CRON_RUN_STILL_ACTIVE
    fi
    if (( waited == 0 )); then
      say "CRON_RUN_ACTIVE=YES waiting=service unit=$CRON_SERVICE_UNIT limit=${limit}s"
    fi
    waited=$((waited + 1))
    sleep "$wait_poll_interval"
  done
  if (( waited > 0 )); then
    say "CRON_RUN_ACTIVE=NO waited=${SECONDS}s"
  else
    say 'CRON_RUN_ACTIVE=NO'
  fi
  return 0
}

cron_timer_word() {
  case $cron_timer_result in
    PASS) printf 'cron_timer:PASS' ;;
    ERROR) printf 'cron_timer:ERROR' ;;
    *) printf 'cron_timer:SKIP' ;;
  esac
}

# $1 unit, optional $2 label and $3 port. Stop whenever the unit is loaded.
# Stopping only an active unit left a pending auto-restart alive while the
# caller replaced code underneath it (11-07 05:38: the restart fired during
# Chat's one-link-at-a-time swap and imported a mixed tree). A label proves the
# old process — and its port, when one is named — is gone before the install.
with_service_stopped() {
  local unit=$1 label=${2:-} port=${3:-}
  unit_loaded "$unit" || return 0
  run_touched=1
  "$systemctl_bin" stop "$unit" || return 1
  if [[ -n $label ]]; then
    if [[ -n $port ]]; then
      wait_service_down "$label" "$unit" "$port" || return 1
    else
      wait_main_pid_gone "$label" "$unit" || return 1
    fi
  fi
}

# A listening check against the real `ss -ltn` output shape:
#   LISTEN 0 2048 127.0.0.1:8798 0.0.0.0:*
# The local address is followed by the peer column, so the port must be matched
# as a whole token followed by whitespace — never anchored at end of line
# (11-02: a `$` anchor never matched, so every LISTEN wait timed out and every
# RELEASED wait passed at once, rolling back healthy deploys). The grep consumes
# the whole stream on purpose: with pipefail, an early -q exit would turn a
# clean match into a SIGPIPE failure.
port_listening() {
  "$ss_bin" -ltn 2>/dev/null | grep -E "[:.]${1}[[:space:]]" > /dev/null
}

# Stage a — the unit must reach active before anything else is probed.
wait_unit_active() {
  local label=$1 unit=$2 deadline=$((SECONDS + unit_wait_timeout))
  while :; do
    if unit_active "$unit"; then
      say "UNIT_${label}_ACTIVE"
      return 0
    fi
    (( SECONDS < deadline )) || { say "UNIT_${label}_ACTIVE_TIMEOUT"; return 1; }
    sleep "$wait_poll_interval"
  done
}

# Stage b — the app binds its loopback port after the unit goes active. Probing
# the health contract before the bind exists is how a good B14 release rolled
# itself back on 11-02.
wait_port_listening() {
  local label=$1 port=$2 deadline=$((SECONDS + port_wait_timeout))
  while :; do
    if port_listening "$port"; then
      say "PORT_${label}_LISTENING"
      return 0
    fi
    (( SECONDS < deadline )) || { say "PORT_${label}_LISTENING_TIMEOUT"; return 1; }
    sleep "$wait_poll_interval"
  done
}

# The previous process is down when systemd reports MainPID 0. A re-execing or
# wedged MainPID would leave the port held for the new process to trip over.
wait_main_pid_gone() {
  local label=$1 unit=$2 deadline=$((SECONDS + stop_wait_timeout)) pid
  while :; do
    pid=$("$systemctl_bin" show -p MainPID --value "$unit" 2>/dev/null || printf '0')
    if [[ ! $pid =~ ^[0-9]+$ ]] || [[ $pid == 0 ]]; then
      say "MAINPID_${label}_GONE"
      return 0
    fi
    (( SECONDS < deadline )) || { say "MAINPID_${label}_GONE_TIMEOUT"; return 1; }
    sleep "$wait_poll_interval"
  done
}

# A port the old process still holds makes the new process fail to bind, which
# reads as a broken release instead of a busy one.
wait_port_released() {
  local label=$1 port=$2 deadline=$((SECONDS + stop_wait_timeout))
  while :; do
    if ! port_listening "$port"; then
      say "PORT_${label}_RELEASED"
      return 0
    fi
    (( SECONDS < deadline )) || { say "PORT_${label}_RELEASED_TIMEOUT"; return 1; }
    sleep "$wait_poll_interval"
  done
}

# Run after with_service_stopped: the old process is provably gone (MainPID 0)
# and the port is free before anything is installed or started.
wait_service_down() {
  local label=$1 unit=$2 port=$3
  wait_main_pid_gone "$label" "$unit" || return 1
  wait_port_released "$label" "$port" || return 1
}

# One readiness ladder for every restarted service:
#   a. unit active       (<= PADIEM_COM2_UNIT_WAIT_TIMEOUT, 30s)
#   b. port listening    (<= PADIEM_COM2_PORT_WAIT_TIMEOUT, 240s)
#   c. health contract   (<= PADIEM_COM2_HEALTH_TIMEOUT, 240s — stage d verdict)
# A stage timeout or a failed contract returns 1 and the caller rolls back.
wait_service_ready() {
  local label=$1 unit=$2 port=$3
  shift 3
  wait_unit_active "$label" "$unit" || return 1
  wait_port_listening "$label" "$port" || return 1
  wait_for_health "$label" "$@"
}

# stage_code.sh copies these exact paths into the release selected by app.
# $1 label, $2... the probe command. The first attempt runs immediately, later ones
# after a pause, and the deadline bounds the whole wait; the attempt count is
# reported so a slow start reads as a slow start instead of a broken release.
wait_for_health() {
  local label=$1 attempt=0 deadline remaining pause
  shift
  [[ $health_timeout =~ ^[1-9][0-9]*$ && $health_interval =~ ^[0-9]+$ ]] \
    || { say "HEALTH_${label}=INVALID_CONFIGURATION"; return 1; }
  deadline=$((SECONDS + health_timeout))
  while :; do
    attempt=$((attempt + 1))
    if "$@"; then
      say "HEALTH_${label}_ATTEMPTS=$attempt"
      return 0
    fi
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || { say "HEALTH_${label}_ATTEMPTS=$attempt"; return 1; }
    pause=$health_interval
    (( pause > remaining )) && pause=$remaining
    sleep "$pause"
  done
}

# The queue health script can exit zero for an unreachable or invalid response.
# Keep the generic retry loop, but require its explicit healthy marker as well.
queue_health_ok() {
  local output
  output=$("$@" 2>&1) || return 1
  printf '%s\n' "$output" | grep -Eq '^MESH_QUEUE_HEALTH=OK([[:space:]]|$)'
}

# Compare that actual link target with the requested Git tree. Missing, broken,
# or unprovable state is not evidence that a deployment can be skipped.
p01_matches_target() {
  local actual temp item result=0
  [[ -L $p01_root/app ]] || return 1
  actual=$(readlink -f -- "$p01_root/app") || return 1
  [[ -d $actual ]] || return 1
  temp=$(mktemp -d) || return 1
  if ! "$git_bin" -C "$ops_checkout" archive "$resolved" apps/padiem-ai-engine packages/padiem-ai-core/padiem_ai_core packages/padiem-control-plane/padiem_control_plane apps/korean-ai-code-agent/src/kagent | tar -x -C "$temp"; then
    rm -rf -- "$temp"
    return 1
  fi
  for item in app clients ingress migrations asgi.py worker.py worker_identity.py; do
    if ! diff -qr --exclude=__pycache__ --exclude='*.pyc' \
        "$temp/apps/padiem-ai-engine/$item" "$actual/$item" >/dev/null 2>&1; then
      result=1
      break
    fi
  done
  if (( result == 0 )); then
    for item in packages/padiem-ai-core/padiem_ai_core packages/padiem-control-plane/padiem_control_plane apps/korean-ai-code-agent/src/kagent; do
      if ! diff -qr --exclude=__pycache__ --exclude='*.pyc' \
          "$temp/$item" "$actual/$(basename "$item")" >/dev/null 2>&1; then
        result=1
        break
      fi
    done
  fi
  rm -rf -- "$temp"
  return "$result"
}

# Paths the installers, health probes and the post-deploy check read. A mirror
# of these is enough for every service and contains no operator state.
SOURCE_PATHS=(
  deploy/host-com2
  apps/padiem-chat
  apps/padiem-council-apps
  apps/padiem-ai-engine
  apps/korean-ai-platform
  apps/padiem-mesh-queue
  apps/korean-ai-code-agent/src/kagent
  packages/padiem-ai-core/padiem_ai_core
  packages/padiem-control-plane
  packages/padiem-auth-verify/verify.py
  .github/scripts
)

# $1 path, $2 user. access() as that user is the only question that matters on a
# 9p mount, where Windows ACLs can refuse a read that the mode bits promise.
# Where the caller cannot even reach the directory as that user (a private parent
# in a test run) the probe would report the ancestor, so fall back to mode bits.
probe_as_user() {
  # $1 is the account, the rest is the command. The probe runs from / because the
  # launcher's own directory is usually one the service account cannot enter —
  # root's home is 0700, and state_dir is 0700 too. Dropped into that account, find
  # cannot restore its initial working directory and exits non-zero; under
  # `set -euo pipefail` the caller then reads the "|| files=1" fallback as unreadable
  # source. Three runs on 11-03 stopped on SOURCE_PERMISSIONS_PREVIOUS that way
  # while both trees were in fact readable by the service account.
  local user=$1
  shift
  ( cd / && runuser -u "$user" -- "$@" )
}

read_check_method() {
  local path=$1 user=$2
  [[ ${EUID} -eq 0 ]] || { printf 'mode'; return; }
  getent passwd -- "$user" >/dev/null 2>&1 || { printf 'mode'; return; }
  if probe_as_user "$user" test -x "$path" 2>/dev/null; then printf 'access'; else printf 'mode'; fi
}

unreadable_files() {
  local path=$1 user=$2
  if [[ $(read_check_method "$path" "$user") == access ]]; then
    probe_as_user "$user" find "$path" -type f ! -readable -print 2>/dev/null | wc -l
    return
  fi
  find "$path" -type f ! -perm -0444 -print 2>/dev/null | wc -l
}

unreachable_dirs() {
  local path=$1 user=$2
  if [[ $(read_check_method "$path" "$user") == access ]]; then
    probe_as_user "$user" find "$path" -type d ! -readable -print 2>/dev/null | wc -l
    return
  fi
  find "$path" -type d ! -perm -0555 -print 2>/dev/null | wc -l
}

assert_service_readable() {
  # $1 label, $2 path, $3 user. Zero unreadable files and zero untraversable
  # directories, or the caller must not touch the service that reads this tree.
  local label=$1 path=$2 user=$3 files dirs
  if [[ ! -d $path ]]; then
    say "READABLE_${label}=MISSING PATH=$path"
    return 1
  fi
  files=$(unreadable_files "$path" "$user") || files=1
  dirs=$(unreachable_dirs "$path" "$user") || dirs=1
  say "READABLE_${label}_USER=$user METHOD=$(read_check_method "$path" "$user") FILES=$files DIRS=$dirs"
  (( files == 0 && dirs == 0 ))
}

# #9705: compile the Chat runtime's bytecode into the mirror, once, here. The mirror is root
# owned and the service may not write to it (ProtectSystem=strict), so without these files
# every start compiled the app's modules from source again (a 56 s cold import is on record
# above). Compiled by the interpreter the service runs, because bytecode carries that
# interpreter's tag; checked-hash, so a file whose timestamp changed is still accepted when
# its content matches (a timestamp pyc that goes stale is silently recompiled at every start
# and can never be written back). The caller stays correct without it: any failure is a
# warning and the service compiles as it always did.
# $1 the mirror. Permissions follow the mirror's own rule: readable by every service.
precompile_bytecode() {
  local dir=$1 py=$chat_venv_python began=$SECONDS rel count status=0
  local targets=()
  if [[ ! -x $py ]]; then
    say 'BYTECODE=SKIPPED reason=NO_CHAT_PYTHON'
    return 0
  fi
  for rel in \
    apps/padiem-chat/app \
    packages/padiem-ai-core/padiem_ai_core \
    packages/padiem-control-plane/padiem_control_plane \
    packages/padiem-control-plane/com2_edge_proof.py \
    packages/padiem-auth-verify/verify.py \
    apps/korean-ai-code-agent/src/kagent \
    apps/padiem-ai-engine/clients/python/padiem_ai_engine_client; do
    [[ -e $dir/$rel ]] && targets+=("$dir/$rel")
  done
  if (( ${#targets[@]} == 0 )); then
    say 'BYTECODE=SKIPPED reason=NO_TARGETS'
    return 0
  fi
  "$py" -m compileall -q -j 0 --invalidation-mode checked-hash -- "${targets[@]}" \
    >/dev/null 2>&1 || status=$?
  find "$dir" -name __pycache__ -type d -exec chmod -R a+rX,u+w,go-w {} + 2>/dev/null || true
  if [[ ${EUID} -eq 0 ]]; then
    find "$dir" -name __pycache__ -type d -exec chown -R root:root {} + 2>/dev/null || true
  fi
  count=$(find "$dir" -name '*.pyc' | wc -l)
  if (( status == 0 )); then
    say "BYTECODE=COMPILED FILES=$((count + 0)) SECONDS=$((SECONDS - began))"
  else
    say "BYTECODE=PARTIAL FILES=$((count + 0)) COMPILE_STATUS=$status"
  fi
  return 0
}

# The paths above that commit $1 carries: what a service is installed from, forward or back.
release_source_paths() {
  "$git_bin" -C "$ops_checkout" ls-tree --name-only "$1" -- "${SOURCE_PATHS[@]}" 2>/dev/null
}

stage_source() {
  # Mirror the target tree onto Linux storage. git archive reads objects, not
  # the working tree, so a 0600 checkout cannot poison the result.
  local target="$source_stage_dir/$resolved" temp marker
  marker=.padiem-stage-complete
  if [[ -f "$target/$marker" && $(cat -- "$target/$marker") == "$resolved" ]]; then
    staged=$target
    say "SOURCE_STAGED=CACHED PATH=$target"
    # A mirror staged before the bytecode step existed gets it now; one that has it keeps it.
    precompile_bytecode "$target"
    return 0
  fi
  [[ ! -L $source_stage_dir ]] || fail STAGE_DIR_INVALID
  install -d -m 0755 -- "$source_stage_dir" || fail STAGE_DIR_UNWRITABLE
  temp=$(mktemp -d "$source_stage_dir/.stage-XXXXXX") || fail STAGE_DIR_UNWRITABLE
  # Only paths the target tree actually carries; an operator checkout of a
  # smaller repository still stages everything it owns.
  local present=()
  while IFS= read -r name; do
    [[ -n $name ]] && present+=("$name")
  done < <(release_source_paths "$resolved")
  (( ${#present[@]} > 0 )) || fail STAGE_SOURCE_EMPTY
  if ! "$git_bin" -C "$ops_checkout" archive --format=tar "$resolved" "${present[@]}" \
      | tar -x -C "$temp"; then
    rm -rf -- "$temp"
    fail STAGE_ARCHIVE_FAILED
  fi
  # Before the permission pass below, so the bytecode gets the same ones.
  precompile_bytecode "$temp"
  # The mirror is code only: readable by every service, writable by nobody else.
  chmod -R a+rX,u+w,go-w "$temp" || { rm -rf -- "$temp"; fail STAGE_CHMOD_FAILED; }
  if [[ ${EUID} -eq 0 ]]; then chown -R root:root "$temp" || true; fi
  printf '%s\n' "$resolved" > "$temp/$marker" || { rm -rf -- "$temp"; fail STAGE_MARK_FAILED; }
  chmod a+rX,u+w,go-w "$temp/$marker" || { rm -rf -- "$temp"; fail STAGE_MARK_FAILED; }
  if [[ -e $target ]]; then
    mv -T "$target" "$target.stale.$$" || { rm -rf -- "$temp"; fail STAGE_SWAP_FAILED; }
  fi
  if ! mv -T "$temp" "$target"; then
    [[ -e $target.stale.$$ ]] && mv -T "$target.stale.$$" "$target"
    rm -rf -- "$temp"
    fail STAGE_SWAP_FAILED
  fi
  rm -rf -- "$target.stale.$$" 2>/dev/null || true
  staged=$target
  say "SOURCE_STAGED=PATH=$target"
}

# Retention (#9696), once after a successful release. Never removed: this release
# ($resolved), the one it replaced ($old: the rollback source until the next
# successful deploy has proven itself) and any SHA a service link still points
# into. The helper reads the links themselves, so a service that was not
# redeployed keeps the mirror it runs. One record line says how many copies went
# (or, in a dry run, would go) and how much space came back. A failure here never
# changes the deploy result.
prune_deploy_copies() {
  local helper="$ops_checkout/deploy/host-com2/prune_deploy_copies.py" line='' status=0 service
  local -a mode=() good=()
  case "${copy_prune,,}" in
    0|off|false|no|disabled) say 'COPY_PRUNE=OFF reason=SWITCH'; return 0 ;;
    1|on|true|yes|enabled) ;;
    dry-run|dryrun) mode=(--dry-run) ;;
    *)
      # A value this script does not know never deletes anything.
      mode=(--dry-run)
      printf 'COM2_DEPLOY_COPY_PRUNE_SWITCH=UNKNOWN treated as dry-run\n' >&2
      ;;
  esac
  if [[ ! -f $helper ]]; then
    say 'COPY_PRUNE=SKIPPED reason=HELPER_MISSING'
    return 0
  fi
  # The release a service was last good on is its rollback source, whatever its age.
  for service in b14 chat queue executor; do
    if is_release_sha "${release_good[$service]:-}"; then good+=(--protect "${release_good[$service]}"); fi
  done
  line=$("$python_bin" "$helper" ${mode[@]+"${mode[@]}"} \
    --protect "$resolved" --protect "${old:-}" ${good[@]+"${good[@]}"} \
    --live "$chat_app" --live "$chat_root" --live "$b14_app" --live "$executor_src" \
    --live "$queue_root" --live "$p01_root" \
    --target src "$source_stage_dir" "$deploy_base" "$keep_source_copies" \
    --target executor "$executor_releases" "$executor_root" "$keep_source_copies" \
    --target previous "$previous_dir" "$deploy_base" "$keep_previous_copies") || status=$?
  say "${line:-COPY_PRUNE=ERROR status=$status}"
  if (( ${#mode[@]} == 0 )) && [[ -d $previous_dir ]]; then
    if "$git_bin" -C "$ops_checkout" worktree prune; then
      say 'PREVIOUS_WORKTREE_PRUNE=PASS'
    else
      say 'PREVIOUS_WORKTREE_PRUNE=WARN'
    fi
  fi
  return 0
}

# Every install and every post-deploy probe reads the mirror, never the checkout.
verify_staged_source() {
  stage_source
  assert_service_readable STAGED "$staged" "$read_check_user" \
    || fail SOURCE_PERMISSIONS_STAGED
  assert_service_readable STAGED_P01 "$staged/apps/padiem-ai-engine" padiem-p01 \
    || fail SOURCE_PERMISSIONS_STAGED_P01
}

# Rollback sources must be traversable by the service but not writable by it.
# The worktree carries the paths a service is installed from (SOURCE_PATHS, the list the
# mirror uses), not the whole repository: 2026-12-25 that was 1059 MB in 18976 files for the
# 161 MB in 6455 files a rollback reads, written beside the running queue on the same disk,
# and the queue answered nothing meanwhile. A path an older release still installs from must
# therefore stay in SOURCE_PATHS until no release that needs it can be rolled back to.
write_previous_checkout() {
  local sha=$1 dir="$previous_dir/$1" name gitdir
  local -a present=()
  while IFS= read -r name; do
    [[ -n $name ]] && present+=("$name")
  done < <(release_source_paths "$sha")
  (( ${#present[@]} > 0 )) || return 1
  "$git_bin" -C "$ops_checkout" worktree add --no-checkout --detach --quiet "$dir" "$sha" || return 1
  # The git directory is named outright: with -C "$dir" git would first judge who owns the
  # new folder and its git directory, and no step here has needed that answer before.
  gitdir=$(sed -n 's/^gitdir: //p' "$dir/.git") || return 1
  [[ -n $gitdir ]] || return 1
  "$git_bin" --git-dir="$gitdir" --work-tree="$dir" checkout --quiet "$sha" -- "${present[@]}"
}

prepare_previous_checkout() {
  local sha=$1 began=$SECONDS partial="$previous_dir/.partial-$1"
  [[ ! -L $previous_dir && ! -L $previous_dir/$sha ]] || fail PREVIOUS_CHECKOUT_INVALID
  install -d -m 0755 -- "$previous_dir" || fail PREVIOUS_DIR_UNWRITABLE
  # The mark stays when a run ends while it writes the copy: half a copy is no way back,
  # so the next run writes it again instead of trusting the folder.
  if [[ -f $partial && -d $previous_dir/$sha ]]; then
    rm -rf -- "${previous_dir:?}/$sha" || fail PREVIOUS_CHECKOUT_FAILED
    "$git_bin" -C "$ops_checkout" worktree prune || fail PREVIOUS_CHECKOUT_FAILED
  fi
  if [[ ! -d $previous_dir/$sha ]]; then
    : > "$partial" || fail PREVIOUS_CHECKOUT_FAILED
    (umask 022; write_previous_checkout "$sha") || fail PREVIOUS_CHECKOUT_FAILED
    rm -f -- "$partial" || fail PREVIOUS_CHECKOUT_FAILED
    say "PREVIOUS_COPY=WRITTEN SECONDS=$((SECONDS - began))"
  fi
  if [[ ${EUID} -eq 0 ]]; then
    chown root:root "$previous_dir" || fail PREVIOUS_CHECKOUT_FAILED
    chown -R root:root "$previous_dir/$sha" || fail PREVIOUS_CHECKOUT_FAILED
  fi
  find "$previous_dir/$sha" -type d -exec chmod a+rx,go-w {} + || fail PREVIOUS_CHECKOUT_FAILED
  find "$previous_dir/$sha" -type f -exec chmod a+r,go-w {} + || fail PREVIOUS_CHECKOUT_FAILED
  assert_service_readable PREVIOUS "$previous_dir/$sha" "$read_check_user" \
    || fail SOURCE_PERMISSIONS_PREVIOUS
}

# Move the production checkout to $resolved and keep the releases a rollback may need
# (the replaced one and each service's own last good one) as rollback sources. The script-only path uses this too: the next plan reads this
# checkout, so a change to the script itself has to land here before it can act.
move_checkout_to_target() {
  if [[ -n $("$git_bin" -C "$ops_checkout" status --porcelain --untracked-files=no) ]]; then
    fail CHECKOUT_DIRTY
  fi

  prepare_previous_checkout "$old"
  say "PREVIOUS_CHECKOUT=$previous_dir/$old"
  local service base
  for service in chat b14 queue; do
    base=${rollback_base[$service]:-}
    if is_release_sha "$base" && [[ $base != "$old" ]]; then
      prepare_previous_checkout "$base"
      say "GOOD_CHECKOUT_${service^^}=$previous_dir/$base"
    fi
  done
  record_run_start

  (umask 022; "$git_bin" -C "$ops_checkout" checkout --detach --quiet "$resolved") \
    || fail CHECKOUT_MOVE_FAILED
  # Older deploys may already have left tracked files at 0600. Restrict the
  # repair to tracked files and their directories; never expose untracked envs.
  "$python_bin" - "$ops_checkout" "$git_bin" <<'PY' || fail CHECKOUT_PERMISSIONS_FAILED
import os, stat, subprocess, sys
root = os.path.abspath(sys.argv[1])
files = subprocess.check_output([sys.argv[2], "-C", root, "ls-files", "-z"]).split(b"\0")
dirs = {root}
for name in files:
    if not name:
        continue
    path = os.path.join(root, os.fsdecode(name))
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        continue
    if stat.S_ISREG(mode):
        os.chmod(path, stat.S_IMODE(mode) | 0o444)
    parent = os.path.dirname(path)
    while parent.startswith(root + os.sep) and parent not in dirs:
        if os.path.islink(parent):
            raise RuntimeError("tracked directory is a symlink")
        dirs.add(parent)
        parent = os.path.dirname(parent)
for path in dirs:
    mode = os.stat(path).st_mode
    os.chmod(path, stat.S_IMODE(mode) | 0o555)
PY
  say "CHECKOUT=$ops_checkout"
}

# #9705: everything a Chat restart can do beside the running unit: the venv and hashed
# requirements, the unit files, the proof that the service user can import the NEW tree
# (through a candidate link set, so the live links are not touched) and the readability
# check of that tree. None of it changes what the running process imports.
prepare_chat() {
  bash "$staged/deploy/host-com2/chat/install.sh" \
    --prepare --source-root "$staged" || return 1
  assert_service_readable CHAT_LIVE "$staged/apps/padiem-chat/app" "$read_check_user" || return 1
}

deploy_chat() {
  local before_active=0
  if unit_running_or_restarting "$CHAT_UNIT"; then before_active=1; fi
  # A failure here leaves the unit running exactly as it was: nothing is stopped, nothing
  # is replaced, so there is nothing to roll back and the caller must not try.
  if ! prepare_chat; then
    say 'CHAT_PREPARE=FAILED SERVICE_UNTOUCHED=YES'
    return "$deploy_untouched_rc"
  fi
  restart_prepared_at=$SECONDS
  # The stop window is: stop, the link switch, start, readiness. Nothing else.
  with_service_stopped "$CHAT_UNIT" CHAT "$chat_port" || return 1
  restart_stopped_at=$SECONDS
  bash "$staged/deploy/host-com2/chat/install.sh" \
    --switch --source-root "$staged" || return 1
  restart_installed_at=$SECONDS
  if (( before_active )); then
    "$systemctl_bin" start "$CHAT_UNIT" || return 1
    wait_service_ready CHAT "$CHAT_UNIT" "$chat_port" \
      "$python_bin" "$staged/deploy/host-com2/chat/health.py" --url "$chat_health_url"
  else
    say 'CHAT_START=SKIPPED_NOT_ACTIVE_BEFORE'
  fi
}

# The rollback snapshot THIS run's installer took, and the release the app link
# named before it (see rollback_p01). Empty until deploy_p01 runs.
p01_run_snapshot=''
p01_live_before=''
p01_snapshots_before=''

p01_snapshots() { ls -1d "$p01_root"/rollback/p01.* 2>/dev/null || true; }

p01_app_unchanged() {
  [[ -n $p01_live_before ]] \
    && [[ $(readlink -f -- "$p01_root/app" 2>/dev/null || true) == "$p01_live_before" ]]
}

# For a run that was cut off: the installer copies the snapshot before it switches the
# app, so a snapshot beside an unswitched app may be half a copy and is not used.
find_p01_run_snapshot() {
  p01_run_snapshot=''
  if p01_app_unchanged; then return 0; fi
  newest_p01_snapshot
}

newest_p01_snapshot() {
  local candidate
  while IFS= read -r candidate; do
    [[ -n $candidate ]] || continue
    grep -Fxq -- "$candidate" <<<"$p01_snapshots_before" && continue
    p01_run_snapshot=$candidate
    break
  done < <(ls -1dt "$p01_root"/rollback/p01.* 2>/dev/null || true)
}

deploy_p01() {
  local before_active=0 install_rc=0
  if unit_running_or_restarting "$P01_UNIT"; then before_active=1; fi
  p01_snapshots_before=$(p01_snapshots)
  p01_live_before=$(readlink -f -- "$p01_root/app" 2>/dev/null || true)
  p01_run_snapshot=''
  with_service_stopped "$P01_UNIT" P01 "$p01_port" || return 1
  bash "$staged/deploy/host-com2/p01/install.sh" \
    --apply --source-root "$staged" || install_rc=$?
  # Even a failed install may have snapshotted the app before it switched it.
  newest_p01_snapshot
  say "P01_RUN_SNAPSHOT=${p01_run_snapshot:-NONE}"
  (( install_rc == 0 )) || return 1
  local live
  live=$(readlink -f -- "$p01_root/app") || return 1
  assert_service_readable P01_LIVE "$live" padiem-p01 || return 1
  if (( before_active )); then
    "$systemctl_bin" start "$P01_UNIT" || return 1
    wait_service_ready P01 "$P01_UNIT" "$p01_port" \
      "$python_bin" "$staged/deploy/host-com2/p01/health.py" --url "$p01_health_url"
  else
    say 'P01_START=SKIPPED_NOT_ACTIVE_BEFORE'
  fi
}

# B14's app tree used to be an operator copy this script could neither update nor
# put back, so platform code on main could not reach 8789 and a failed install left
# the unit stopped. The link is now the deployment: the previous mirror, the previous
# rollback worktree or the displaced copy is the rollback, and the unit comes up
# either way.
link_b14_app() {
  # $1 the tree B14 must run. A copy the operator placed by hand is displaced, not
  # deleted: it is the only rollback left when no previous mirror exists.
  local target=$1 displaced
  [[ -d $target ]] || { say "B14_SOURCE_MISSING PATH=$target"; return 1; }
  stage_b14_shared_module "$target" || return 1
  if [[ ! -L $b14_app && -d $b14_app ]]; then
    displaced="${b14_app}.displaced-$(date +%Y%m%dT%H%M%S)"
    mv -- "$b14_app" "$displaced" || { say 'B14_DISPLACE_FAILED'; return 1; }
    say "B14_OPERATOR_COPY=$displaced"
  fi
  ln -sfn -- "$target" "$b14_app" || return 1
  say "B14_LINK=$target"
}

# The installer puts one shared Core module inside B14's app tree. A rollback never
# runs the installer, and a tree without that module exits on import — so the link,
# forward or back, has to guarantee it.
stage_b14_shared_module() {
  local target=$1 package source root module module_source cp_package cp_source
  package="$target/padiem_ai_core"
  if [[ ! -f $package/pc_work_metrics.py ]]; then
    source=''
    for root in "$source_stage_dir/$resolved" "$source_stage_dir/$old" "$staged"; do
      [[ -n $root && -f "$root/packages/padiem-ai-core/padiem_ai_core/pc_work_metrics.py" ]]         && { source="$root/packages/padiem-ai-core/padiem_ai_core/pc_work_metrics.py"; break; }
    done
    [[ -n $source ]] || { say 'B14_SHARED_MODULE_MISSING'; return 1; }
    install -d -m 0755 -- "$package" || return 1
    [[ -e $package/__init__.py ]]       || printf '%s
' '"\"\"\"Deployment-staged canonical Core modules.\"\"\""' > "$package/__init__.py"
    install -m 0644 -- "$source" "$package/pc_work_metrics.py" || return 1
    say "B14_SHARED_MODULE=$source"
  fi
  # #6848: the platform imports more than one Core module now. Stage every
  # canonical module this tree lacks from the same staged release, so a forward
  # link and a rollback link both import cleanly.
  for module in conversation_bounds.py evidence_blocks.py tier_limits.py pc_tool_limits.py sensitive_redaction.py; do
    [[ -f $package/$module ]] && continue
    module_source=''
    for root in "$source_stage_dir/$resolved" "$source_stage_dir/$old" "$staged"; do
      [[ -n $root && -f "$root/packages/padiem-ai-core/padiem_ai_core/$module" ]]         && { module_source="$root/packages/padiem-ai-core/padiem_ai_core/$module"; break; }
    done
    [[ -n $module_source ]] || continue
    install -m 0644 -- "$module_source" "$package/$module" || return 1
    say "B14_SHARED_MODULE=$module SOURCE=$module_source"
  done
  chmod -R a+rX,go-w -- "$package" || return 1
  # #6828: the private-registry switch imports padiem_control_plane.models_registry
  # at boot, and the package is not otherwise in this tree. Stage the whole package
  # so a forward link and a rollback link both import it without a host PYTHONPATH.
  cp_package="$target/padiem_control_plane"
  if [[ ! -f $cp_package/models_registry.py ]]; then
    cp_source=''
    for root in "$source_stage_dir/$resolved" "$source_stage_dir/$old" "$staged"; do
      [[ -n $root && -f "$root/packages/padiem-control-plane/padiem_control_plane/models_registry.py" ]]         && { cp_source="$root/packages/padiem-control-plane/padiem_control_plane"; break; }
    done
    [[ -n $cp_source ]] || { say 'B14_CONTROL_PLANE_MISSING'; return 1; }
    rm -rf -- "$cp_package" || return 1
    cp -a -- "$cp_source" "$cp_package" || return 1
    find "$cp_package" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
    say "B14_CONTROL_PLANE=$cp_source"
  fi
  chmod -R a+rX,go-w -- "$cp_package" || return 1
}

b14_rollback_source() {  # The newest thing that is provably the previous code, or nothing.
  local candidate displaced='' base=${rollback_base[b14]:-}
  [[ -n $base ]] || return 1
  if [[ $base == path:* ]]; then printf '%s' "${base#path:}"; return 0; fi
  # Without a record the unit may still have run a hand copy, which this run displaced.
  if [[ ${rollback_from[b14]} == CHECKOUT ]]; then
    displaced=$(ls -1dt "$b14_app".displaced-* 2>/dev/null | head -1 || true)
  fi
  for candidate in "$source_stage_dir/$base/apps/korean-ai-platform" \
                   "$previous_dir/$base/apps/korean-ai-platform" \
                   "$displaced"; do
    [[ -n $candidate && -d $candidate ]] && { printf '%s' "$candidate"; return 0; }
  done
  return 1
}

deploy_b14() {
  local before_active=0
  if unit_running_or_restarting "$B14_UNIT"; then before_active=1; fi
  with_service_stopped "$B14_UNIT" B14 "$b14_port" || return 1
  link_b14_app "$staged/apps/korean-ai-platform" || return 1
  bash "$staged/deploy/host-com2/b14/install.sh" --reload || return 1
  assert_service_readable B14_LIVE "$staged/apps/korean-ai-platform" padiem-b14 || return 1
  if (( before_active )); then
    "$systemctl_bin" start "$B14_UNIT" || return 1
    wait_service_ready B14 "$B14_UNIT" "$b14_port" \
      "$python_bin" "$staged/deploy/host-com2/b14/health.py" --url "$b14_health_url"
  else
    say 'B14_START=SKIPPED_NOT_ACTIVE_BEFORE'
  fi
}

# Chat's live links point into a checkout, so its rollback is the previous
# checkout itself.
rollback_chat() {
  local previous="$previous_dir/${rollback_base[chat]:-}"
  if [[ -z ${rollback_base[chat]:-} ]]; then
    printf 'COM2_DEPLOY_CHAT_ROLLBACK=MANUAL PREVIOUS=UNKNOWN\n' >&2
    return 1
  fi
  [[ -d $previous/deploy/host-com2/chat ]] || { say 'CHAT_ROLLBACK=NO_PREVIOUS_CHECKOUT'; return 1; }
  # The failing unit waits in `activating` for its next Restart=always attempt,
  # where is-active is false. The helper stops it unconditionally and proves it
  # is gone, so no restart can fire while the installer swaps links one at a time.
  with_service_stopped "$CHAT_UNIT" CHAT_ROLLBACK "$chat_port" || return 1
  restart_stopped_at=$SECONDS
  bash "$previous/deploy/host-com2/chat/install.sh" \
    --apply --source-root "$previous" || return 1
  restart_installed_at=$SECONDS
  "$systemctl_bin" start "$CHAT_UNIT" || return 1
  wait_service_ready CHAT_ROLLBACK "$CHAT_UNIT" "$chat_port" \
    "$python_bin" "$previous/deploy/host-com2/chat/health.py" --url "$chat_health_url"
}

# P01's own installer snapshots the replaced app (#6442); rollback re-points the
# release link at that snapshot, exactly as deploy/host-com2/p01/README.md says.
rollback_p01() {
  # Only the snapshot this run's installer took is the release this run replaced.
  # The newest snapshot on disk may be one from an older run: re-pointing the app
  # at it would put an even older engine live. No snapshot from this run is a
  # failed rollback for a person to look at.
  local snapshot=$p01_run_snapshot
  if [[ -z $snapshot || ! -d $snapshot ]]; then
    say 'P01_ROLLBACK=NO_SNAPSHOT_FROM_THIS_RUN'
    if p01_app_unchanged; then
      # The installer stopped before it switched the app: the previous release is
      # still the live one, so only the unit needs to come back. Still reported
      # as a failed rollback — no snapshot of this run proves what it runs.
      say 'P01_ROLLBACK_APP_UNCHANGED=YES'
      "$systemctl_bin" start "$P01_UNIT" || return 1
      wait_service_ready P01_ROLLBACK "$P01_UNIT" "$p01_port" "$python_bin" \
        "$staged/deploy/host-com2/p01/health.py" --url "$p01_health_url" || true
    fi
    return 1
  fi
  with_service_stopped "$P01_UNIT" P01_ROLLBACK "$p01_port" || return 1
  # A snapshot taken before this existed may still be 0600; a rollback that
  # cannot be read is no rollback at all, so fix it and then prove it.
  chmod -R a+rX,u+w,go-w "$snapshot" || return 1
  assert_service_readable P01_ROLLBACK "$snapshot" padiem-p01 || return 1
  link_p01_app "$snapshot" || return 1
  "$systemctl_bin" start "$P01_UNIT" || return 1
  wait_service_ready P01_ROLLBACK "$P01_UNIT" "$p01_port" "$python_bin" "$staged/deploy/host-com2/p01/health.py" --url "$p01_health_url"
}

# $1 the tree P01 must run. A real app directory is displaced, never deleted.
link_p01_app() {
  local next="$p01_root/.app-rollback-$$" displaced=""
  ln -sfn "$1" "$next" || return 1
  if [[ -d $p01_root/app && ! -L $p01_root/app ]]; then
    install -d -m 0755 "$p01_root/releases" || { rm -f "$next"; return 1; }
    displaced=$(mktemp -d "$p01_root/releases/p01.displaced.XXXXXXXX") || { rm -f "$next"; return 1; }
    rmdir "$displaced" || { rm -f "$next"; return 1; }
    mv -T "$p01_root/app" "$displaced" || { rm -f "$next"; return 1; }
  fi
  if ! mv -Tf "$next" "$p01_root/app"; then
    [[ -z $displaced ]] || mv -T "$displaced" "$p01_root/app"
    rm -f "$next"
    return 1
  fi
}

rollback_b14() {
  local previous=UNKNOWN source
  if [[ -n ${rollback_base[b14]:-} ]]; then
    previous="$previous_dir/${rollback_base[b14]}/apps/korean-ai-platform"
  fi
  if source=$(b14_rollback_source); then
    with_service_stopped "$B14_UNIT" B14_ROLLBACK "$b14_port" || return 1
    link_b14_app "$source" || return 1
    "$systemctl_bin" start "$B14_UNIT" || return 1
    wait_service_ready B14_ROLLBACK "$B14_UNIT" "$b14_port" \
      "$python_bin" "$staged/deploy/host-com2/b14/health.py" --url "$b14_health_url"
    return
  fi
  # Nothing this script owns can put the code back, so say so instead of guessing.
  # A stopped unit is not a rollback either: bring it up on whatever the link holds.
  printf 'COM2_DEPLOY_B14_ROLLBACK=MANUAL PREVIOUS=%s\n' "$previous" >&2
  wait_service_down B14_ROLLBACK "$B14_UNIT" "$b14_port" || return 1
  "$systemctl_bin" start "$B14_UNIT" || return 1
  wait_service_ready B14_ROLLBACK "$B14_UNIT" "$b14_port" \
    "$python_bin" "$staged/deploy/host-com2/b14/health.py" --url "$b14_health_url" || true
  # Up or not, it runs the code this run put there: never report that as rolled back.
  return 1
}

# What a service actually runs, computed from the code itself.
#
# The queue links the Chat app tree, the Core package and the control plane into
# its root, so those modules are queue code even though they live under another
# app's path. #6794 made the pairing claim idempotent in apps/padiem-chat/app, and
# every deploy after it still reported queue:SKIP because service_for_path names
# only chat there. The Oracle mesh executor has the same shape: it stages kagent
# and the Core modules kagent imports, so a change to any of them has to move the
# process that does the reads (#6889 never reached it).
#
# The list comes from the imports themselves: every module reachable from the
# service's own tree at the deployed commit. A hand-written allowlist is the same
# bug one import later, so no path is spelled out by name here.
module_import_closure() {
  # $1 the commit, $2 the tree the service runs, $3... every "module=directory"
  # pair those modules may import from.
  "$python_bin" - "$ops_checkout" "$1" "${@:2}" <<'CLOSURE_PY'
import ast
import subprocess
import sys

sys.stdout.reconfigure(newline="\n")
repo, sha, entry = sys.argv[1], sys.argv[2], sys.argv[3].rstrip("/")
pairs = dict(argument.split("=", 1) for argument in sys.argv[4:])

GIT = ["git", "-C", repo]


def git(*args):
    done = subprocess.run(
        GIT + list(args), capture_output=True, text=True, encoding="utf-8", check=True
    )
    return done.stdout


tree = {
    line.strip()
    for line in git("ls-tree", "-r", "--name-only", sha).splitlines()
    if line.strip()
}

# The trees a module may belong to: the service's own, then each package it links.
roots = [entry] + [directory.rstrip("/") for directory in pairs.values()]


def candidates(base, parts):
    if not parts:
        return [base + "/__init__.py"] if base + "/__init__.py" in tree else []
    tail = "/".join(parts)
    found = [base + "/" + tail + ".py", base + "/" + tail + "/__init__.py"]
    for index in range(1, len(parts) + 1):
        found.append(base + "/" + "/".join(parts[:index]) + "/__init__.py")
    return [path for path in found if path in tree]


def resolve(path, module, level):
    """The files one import statement in `path` refers to."""
    parts = [part for part in (module or "").split(".") if part]
    holding = [root for root in roots if path.startswith(root + "/")]
    if not holding:
        return []
    root = max(holding, key=len)
    package = path[len(root) + 1:].split("/")[:-1]
    if level:
        keep = len(package) - (level - 1)
        if keep < 0:
            return []
        base = root + ("/" + "/".join(package[:keep]) if keep else "")
        return candidates(base, parts)
    if parts and parts[0] in pairs:
        return candidates(pairs[parts[0]].rstrip("/"), parts[1:])
    if root == entry and len(parts) == 1:
        return candidates(entry, parts)
    return []


def imports_of(path):
    try:
        node = ast.parse(git("show", "%s:%s" % (sha, path)))
    except (SyntaxError, ValueError):
        return []
    found = []
    for statement in ast.walk(node):
        if isinstance(statement, ast.Import):
            found.extend((alias.name, 0) for alias in statement.names)
        elif isinstance(statement, ast.ImportFrom):
            found.append((statement.module or "", statement.level))
            for alias in statement.names:
                name = (
                    "%s.%s" % (statement.module, alias.name)
                    if statement.module
                    else alias.name
                )
                found.append((name, statement.level))
    return found


# Every module the service runs: its own tree, never tests.
pending = sorted(
    path
    for path in tree
    if path.startswith(entry + "/")
    and path.endswith(".py")
    and "/tests/" not in path
    and not path.rsplit("/", 1)[-1].startswith("test_")
    and path.rsplit("/", 1)[-1] != "conftest.py"
)
seen = set()
while pending:
    path = pending.pop()
    if path in seen:
        continue
    seen.add(path)
    for module, level in imports_of(path):
        for target in resolve(path, module, level):
            if target not in seen:
                pending.append(target)

for path in sorted(seen):
    print(path)
CLOSURE_PY
}

# The queue's own root is its app tree; what it links in comes from the imports.
queue_import_closure() {
  module_import_closure "$1" apps/padiem-mesh-queue \
    app=apps/padiem-chat/app \
    padiem_ai_core=packages/padiem-ai-core/padiem_ai_core \
    padiem_control_plane=packages/padiem-control-plane/padiem_control_plane
}

# The executor runs kagent, which imports the Core package.
executor_import_closure() {
  module_import_closure "$1" apps/korean-ai-code-agent/src/kagent \
    kagent=apps/korean-ai-code-agent/src/kagent \
    padiem_ai_core=packages/padiem-ai-core/padiem_ai_core \
    padiem_agent=packages/padiem-ai-core/padiem_agent
}

# The Oracle mesh executor (`padiem-oracle-mesh-executor`) used to run from
# /opt/padiem/oracle-mesh/kagent-src, a copy of this repository taken by hand on
# 11-01 that no deploy ever touched: #6889's kagent fix never reached the process
# that performs the reads, and the lane kept refusing `$` node ids. The tree is a
# commit directory now, with the PYTHONPATH path the unit already names pointing
# at it, the same shape P01 and B14 use.
#
# $1 the tree to copy from, $2 the release directory to build, $3 the tree to
# carry padiem_agent forward from.
stage_executor_code() {
  local source=$1 target=$2 preserve=$3
  [[ -d $source/apps/korean-ai-code-agent/src/kagent ]] \
    || { say "EXECUTOR_SOURCE_MISSING PATH=$source"; return 1; }
  command -v -- rsync >/dev/null 2>&1 || { say 'EXECUTOR_RSYNC_MISSING'; return 1; }
  install -d -m 0755 -- "$target" || return 1
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$source/apps/korean-ai-code-agent/src/kagent/" "$target/kagent/" || return 1
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$source/packages/padiem-ai-core/padiem_ai_core/" "$target/padiem_ai_core/" || return 1
  # padiem_agent is not tracked here. It is carried forward from the tree the
  # unit runs today; inventing one would be worse than keeping the last copy.
  if [[ -d $preserve/padiem_agent ]]; then
    rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
      "$preserve/padiem_agent/" "$target/padiem_agent/" || return 1
    say "EXECUTOR_PRESERVED=padiem_agent FROM=$preserve"
  else
    say 'EXECUTOR_PRESERVED=padiem_agent MISSING'
  fi
  chmod -R a+rX,go-w -- "$target" || return 1
  say "EXECUTOR_STAGED=$target"
}

# The link is the deployment. A directory the operator copied by hand is
# displaced, never deleted: it is the rollback copy.
link_executor_source() {
  local target=$1 displaced
  [[ -d $target ]] || { say "EXECUTOR_SOURCE_MISSING PATH=$target"; return 1; }
  if [[ ! -L $executor_src && -d $executor_src ]]; then
    displaced="${executor_src}.displaced-$(date +%Y%m%dT%H%M%S)"
    mv -- "$executor_src" "$displaced" || { say 'EXECUTOR_DISPLACE_FAILED'; return 1; }
    say "EXECUTOR_OPERATOR_COPY=$displaced"
  fi
  ln -sfn -- "$target" "$executor_src" || return 1
  say "EXECUTOR_LINK=$target"
}

# The executor is poll-only and has no listening port. Check the process systemd
# actually started rather than importing with the deploy script's Python, which
# need not have the service's venv or environment.
executor_process_alive() {
  local pid
  unit_active "$EXECUTOR_UNIT" || return 1
  pid=$("$systemctl_bin" show -p MainPID --value "$EXECUTOR_UNIT" 2>/dev/null) || return 1
  [[ $pid =~ ^[1-9][0-9]*$ ]]
}

# A module that imports cleanly can still die after the import. One traceback in
# the journal since this start is a verdict, never retried.
executor_no_traceback() {
  local since=$1 count
  count=$("$journalctl_bin" -u "$EXECUTOR_UNIT" --since "@$since" --no-pager 2>/dev/null \
    | grep -c 'Traceback (most recent call last)' || true)
  say "EXECUTOR_TRACEBACKS=${count:-0}"
  [[ ${count:-0} == 0 ]]
}

executor_rollback_source() {
  local candidate displaced='' base=${rollback_base[executor]:-}
  [[ -n $base ]] || return 1
  if [[ $base == path:* ]]; then printf '%s' "${base#path:}"; return 0; fi
  if [[ ${rollback_from[executor]} == CHECKOUT ]]; then
    displaced=$(ls -1dt "$executor_src".displaced-* 2>/dev/null | head -1 || true)
  fi
  for candidate in "$executor_releases/$base" "$displaced"; do
    [[ -n $candidate && -d $candidate ]] && { printf '%s' "$candidate"; return 0; }
  done
  return 1
}

# The link is the deployment, so the link is also the deployment evidence. 11-06
# 22:28 the executor rolled back to a displaced copy, the ops checkout still
# moved to that commit, and the empty old..new diff then skipped the executor:
# the process kept running code no deploy had installed (#7028). Compare what
# the unit actually runs, the way P01 does, instead of trusting the checkout.
#
# 0 the unit runs the commit this checkout recorded as deployed; 1 it runs
# something else, or that cannot be proven (missing, broken, unreadable); 2 no
# executor tree on this host, so there is nothing to compare.
executor_matches_previous_release() {
  local actual
  if [[ ! -L $executor_src && ! -e $executor_src ]]; then
    return 2
  fi
  [[ -L $executor_src ]] || return 1
  actual=$(readlink -f -- "$executor_src") || return 1
  [[ -d $actual ]] || return 1
  [[ $actual == "$executor_releases/$old" ]]
}

# Chat and B14 have the executor's shape: the link is the deployment. 11-07
# 05:38 the Chat unit rolled back to previous/7b638c11 while the checkout still
# moved to 80be22ee; only Chat's three changed files happened to select it. The
# running code is what a deploy must compare, never the checkout alone.
#
# 0 the link points at this checkout's recorded release; 1 another commit, a
# broken link, or a tree this script cannot prove; 2 no tree on this host.
chat_matches_previous_release() {
  local actual expected
  if [[ ! -L $chat_app && ! -e $chat_app ]]; then
    return 2
  fi
  [[ -L $chat_app ]] || return 1
  actual=$(readlink -f -- "$chat_app") || return 1
  [[ -d $actual ]] || return 1
  # Compare real paths on both sides, so the same mirror reached through
  # another symlinked root is that release, not an unprovable tree.
  expected=$(readlink -f -- "$source_stage_dir/$old/apps/padiem-chat/app" 2>/dev/null)
  [[ -n $expected ]] && [[ $actual == "$expected" ]] && return 0
  expected=$(readlink -f -- "$previous_dir/$old/apps/padiem-chat/app" 2>/dev/null)
  [[ -n $expected ]] && [[ $actual == "$expected" ]]
}

# The queue is a mirror, not a link: stage_queue_code rsyncs the tree into
# $queue_root, so "is the running copy this commit" can only be answered by
# comparing the files. Only the code the repository ships is compared — the
# root also holds runtime state (the database, queue.env, secrets, backups)
# that the deploy deliberately never touches. A file that is missing in the
# running copy, or differs, means the host is behind this commit.
queue_matches_target() {
  local actual temp item rel result=0 present=0
  # Test the configured path before resolving it: `readlink -f` fails when a
  # parent directory is absent, and that must read as "not installed" rather
  # than as an unverifiable tree (the plan would otherwise redeploy the queue
  # on every documentation-only commit).
  [[ -d $queue_root ]] || return 2
  actual=$(readlink -f -- "$queue_root") || return 2
  # A host with no mirror at all is "not installed", exactly like the other
  # services: the plan must not turn an absent tree into a redeploy of every
  # commit. A tree that is not an install either — the installer always links
  # the shared modules into the root and the unit always runs service.py — is
  # the same answer, not a stale copy. Without this check a partial or foreign
  # directory was reported as "behind" and every documentation-only plan turned
  # into queue:WOULD_DEPLOY (measured 2026-11-09).
  [[ -d $actual ]] || return 2
  [[ -e $actual/app && -e $actual/padiem_ai_core && -e $actual/service.py ]] || return 2
  temp=$(mktemp -d) || return 1
  if ! "$git_bin" -C "$ops_checkout" archive "$resolved" apps/padiem-mesh-queue       | tar -x -C "$temp"; then
    rm -rf -- "$temp"
    return 1
  fi
  while IFS= read -r rel; do
    [[ -n $rel ]] || continue
    case "$rel" in
      # Tests, docs and the installer-managed root copies are not the running
      # service code; the deploy handles them separately.
      tests/*|*/tests/*|*.md|deploy/host-com2/*) continue ;;
    esac
    if [[ ! -f $actual/$rel ]]; then
      continue
    fi
    present=$((present + 1))
    if ! cmp -s -- "$temp/apps/padiem-mesh-queue/$rel" "$actual/$rel"; then
      say "QUEUE_RUNNING_CODE_DIFF=$rel"
      result=1
      break
    fi
  done < <(cd "$temp/apps/padiem-mesh-queue" && find . -type f -printf '%P
' 2>/dev/null)
  rm -rf -- "$temp"
  if (( result == 0 )) && (( present == 0 )); then
    return 2
  fi
  return "$result"
}

b14_matches_previous_release() {
  local actual expected
  if [[ ! -L $b14_app && ! -e $b14_app ]]; then
    return 2
  fi
  [[ -L $b14_app ]] || return 1
  actual=$(readlink -f -- "$b14_app") || return 1
  [[ -d $actual ]] || return 1
  expected=$(readlink -f -- "$source_stage_dir/$old/apps/korean-ai-platform" 2>/dev/null)
  [[ -n $expected ]] && [[ $actual == "$expected" ]] && return 0
  expected=$(readlink -f -- "$previous_dir/$old/apps/korean-ai-platform" 2>/dev/null)
  [[ -n $expected ]] && [[ $actual == "$expected" ]]
}

# The executor's unit was the one deployment input with no source in this
# repository: a change meant editing /etc/systemd/system by hand and nothing
# recorded what the host ran (#6892 follow-up). deploy/host-com2/oracle-mesh
# holds the example, and this step compares it with the installed unit. The
# installed unit may carry host settings this repository does not know, so the
# default is to report the drifting directives and change nothing; copying needs
# PADIEM_COM2_EXECUTOR_UNIT_SYNC=1. executor.env is never read or written.
EXECUTOR_UNIT_EXAMPLE=deploy/host-com2/oracle-mesh/padiem-oracle-mesh-executor.service.example

executor_unit_directives() {
  # $1 a unit file: one directive per line, sections and comments dropped, so a
  # moved block or a reworded comment is not drift.
  sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
    -e '/^[#;]/d' -e '/^\[/d' -e '/^$/d' -- "$1"
}

executor_unit_drift_keys() {
  # $1 the example, $2 the installed unit: the directive names whose value
  # differs, or that only one side carries.
  local differing
  differing=$( { diff <(executor_unit_directives "$1" | sort) \
                     <(executor_unit_directives "$2" | sort) || true; } \
             | sed -n 's/^[<>][[:space:]]//p' ) || true
  printf '%s' "$differing" | cut -d= -f1 | sort -u | paste -sd, -
}

sync_executor_unit_file() {
  # $1 the staged tree, $2 the commit a backup is named after.
  local source=$1 sha=$2 example target drift
  example="$source/$EXECUTOR_UNIT_EXAMPLE"
  target="$executor_unit_dir/$EXECUTOR_UNIT"
  [[ -f $example ]] || { say 'EXECUTOR_UNIT_EXAMPLE=MISSING'; return 0; }
  if [[ ! -f $target ]]; then
    say 'EXECUTOR_UNIT_DRIFT=YES:NOT_INSTALLED'
  else
    if cmp -s -- "$example" "$target"; then
      say 'EXECUTOR_UNITS=SAME'
      return 0
    fi
    drift=$(executor_unit_drift_keys "$example" "$target")
    # An identical directive set with different bytes is layout or comments.
    say "EXECUTOR_UNIT_DRIFT=YES:${drift:-COMMENT_OR_LAYOUT}"
  fi
  if [[ $executor_unit_sync != 1 ]]; then
    say 'EXECUTOR_UNITS=CONFIRM_ONLY'
    return 0
  fi
  if [[ -e $target ]]; then
    # The copy this deploy replaces is the only way back; a re-run of the same
    # commit keeps the first backup.
    if [[ ! -e $target.bak-$sha ]]; then
      cp -p -- "$target" "$target.bak-$sha" \
        || { say 'EXECUTOR_UNIT_BACKUP_FAILED'; return 1; }
    fi
    # cp into an existing file keeps that file's mode and owner.
    cp -- "$example" "$target" || { say 'EXECUTOR_UNIT_COPY_FAILED'; return 1; }
  else
    install -m 0644 -- "$example" "$target" \
      || { say 'EXECUTOR_UNIT_COPY_FAILED'; return 1; }
  fi
  "$systemctl_bin" daemon-reload || { say 'EXECUTOR_UNIT_RELOAD_FAILED'; return 1; }
  say "EXECUTOR_UNITS=UPDATED:$EXECUTOR_UNIT"
}

# $1 a service, $2 an installed file, $3 this run's commit: the commit whose backup holds
# the file as the last good release had it. When an earlier run was cut off, the backup
# this run took is already that run's copy, so the oldest unconfirmed one wins.
unit_backup_sha() {
  local sha
  for sha in ${tried_chain[$1]:-}; do
    if [[ -f $2.bak-$sha ]]; then printf '%s' "$sha"; return 0; fi
  done
  printf '%s' "$3"
}

restore_executor_unit_file() {
  # $1 the commit whose install is being rolled back. Only a deploy that copied
  # the unit has a backup to put back.
  local sha target="$executor_unit_dir/$EXECUTOR_UNIT"
  sha=$(unit_backup_sha executor "$target" "$1")
  if [[ ! -f $target.bak-$sha ]]; then
    say 'EXECUTOR_UNITS_ROLLBACK=NONE'
    return 0
  fi
  if [[ -e $target ]]; then
    cp -- "$target.bak-$sha" "$target" \
      || { say 'EXECUTOR_UNIT_RESTORE_FAILED'; return 1; }
  else
    cp -p -- "$target.bak-$sha" "$target" \
      || { say 'EXECUTOR_UNIT_RESTORE_FAILED'; return 1; }
  fi
  "$systemctl_bin" daemon-reload || { say 'EXECUTOR_UNIT_ROLLBACK_RELOAD_FAILED'; return 1; }
  say "EXECUTOR_UNITS_ROLLBACK=RESTORED:$EXECUTOR_UNIT"
}

deploy_executor() {
  local target="$executor_releases/$resolved" preserve before_active=0 started
  if unit_running_or_restarting "$EXECUTOR_UNIT"; then before_active=1; fi
  with_service_stopped "$EXECUTOR_UNIT" EXECUTOR || return 1
  preserve=$(readlink -f -- "$executor_src" 2>/dev/null || true)
  stage_executor_code "$staged" "$target" "$preserve" || return 1
  link_executor_source "$target" || return 1
  assert_service_readable EXECUTOR_LIVE "$target" "$read_check_user" || return 1
  # Reported by default; only PADIEM_COM2_EXECUTOR_UNIT_SYNC=1 replaces the unit.
  sync_executor_unit_file "$staged" "$resolved" || return 1
  if (( before_active )); then
    started=$(date +%s)
    "$systemctl_bin" start "$EXECUTOR_UNIT" || return 1
    wait_unit_active EXECUTOR "$EXECUTOR_UNIT" || return 1
    wait_for_health EXECUTOR executor_process_alive || return 1
    executor_no_traceback "$started" || return 1
  else
    say 'EXECUTOR_START=SKIPPED_NOT_ACTIVE_BEFORE'
  fi
}

rollback_executor() {
  local target started
  with_service_stopped "$EXECUTOR_UNIT" EXECUTOR_ROLLBACK || return 1
  if target=$(executor_rollback_source); then
    link_executor_source "$target" || return 1
  else
    say 'EXECUTOR_ROLLBACK=NO_PREVIOUS_COPY'
    restore_executor_unit_file "$resolved" || return 1
    "$systemctl_bin" start "$EXECUTOR_UNIT" || return 1
    return 1
  fi
  # A deploy that copied the unit left the copy it replaced.
  restore_executor_unit_file "$resolved" || return 1
  started=$(date +%s)
  "$systemctl_bin" start "$EXECUTOR_UNIT" || return 1
  wait_unit_active EXECUTOR_ROLLBACK "$EXECUTOR_UNIT" || return 1
  wait_for_health EXECUTOR_ROLLBACK executor_process_alive || return 1
  executor_no_traceback "$started"
}


# The queue keeps its database, environment, venv and secrets on the host; only its
# code comes from the mirror, with the excludes its own installer uses.
stage_queue_code() {
  # $1 the queue tree to mirror, $2 the root the shared-module links point into.
  # Forward deploys link the NEW release; a rollback links the tree it is
  # putting back (12-22 06:44 incident: the rollback staged the old queue tree
  # but left the links on the new release, so the old code imported the new
  # shared modules and the service died — see queue_rollback_source).
  local source=$1 link_root=${2:-$staged}
  [[ -d $source ]] || { say "QUEUE_SOURCE_MISSING PATH=$source"; return 1; }
  [[ -d $queue_root ]] || { say "QUEUE_ROOT_MISSING PATH=$queue_root"; return 1; }
  queue_link_targets_present "$link_root" || { say "QUEUE_LINK_ROOT_MISSING PATH=$link_root"; return 1; }
  command -v -- rsync >/dev/null 2>&1 || { say 'QUEUE_RSYNC_MISSING'; return 1; }
    # The installer owns backup.sh, health_check.sh and provision_service_secret.sh
    # at the queue root (deploy/ in the tree). Excluding them keeps a code mirror
    # from deleting the files the backup and health units execute.
  rsync -a --delete \
    --exclude /src --exclude /pc-outputs --exclude venv --exclude '__pycache__' \
    --exclude '*.sqlite3*' --exclude 'queue.env' --exclude 'service-secret.txt' \
    --exclude 'ownership-map.json' --exclude 'watch-read-secret.txt' \
    --exclude /backup.sh --exclude /health_check.sh --exclude /provision_service_secret.sh \
    --exclude '*.bak-*' \
    "$source/" "$queue_root/" || return 1
  # The systemd health timer runs the installer-managed root-level copy.
  install -m 0755 "$queue_root/deploy/health_check.sh" "$queue_root/health_check.sh" || return 1
  # The rules the queue shares with Chat have one implementation: the modules are
  # linked into the mirror, never copied, exactly as the queue's installer does.
  ln -sfn "$link_root/apps/padiem-chat/app" "$queue_root/app" || return 1
  ln -sfn "$link_root/packages/padiem-ai-core/padiem_ai_core" "$queue_root/padiem_ai_core" || return 1
  ln -sfn "$link_root/packages/padiem-control-plane/padiem_control_plane" \
    "$queue_root/padiem_control_plane" || return 1
  if [[ ${EUID} -eq 0 ]]; then
    chown -R -- "$queue_account" "$queue_root" 2>/dev/null || true
  fi
  say "QUEUE_STAGED=$source LINK_ROOT=$link_root"
}

# install.sh owns four files the code mirror never writes: the queue's main unit,
# its health unit and timer, and provision_service_secret.sh. stage_queue_code
# excludes the installer's copies on purpose, so a change to any of them on main
# used to leave the installed file at whatever the last hand run wrote (#7012
# fixed health_check.sh the same way). State and environment files — queue.env,
# service-secret.txt, the database — are never read or written here.
queue_installer_target() {
  # $1 one name from QUEUE_INSTALLER_FILES; the installed path it belongs at.
  case "$1" in
    provision_service_secret.sh) printf '%s\n' "$queue_root/$1" ;;
    *) printf '%s\n' "$queue_unit_dir/$1" ;;
  esac
}

queue_unit_changed() {
  # $1 a queued installer file name. Only a unit needs a daemon-reload.
  case "$1" in
    *.service|*.timer) return 0 ;;
  esac
  return 1
}

sync_queue_installer_files() {
  # $1 the staged queue tree, $2 the commit a backup is named after.
  local source=$1 sha=$2 name path target mode
  local -a updated=()
  local reload=0
  for name in "${QUEUE_INSTALLER_FILES[@]}"; do
    path="$source/deploy/$name"
    target=$(queue_installer_target "$name")
    # A smaller operator tree simply does not carry the file.
    [[ -f $path ]] || continue
    if [[ -f $target ]] && cmp -s -- "$path" "$target"; then continue; fi
    if [[ -e $target ]]; then
      # The copy this deploy replaces is the only way back. The first backup of a
      # commit is the state before it was ever installed, so a re-run keeps it.
      if [[ ! -e $target.bak-$sha ]]; then
        cp -p -- "$target" "$target.bak-$sha" \
          || { say "QUEUE_UNITS_BACKUP_FAILED=$name"; return 1; }
      fi
      # cp into an existing file keeps that file's mode and owner.
      cp -- "$path" "$target" || { say "QUEUE_UNITS_COPY_FAILED=$name"; return 1; }
    else
      case $name in
        *.sh) mode=0755 ;;
        *) mode=0644 ;;
      esac
      install -m "$mode" -- "$path" "$target" \
        || { say "QUEUE_UNITS_COPY_FAILED=$name"; return 1; }
    fi
    updated+=("$name")
    if queue_unit_changed "$name"; then reload=1; fi
  done
  if (( reload )); then
    "$systemctl_bin" daemon-reload || { say 'QUEUE_UNITS_RELOAD_FAILED'; return 1; }
  fi
  if (( ${#updated[@]} )); then
    say "QUEUE_UNITS=UPDATED:$(IFS=,; printf '%s' "${updated[*]}")"
  else
    say 'QUEUE_UNITS=SAME'
  fi
}

restore_queue_installer_files() {
  # $1 the commit whose install is being rolled back. Only the files that deploy
  # replaced come back; one it created stays, because the host had none before.
  local sha name target restored=0 reload=0
  for name in "${QUEUE_INSTALLER_FILES[@]}"; do
    target=$(queue_installer_target "$name")
    sha=$(unit_backup_sha queue "$target" "$1")
    [[ -f $target.bak-$sha ]] || continue
    if [[ -e $target ]]; then
      # Same rule as the copy: the installed mode and owner stay as they are.
      cp -- "$target.bak-$sha" "$target" \
        || { say "QUEUE_UNITS_RESTORE_FAILED=$name"; return 1; }
    else
      cp -p -- "$target.bak-$sha" "$target" \
        || { say "QUEUE_UNITS_RESTORE_FAILED=$name"; return 1; }
    fi
    restored=$((restored + 1))
    if queue_unit_changed "$name"; then reload=1; fi
  done
  if (( reload )); then
    "$systemctl_bin" daemon-reload || { say 'QUEUE_UNITS_ROLLBACK_RELOAD_FAILED'; return 1; }
  fi
  if (( restored )); then
    say "QUEUE_UNITS_ROLLBACK=RESTORED:$restored"
  else
    say 'QUEUE_UNITS_ROLLBACK=NONE'
  fi
}

queue_rollback_source() {
  local candidate base=${rollback_base[queue]:-}
  [[ -n $base ]] || return 1
  for candidate in "$source_stage_dir/$base/apps/padiem-mesh-queue" \
                   "$previous_dir/$base/apps/padiem-mesh-queue"; do
    [[ -d $candidate ]] && { printf '%s' "$candidate"; return 0; }
  done
  return 1
}

# The three shared-module links the queue tree carries, relative to a release
# root. Forward and back they must name the same tree the queue code came from.
QUEUE_LINKS=(
  "app:apps/padiem-chat/app"
  "padiem_ai_core:packages/padiem-ai-core/padiem_ai_core"
  "padiem_control_plane:packages/padiem-control-plane/padiem_control_plane"
)

# $1 a release root. True when every shared-module link target exists there.
queue_link_targets_present() {
  local root=$1 entry
  for entry in "${QUEUE_LINKS[@]}"; do
    [[ -d $root/${entry#*:} ]] || { say "QUEUE_LINK_TARGET_MISSING PATH=$root/${entry#*:}"; return 1; }
  done
}

# 12-22 06:44: a queue tree that could not import took the PC lane down. The
# proof imports the NEW tree the way the unit will run it, before the live
# service is touched:
#   * a throwaway directory gets a copy of the new queue tree and the three
#     shared-module links, in the same shape stage_queue_code gives the root;
#   * the unit's environment is read from queue.env (parsed, never executed and
#     never printed), and only THEN PYTHONPATH is set to the throwaway tree —
#     queue.env carries PYTHONPATH=<queue root>, which would otherwise put the
#     running (old) code first and prove nothing;
#   * the import runs as the unit's account, from the throwaway tree, with the
#     unit's venv; service.__file__ must resolve inside the throwaway tree;
#   * importing opens no database and binds no port (service.py only does that
#     under __main__), and nothing outside the throwaway tree is written.
# Only the throwaway tree is removed afterwards.
# A host without the queue installed yet (no venv, no queue.env) has nothing to
# protect: the proof reports that and the deploy proceeds, exactly like the other
# queue legs that only act on an installed service.
queue_import_proof() {
  # $1 the staged queue tree, $2 the shared-module link root.
  local source=$1 link_root=$2 probe status=0 entry run_as=()
  local venv_python="$queue_root/venv/bin/python" env_file="$queue_root/queue.env"
  if [[ ! -x $venv_python || ! -f $env_file ]]; then
    say 'QUEUE_IMPORT_PROOF=SKIPPED reason=QUEUE_NOT_INSTALLED'
    return 0
  fi
  [[ -d $source ]] || { say 'QUEUE_IMPORT_PROOF=FAIL reason=SOURCE_MISSING'; return 1; }
  queue_link_targets_present "$link_root" \
    || { say 'QUEUE_IMPORT_PROOF=FAIL reason=LINK_TARGET_MISSING'; return 1; }
  probe=$(mktemp -d "${TMPDIR:-/tmp}/padiem-queue-import-proof.XXXXXX") \
    || { say 'QUEUE_IMPORT_PROOF=FAIL reason=NO_TMPDIR'; return 1; }
  chmod 0755 "$probe" || status=1
  (( status )) || mkdir -m 0755 "$probe/tree" || status=1
  (( status )) || cp -a -- "$source/." "$probe/tree/" || status=1
  if (( ! status )); then
    for entry in "${QUEUE_LINKS[@]}"; do
      rm -rf -- "$probe/tree/${entry%%:*}"
      ln -s -- "$link_root/${entry#*:}" "$probe/tree/${entry%%:*}" || status=1
    done
    chmod -R a+rX "$probe/tree" || status=1
  fi
  if (( status )); then
    say 'QUEUE_IMPORT_PROOF=FAIL reason=PROBE_TREE'
    rm -rf -- "$probe"
    return 1
  fi
  if [[ ${EUID} -eq 0 ]] && getent passwd -- "$queue_account" >/dev/null 2>&1; then
    # Absolute: the launcher runs with the unit's PATH, which has no sbin.
    run_as=("$(command -v runuser)" -u "$queue_account" --)
  fi
  "$python_bin" - "$env_file" "$probe/tree" "$venv_python" "${run_as[@]}" \
    >"$probe/out.log" 2>&1 <<'PROOF_PY' || status=$?
import os
import subprocess
import sys

env_file, tree, venv_python, *run_as = sys.argv[1:]
env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/", "LANG": "C.UTF-8"}
# systemd EnvironmentFile shape: KEY=VALUE, optional quotes, # comments.
with open(env_file, encoding="utf-8") as handle:
    for raw in handle:
        line = raw.strip()
        if not line or line.startswith(("#", ";")) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        env[key] = value
# After the environment file, never before: its PYTHONPATH names the live root.
env["PYTHONPATH"] = tree
env["PYTHONDONTWRITEBYTECODE"] = "1"
check = (
    "import os, sys\n"
    "import service\n"
    "tree = os.path.realpath(sys.argv[1])\n"
    "where = os.path.realpath(os.path.dirname(service.__file__))\n"
    "if where != tree:\n"
    "    print('QUEUE_IMPORT_PROOF_WRONG_TREE')\n"
    "    raise SystemExit(4)\n"
    "app = sys.modules.get('app')\n"
    "if app is not None and getattr(app, '__file__', None):\n"
    "    expected = os.path.realpath(os.path.join(tree, 'app'))\n"
    "    if os.path.realpath(os.path.dirname(app.__file__)) != expected:\n"
    "        print('QUEUE_IMPORT_PROOF_WRONG_APP')\n"
    "        raise SystemExit(5)\n"
    "print('QUEUE_IMPORT_PROOF_IMPORTED')\n"
)
result = subprocess.run(
    [*run_as, venv_python, "-c", check, tree], cwd=tree, env=env, timeout=120, check=False
)
raise SystemExit(result.returncode)
PROOF_PY
  if (( status == 0 )) && grep -qx 'QUEUE_IMPORT_PROOF_IMPORTED' "$probe/out.log"; then
    say "QUEUE_IMPORT_PROOF=PASS TREE=$source ACCOUNT=${run_as[2]:-current}"
    rm -rf -- "$probe"
    return 0
  fi
  say "QUEUE_IMPORT_PROOF=FAIL TREE=$source rc=$status"
  [[ -s $probe/out.log ]] && tail -c 2000 "$probe/out.log" >&2
  rm -rf -- "$probe"
  return 1
}

# 12-22 06:44 after-action: a queue restart that comes back "healthy" is not the
# contract. The contract the CTO confirmed: a PC's mesh presence beat
# (mesh_device_presence.received_at, UTC ISO) newer than the moment the queue
# restarted, within 300 s (measured 110 s). The beat lives in the QUEUE database
# (queue.env MESH_QUEUE_DB_PATH): the Chat database carries an empty table of the
# same name, which is why reading it always ended "unverifiable".
# Read-only: the database opens mode=ro; the SQL selects only MAX(received_at),
# never a device id, and nothing is printed but one word and a reason.
QUEUE_PRESENCE_WAIT=${PADIEM_COM2_QUEUE_PRESENCE_WAIT:-300}
QUEUE_PRESENCE_BEFORE=${PADIEM_COM2_QUEUE_PRESENCE_BEFORE:-180}
QUEUE_PRESENCE_POLL=${PADIEM_COM2_QUEUE_PRESENCE_POLL:-10}

# $1 the epoch second the queue restarted, $2 the epoch second the deploy began
# to stop it. One line on stdout, "<WORD> reason=<reason>":
#   PASS reason=beat_after_restart
#   UNVERIFIABLE reason=queue_not_restarted|queue_env_missing|no_beat_before_deploy
#       nothing can be proven (no PC beat in the 180 s before the deploy)
#   FAIL reason=no_beat_after_restart   PCs were there before, none came back
#   FAIL reason=queue_db_unreadable|presence_table_missing|queue_db_path_missing
#       the queue's own database could not be read for the whole wait
queue_presence_check() {
  local restarted_at=$1 before_at=${2:-$1} state reason deadline
  if [[ ! $restarted_at =~ ^[1-9][0-9]*$ ]]; then
    printf 'UNVERIFIABLE reason=queue_not_restarted'; return 0
  fi
  [[ $before_at =~ ^[1-9][0-9]*$ ]] || before_at=$restarted_at
  if [[ ! -f $queue_root/queue.env ]]; then
    printf 'UNVERIFIABLE reason=queue_env_missing'; return 0
  fi
  deadline=$((SECONDS + QUEUE_PRESENCE_WAIT))
  while :; do
    state=$("$python_bin" - "$queue_root/queue.env" "$queue_root/queue.sqlite3" \
      "$restarted_at" "$before_at" "$QUEUE_PRESENCE_BEFORE" 2>/dev/null <<'PRESENCE_PY'
import datetime as dt
import sqlite3
import sys
import urllib.parse

env_file, default_db = sys.argv[1], sys.argv[2]
restarted_at, before_at, before = int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
db = default_db  # the service's own default when queue.env names none
try:
    with open(env_file, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if line.startswith("MESH_QUEUE_DB_PATH="):
                db = line.split("=", 1)[1].strip().strip("'\"")
except OSError:
    print("DB_UNREADABLE")
    raise SystemExit(0)
if not db:
    print("DB_PATH_MISSING")
    raise SystemExit(0)
try:
    con = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(db), uri=True)
    try:
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        try:
            row = con.execute("SELECT MAX(received_at) FROM mesh_device_presence").fetchone()
        except sqlite3.OperationalError as error:
            if "no such table" not in str(error):
                raise
            print("TABLE_MISSING")
            raise SystemExit(0)
    finally:
        con.close()
except sqlite3.Error:
    print("DB_UNREADABLE")
    raise SystemExit(0)
newest = row[0] if row else None
if not isinstance(newest, str) or not newest:
    print("NO_BEAT_BEFORE")
    raise SystemExit(0)
try:
    newest_ts = dt.datetime.fromisoformat(newest.replace("Z", "+00:00"))
except ValueError:
    print("NO_BEAT_BEFORE")
    raise SystemExit(0)
if newest_ts.tzinfo is None:
    newest_ts = newest_ts.replace(tzinfo=dt.timezone.utc)
def moment(second):
    return dt.datetime.fromtimestamp(second, dt.timezone.utc)
if newest_ts >= moment(restarted_at):
    print("PASS")
elif newest_ts >= moment(before_at - before):
    print("WAITING")  # PCs were talking just before the deploy: the wait decides
else:
    print("NO_BEAT_BEFORE")
PRESENCE_PY
    ) || state=DB_UNREADABLE
    case $state in
      PASS) printf 'PASS reason=beat_after_restart'; return 0 ;;
      NO_BEAT_BEFORE) printf 'UNVERIFIABLE reason=no_beat_before_deploy'; return 0 ;;
      WAITING) reason=no_beat_after_restart ;;
      TABLE_MISSING) reason=presence_table_missing ;;
      DB_PATH_MISSING) reason=queue_db_path_missing ;;
      *) reason=queue_db_unreadable ;;
    esac
    if (( SECONDS >= deadline )); then
      printf 'FAIL reason=%s' "$reason"
      return 0
    fi
    sleep "$QUEUE_PRESENCE_POLL"
  done
}

deploy_queue() {
  local before_active=0
  if unit_running_or_restarting "$QUEUE_UNIT"; then before_active=1; fi
  # Beside the running queue, not after its stop: nothing writes the mirror between here and
  # there, and a tree the queue's account cannot read must never take the live queue down.
  assert_service_readable QUEUE_SOURCE "$staged/apps/padiem-mesh-queue" "$queue_account" \
    || { say 'QUEUE_PRECHECK=FAILED SERVICE_UNTOUCHED=YES'; return "$deploy_untouched_rc"; }
  restart_checked_at=$SECONDS
  # The import proof runs BEFORE the service is stopped (it touches no service,
  # no database, no port): a tree that cannot import must never take the live
  # queue down. The proof is the same venv + PYTHONPATH the unit uses, against
  # the staged tree with the link root it would get.
  queue_import_proof "$staged/apps/padiem-mesh-queue" "$staged" \
    || { say 'QUEUE_PRECHECK=FAILED SERVICE_UNTOUCHED=YES'; return "$deploy_untouched_rc"; }
  say 'QUEUE_PRECHECK=PASS'
  restart_prepared_at=$SECONDS
  # The presence check's "before" window ends here, when the live queue is stopped.
  queue_stopped_at=$(date +%s)
  with_service_stopped "$QUEUE_UNIT" QUEUE || return 1
  restart_stopped_at=$SECONDS
  stage_queue_code "$staged/apps/padiem-mesh-queue" "$staged" || return 1
  # The units and the secret provisioner install.sh installs follow the same
  # commit as the code; only what differs is copied, and only a changed unit
  # reloads systemd.
  sync_queue_installer_files "$staged/apps/padiem-mesh-queue" "$resolved" || return 1
  # #6898's kit installs the backup script and its timer units from the mirror.
  # It never starts, enables or restarts anything and never opens the queue
  # database; running it here keeps the host's backup copy on the code that
  # just landed, right after the queue's own tree is staged.
  bash "$staged/deploy/host-com2/mesh-queue-backup/install.sh" --apply || return 1
  restart_installed_at=$SECONDS
  if (( before_active )); then
    # The presence beat is judged against the moment the new process came up.
    queue_restarted_at=$(date +%s)
    "$systemctl_bin" start "$QUEUE_UNIT" || return 1
    restart_started_at=$SECONDS
    wait_for_health QUEUE queue_health_ok bash "$queue_root/deploy/health_check.sh"
  else
    say 'QUEUE_START=SKIPPED_NOT_ACTIVE_BEFORE'
  fi
}

rollback_queue() {
  local source='' link_root
  if source=$(queue_rollback_source); then
    # The sibling release root the queue tree came from: the rollback's shared
    # module links must point there, not at $staged (12-22 06:44: the old queue
    # code died importing the new shared modules).
    link_root=${source%/apps/padiem-mesh-queue}
    if ! queue_link_targets_present "$link_root"; then
      # Old queue code under new shared modules is the 06:44 failure itself.
      say "QUEUE_ROLLBACK=PREVIOUS_TREE_INCOMPLETE ROOT=$link_root"
      source=''
    fi
  else
    source=''
  fi
  if [[ -n $source ]]; then
    with_service_stopped "$QUEUE_UNIT" QUEUE_ROLLBACK || return 1
    restart_stopped_at=$SECONDS
    stage_queue_code "$source" "$link_root" || return 1
  else
    printf 'COM2_DEPLOY_QUEUE_ROLLBACK=MANUAL PREVIOUS=%s\n' \
      "${rollback_base[queue]:+$previous_dir/}${rollback_base[queue]:-UNKNOWN}" >&2
  fi
  # The forward run replaced the installer-owned files; put them back before the
  # unit starts on the previous code.
  restore_queue_installer_files "$resolved" || return 1
  restart_installed_at=$SECONDS
  if [[ -z $source ]]; then
    # Nothing this script owns can put the code back. A stopped unit is not a
    # rollback either, so bring it up on whatever the root holds — but the run
    # must never read this as ROLLBACK: the old tree is absent and the service
    # now runs the new code. Fail the step and ask for a person.
    "$systemctl_bin" start "$QUEUE_UNIT" || return 1
    wait_for_health QUEUE_ROLLBACK queue_health_ok bash "$queue_root/deploy/health_check.sh" \
      || return 1
    say 'QUEUE_ROLLBACK=NO_PREVIOUS_SOURCE RAN_NEW_CODE=YES'
    return 1
  fi
  "$systemctl_bin" start "$QUEUE_UNIT" || return 1
  restart_started_at=$SECONDS
  wait_for_health QUEUE_ROLLBACK queue_health_ok bash "$queue_root/deploy/health_check.sh"
}

# Keep only the newest CHAT_BACKUP_KEEP Chat SQLite backups beside the live
# database. Only regular files whose names start exactly with
# chat.sqlite3.pre- or chat.sqlite3.bak- are targets; a stale backup's -shm and
# -wal companions are removed with it. The live database, its -shm/-wal and lock
# files never match either prefix. A prune failure is recorded, never fatal.
CHAT_BACKUP_KEEP=10

prune_chat_backups() {
  local db_path=${1:-${chat_db:-}} created=${2:-}
  local py=${python_bin:-python3}
  if [[ -z $db_path ]]; then
    say 'CHAT_BACKUP_PRUNE=SKIPPED reason=no_db_path'
    return 0
  fi
  if [[ -n $created && ! -s $created ]]; then
    say 'CHAT_BACKUP_PRUNE=SKIPPED reason=created_backup_missing_or_empty'
    return 0
  fi
  if ! "$py" - "$db_path" "$CHAT_BACKUP_KEEP" <<'PY'
from pathlib import Path
import sys

db_path = Path(sys.argv[1])
keep = int(sys.argv[2])
try:
    folder = db_path.parent
    base = db_path.name
    prefixes = (base + ".pre-", base + ".bak-")
    candidates = []
    if folder.is_dir():
        for entry in folder.iterdir():
            name = entry.name
            if not name.startswith(prefixes):
                continue
            if name.endswith("-shm") or name.endswith("-wal"):
                continue
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                candidates.append((entry.stat().st_mtime_ns, name, entry))
            except OSError:
                continue
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    stale = candidates[keep:]
    deleted = 0
    failed = False
    for _, _, path in stale:
        try:
            path.unlink()
            deleted += 1
        except OSError:
            failed = True
            continue
        for suffix in ("-shm", "-wal"):
            sidecar = path.with_name(path.name + suffix)
            try:
                if sidecar.is_symlink() or not sidecar.is_file():
                    continue
                sidecar.unlink()
            except OSError:
                failed = True
    remaining = sum(1 for _, _, path in candidates if path.exists() and not path.is_symlink())
except Exception:
    print("COM2_DEPLOY_CHAT_BACKUP_PRUNE=ERROR DELETED=0 REMAINING=unknown reason=prune_failed")
    raise SystemExit(0)
if failed:
    print("COM2_DEPLOY_CHAT_BACKUP_PRUNE=ERROR DELETED=%d REMAINING=%d reason=unlink_failed" % (deleted, remaining))
else:
    print("COM2_DEPLOY_CHAT_BACKUP_PRUNE=DELETED=%d REMAINING=%d" % (deleted, remaining))
PY
  then
    say 'CHAT_BACKUP_PRUNE=ERROR DELETED=0 REMAINING=unknown reason=prune_failed'
  fi
  return 0
}

# Chat migrations used to stop the run and wait for an operator to apply them. The
# application applies them on start anyway, so the script now does what the operator
# did: one consistent backup beside the database, then exactly the files that were
# pending, as the database owner, with the same ledger the app writes.
#
# The two halves are deliberately split by who may read what. The object store of
# the operator checkout belongs to the account that fetched it, and this script runs
# under `umask 077`: on 2026-11-03 a pack index written that way left the database
# owner unable to read a single git object, and git reported the migration file as
# missing (`safe.directory` cannot help an unreadable object). So the SQL is read
# here, by the account that fetched it, and only the bytes of one migration are
# handed to the process that writes the database — which still runs as the database
# owner, so the ledger and the file ownership stay exactly as the app leaves them.
apply_pending_chat_migrations() {
  local pending=$1 backup stamp name sql
  local -a as_user=() applied=()
  stamp=$(date +%Y%m%dT%H%M%S)
  backup="$chat_db.pre-deploy-$stamp"
  if [[ -e $backup ]]; then
    say "CHAT_MIGRATION_BACKUP=EXISTS PATH=$backup"
    return 1
  fi
  if [[ -n $chat_db_user && ${EUID} -eq 0 ]] && getent passwd -- "$chat_db_user" >/dev/null 2>&1; then
    as_user=(runuser -u "$chat_db_user" --)
  fi
  if ! "${as_user[@]}" "$python_bin" - "$chat_db" "$backup" <<'PY'
import sqlite3
import sys

db, backup = sys.argv[1:3]
con = sqlite3.connect(db, isolation_level=None)
dst = sqlite3.connect(backup)
con.backup(dst)
dst.close()
integrity = con.execute("PRAGMA integrity_check").fetchone()
con.close()
if not integrity or integrity[0] != "ok":
    print("COM2_DEPLOY_CHAT_MIGRATION_BACKUP=INTEGRITY_FAIL")
    sys.exit(1)
print("COM2_DEPLOY_CHAT_MIGRATION_BACKUP=%s" % backup)
PY
  then
    return 1
  fi
  if [[ ! -s $backup ]]; then
    say "CHAT_MIGRATION_BACKUP=EMPTY PATH=$backup"
    return 1
  fi
  prune_chat_backups "$chat_db" "$backup"
  # shellcheck disable=SC2086  # the pending names arrive newline-separated
  for name in $pending; do
    if ! sql=$("$git_bin" -C "$ops_checkout" show \
        "$resolved:apps/padiem-chat/migrations/$name"); then
      say "CHAT_MIGRATION_READ_FAILED NAME=$name"
      return 1
    fi
    if ! printf '%s\n' "$sql" | "${as_user[@]}" "$python_bin" -c '
import re
import sqlite3
import sys
from datetime import datetime, timezone

db, name = sys.argv[1], sys.argv[2]
sql = sys.stdin.read()
if not sql.strip():
    print("COM2_DEPLOY_CHAT_MIGRATION=EMPTY NAME=%s" % name)
    raise SystemExit(1)
con = sqlite3.connect(db, isolation_level=None)
# One file and its ledger row land together or not at all. A file that stopped in the
# middle used to leave half a schema with no ledger row, and every later deploy then
# stopped on "duplicate column name". A file that opens its own transaction keeps it.
own_transaction = re.search(
    r"^\s*BEGIN(\s+(DEFERRED|IMMEDIATE|EXCLUSIVE))?(\s+TRANSACTION)?\s*;", sql, re.I | re.M)
con.executescript(sql if own_transaction else "BEGIN IMMEDIATE;\n" + sql + "\n;")
con.execute(
    "INSERT OR REPLACE INTO padiem_local_migration_ledger (name, applied_at) VALUES (?, ?)",
    (name, datetime.now(timezone.utc).isoformat()),
)
if con.in_transaction:
    con.execute("COMMIT")
con.close()
print("COM2_DEPLOY_CHAT_MIGRATION_APPLIED_ONE=%s" % name)
' "$chat_db" "$name"; then
      say "CHAT_MIGRATION_APPLY_FAILED NAME=$name"
      return 1
    fi
    applied+=("$name")
  done
  if (( ${#applied[@]} == 0 )); then
    printf 'COM2_DEPLOY_CHAT_MIGRATION=NONE\n'
    return 1
  fi
  printf 'COM2_DEPLOY_CHAT_MIGRATION_APPLIED=%s\n' "$(IFS=,; printf '%s' "${applied[*]}")"
  return 0
}

# The installers restart a unit only when it was active before the install. A unit
# the operator left enabled but stopped therefore received the new code and never
# came up, and the health gate rolled it back (B14, 2026-11-01). Nothing moves until
# every selected unit is enabled, and an enabled-but-stopped one is started and
# health-checked here. A unit waiting out RestartSec is already coming up: the
# deploy stops it and starts it again, so starting it a second time here only
# adds a window for that pending restart to interleave.
ensure_unit_ready() {
  local label=$1 unit=$2
  shift 2
  if ! "$systemctl_bin" is-enabled --quiet "$unit"; then
    say "UNIT_ENABLED_${label}=NO UNIT=$unit"
    return 1
  fi
  if unit_running_or_restarting "$unit"; then
    say "UNIT_READY_${label}=ACTIVE"
    return 0
  fi
  say "UNIT_READY_${label}=STARTING UNIT=$unit"
  "$systemctl_bin" start "$unit" || return 1
  wait_for_health "PRE_${label}" "$@" || return 1
  say "UNIT_READY_${label}=STARTED"
}

# $1 the comma-separated list the diff selected.
ensure_target_units_ready() {
  local service probe_root
  probe_root=$ops_checkout
  [[ -d $source_stage_dir/$resolved ]] && probe_root=$source_stage_dir/$resolved
  for service in ${1//,/ }; do
    case $service in
      chat) ensure_unit_ready CHAT "$CHAT_UNIT" \
        "$python_bin" "$probe_root/deploy/host-com2/chat/health.py" --url "$chat_health_url" ;;
      p01) ensure_unit_ready P01 "$P01_UNIT" \
        "$python_bin" "$probe_root/deploy/host-com2/p01/health.py" --url "$p01_health_url" ;;
      b14) ensure_unit_ready B14 "$B14_UNIT" \
        "$python_bin" "$probe_root/deploy/host-com2/b14/health.py" --url "$b14_health_url" ;;
      queue) ensure_unit_ready QUEUE "$QUEUE_UNIT" \
        queue_health_ok bash "$queue_root/deploy/health_check.sh" ;;
      # Probed by its own active state: the import check for a tree that is
      # about to be replaced says nothing about this run.
      executor) ensure_unit_ready EXECUTOR "$EXECUTOR_UNIT" ;;
    esac || fail "UNIT_NOT_READY_${service}"
  done
}

# #8010 — read-only file-lane probe. Never installs, starts or restarts it.
file_lane_health_ok() {
  local lane_unit=padiem-file-lane.service health_out=''
  "$systemctl_bin" is-active --quiet "$lane_unit" 2>/dev/null || return 1
  [[ -f $ops_checkout/deploy/host-com2/file-lane/health.py ]] || return 1
  health_out=$("$python_bin" "$ops_checkout/deploy/host-com2/file-lane/health.py" 2>/dev/null) || return 1
  [[ $health_out == *'"health_ok": true'* ]]
}

# #8010 — one report word for the file lane, always present in the summary.
# A changed source is never PASS: no installer ran, so a healthy service still
# carries the old code and reports INSTALL_PENDING until the approved stage.
# An unchanged source only reads health: PASS or FAIL. FAIL stops the gate only
# when this release changed the lane, so a Chat deploy is not blocked by an
# unrelated file-lane outage.
file_lane_summary_word() {
  if (( file_lane_changed )); then
    if file_lane_health_ok; then printf 'file-lane:INSTALL_PENDING'; else printf 'file-lane:FAIL'; fi
    return 0
  fi
  if file_lane_health_ok; then printf 'file-lane:PASS'; else printf 'file-lane:FAIL'; fi
}

# Installers this deploy never runs. Each one copies files onto the host, so a
# change to the repository leaves the installed copy behind until someone runs
# that installer by hand — the silence #6892 was about. This reads and reports
# only: nothing is copied, reloaded or restarted, and a difference never changes
# the deploy result.
#
# The cron lane renders its unit files from templates with the profile's values,
# so those are not comparable byte for byte; the scripts it copies are. Its app
# root is the production profile's app root, not the installer's staging default.
report_sidecar_drift() {
  local service relative installed entry name listing='' count=0
  local -a pairs=(
    "file-lane|deploy/host-com2/file-lane/check_config.py|/opt/padiem/file-lane/check_config.py"
    "file-lane|deploy/host-com2/file-lane/health.py|/opt/padiem/file-lane/health.py"
    "file-lane|deploy/host-com2/file-lane/padiem-file-lane.service|/etc/systemd/system/padiem-file-lane.service"
    "boot-recovery|deploy/host-com2/boot-recovery/wsl/boot_recovery.py|/opt/padiem/boot-recovery/boot_recovery.py"
    "boot-recovery|deploy/host-com2/boot-recovery/wsl/boot-recovery.sh|/opt/padiem/boot-recovery/boot-recovery.sh"
    "boot-recovery|deploy/host-com2/boot-recovery/wsl/padiem-boot-recovery.service|/etc/systemd/system/padiem-boot-recovery.service"
    "connector-watch|deploy/host-com2/connector-watch/connector_watch_host.py|/opt/padiem/connector-watch/connector_watch_host.py"
    "connector-watch|.github/scripts/connector_lane_watch.py|/opt/padiem/connector-watch/connector_lane_watch.py"
    "connector-watch|deploy/host-com2/connector-watch/padiem-connector-watch.service|/etc/systemd/system/padiem-connector-watch.service"
    "connector-watch|deploy/host-com2/connector-watch/padiem-connector-watch.timer|/etc/systemd/system/padiem-connector-watch.timer"
    "offsite-backup|deploy/host-com2/offsite-backup/offsite.py|/opt/padiem/offsite-backup/offsite.py"
    "offsite-backup|deploy/host-com2/offsite-backup/padiem-offsite-backup.service|/etc/systemd/system/padiem-offsite-backup.service"
    "offsite-backup|deploy/host-com2/offsite-backup/padiem-offsite-backup.timer|/etc/systemd/system/padiem-offsite-backup.timer"
    "cron|deploy/host-com2/cron/run-cron.sh|/opt/padiem/chat-com2/run-cron.sh"
    "cron|deploy/host-com2/cron/run-expired-purge.sh|/opt/padiem/chat-com2/run-expired-purge.sh"
    "cron|deploy/host-com2/cron/status-cron.sh|/opt/padiem/chat-com2/status-cron.sh"
    "cron|deploy/host-com2/cron/check_config_cron.py|/opt/padiem/chat-com2/check_config_cron.py"
    "cron|deploy/host-com2/cron/README.md|/opt/padiem/chat-com2/README-cron.md"
  )
  [[ -n $staged ]] || { say 'AUX_DRIFT=UNKNOWN'; return 0; }
  # The restart drop-in is one file the installer writes for every listed unit.
  if [[ -f $staged/deploy/host-com2/restart-policy/units.txt ]]; then
    while IFS= read -r name; do
      pairs+=("restart-policy|deploy/host-com2/restart-policy/10-padiem-restart.conf|/etc/systemd/system/$name.d/padiem-restart.conf")
    done < <(grep -vE '^[[:space:]]*(#|$)' \
      "$staged/deploy/host-com2/restart-policy/units.txt" 2>/dev/null || true)
  fi
  for entry in "${pairs[@]}"; do
    service=${entry%%|*}
    relative=${entry#*|}
    installed=$aux_root${relative#*|}
    relative=${relative%%|*}
    # A smaller operator tree simply does not carry the file.
    [[ -f $staged/$relative ]] || continue
    # The installed path relative to its root: one drop-in per unit, so the
    # basename alone would name ten identical entries.
    name=${installed#"$aux_root"}
    name=${name#/}
    if [[ ! -e $installed ]]; then
      listing+="${listing:+,}${service}:${name}=NOT_INSTALLED"
    elif cmp -s -- "$staged/$relative" "$installed"; then
      continue
    else
      listing+="${listing:+,}${service}:${name}"
    fi
    count=$((count + 1))
  done
  if (( count )); then
    say "AUX_DRIFT=$listing"
  else
    say 'AUX_DRIFT=NONE'
  fi
  return 0
}

run_deploy() {

  local sha=$1 origin changed='' services='' pending='' line status=0
  local mapped='' service='' reason='' state='' unit='' queue_dependent='' executor_dependent=''
  local mismatch=0 p01_mismatch=0 excluded_test=0 excluded_docs=0 excluded_example=0 excluded_meta=0 excluded_unmapped=0
  local executor_mismatch=0 executor_code=0
  local chat_mismatch=0 chat_code=0 b14_mismatch=0 b14_code=0
  local queue_mismatch=0 queue_code=0
  local deploy_script_changed=0 file_lane_changed=0
  local queue_presence=SKIP queue_presence_word='' queue_restarted_at='' queue_stopped_at=''
  declare -A wanted=([chat]=0 [p01]=0 [b14]=0 [queue]=0 [executor]=0)
  declare -A reason_files=([chat]=0 [p01]=0 [b14]=0 [queue]=0 [executor]=0)
  declare -A result=([chat]=SKIP [p01]=SKIP [b14]=SKIP [queue]=SKIP [executor]=SKIP)
  local diff_base candidate not_landed='' since_checkout='' queue_running=''

  "$git_bin" -C "$ops_checkout" fetch --quiet origin main || fail GIT_FETCH_FAILED
  origin=$("$git_bin" -C "$ops_checkout" rev-parse origin/main) || fail GIT_FETCH_FAILED
  resolved=$("$git_bin" -C "$ops_checkout" rev-parse --verify --quiet "$sha^{commit}") \
    || fail SHA_UNKNOWN
  [[ $resolved == "$origin" ]] \
    || "$git_bin" -C "$ops_checkout" merge-base --is-ancestor "$resolved" "$origin" \
    || fail SHA_NOT_ORIGIN_MAIN
  old=$("$git_bin" -C "$ops_checkout" rev-parse HEAD) || fail GIT_FAILED

  say "MODE=$(if ((stage_only)); then echo STAGE_ONLY; elif ((apply)); then echo APPLY; else echo DRY_RUN; fi)"
  say "SHA=$resolved"
  say "PREVIOUS=$old"
  # Reported, never fatal: the checkout itself is no longer an install source.
  if assert_service_readable CHECKOUT "$ops_checkout/apps/padiem-chat/app" "$read_check_user"; then
    say 'CHECKOUT_SOURCE=READABLE'
  else
    say 'CHECKOUT_SOURCE=NOT_SERVICE_READABLE_USES_MIRROR'
  fi
  if (( stage_only )); then
    verify_staged_source
    say "SUMMARY=stage:PASS file-lane:SKIP reason=STAGE_ONLY"
    return 0
  fi

  # Reported, never fatal: an import list this script cannot read must not
  # stop a deploy, but a silent SKIP is the bug the list exists to end.
  if queue_dependent=$(queue_import_closure "$resolved" 2>/dev/null); then
    say "QUEUE_IMPORT_CLOSURE_FILES=$(printf '%s\n' "$queue_dependent" | awk 'NF{n++} END{print n+0}')"
  else
    queue_dependent=''
    say 'QUEUE_IMPORT_CLOSURE=UNKNOWN'
  fi
  if executor_dependent=$(executor_import_closure "$resolved" 2>/dev/null); then
    say "EXECUTOR_IMPORT_CLOSURE_FILES=$(printf '%s\n' "$executor_dependent" | awk 'NF{n++} END{print n+0}')"
  else
    executor_dependent=''
    say 'EXECUTOR_IMPORT_CLOSURE=UNKNOWN'
  fi

  if p01_matches_target; then
    say 'P01_RUNNING_CODE=MATCH'
  else
    say 'P01_RUNNING_CODE=DIFF_OR_UNVERIFIABLE'
    wanted[p01]=1
    p01_mismatch=1
  fi

  # A rollback the next deploy cannot see is the same defect as no deploy at
  # all: the checkout records the commit, the process runs the copy before it.
  executor_code=0
  executor_matches_previous_release || executor_code=$?
  case $executor_code in
    0) say 'EXECUTOR_RUNNING_CODE=MATCH' ;;
    2) say 'EXECUTOR_RUNNING_CODE=NOT_INSTALLED' ;;
    *)
      say 'EXECUTOR_RUNNING_CODE=DIFF_OR_UNVERIFIABLE'
      wanted[executor]=1
      executor_mismatch=1
      ;;
  esac

  # Same rule for the two services whose rollback is a link: a rollback the next
  # plan cannot see stays rolled back when the next commit misses their paths.
  chat_code=0
  chat_matches_previous_release || chat_code=$?
  case $chat_code in
    0) say 'CHAT_RUNNING_CODE=MATCH' ;;
    2) say 'CHAT_RUNNING_CODE=NOT_INSTALLED' ;;
    *)
      say 'CHAT_RUNNING_CODE=DIFF_OR_UNVERIFIABLE'
      wanted[chat]=1
      chat_mismatch=1
      ;;
  esac

  b14_code=0
  b14_matches_previous_release || b14_code=$?
  case $b14_code in
    0) say 'B14_RUNNING_CODE=MATCH' ;;
    2) say 'B14_RUNNING_CODE=NOT_INSTALLED' ;;
    *)
      say 'B14_RUNNING_CODE=DIFF_OR_UNVERIFIABLE'
      wanted[b14]=1
      b14_mismatch=1
      ;;
  esac

  # Same rule for the queue: its mirror is rsynced, so a rollback or a stale
  # copy cannot be seen through the checkout diff alone. Without this the plan
  # read queue:SKIP reason_files=0 whenever the checkout already sat at the
  # target, even though the running tree was behind.
  queue_code=0
  queue_matches_target || queue_code=$?
  case $queue_code in
    0) say 'QUEUE_RUNNING_CODE=MATCH' ;;
    2) say 'QUEUE_RUNNING_CODE=NOT_INSTALLED' ;;
    *)
      say 'QUEUE_RUNNING_CODE=DIFF_OR_UNVERIFIABLE'
      wanted[queue]=1
      queue_mismatch=1
      ;;
  esac

  # A service the last run could not land is selected again: its files may be the same
  # in both commits by now, and the checkout already sits on the one that failed.
  for service in b14 p01 chat queue executor; do
    load_release_record "$service"
    if (( release_pending[$service] )); then
      wanted[$service]=1
      not_landed+="${not_landed:+,}$service"
    fi
  done
  if [[ -n $not_landed ]]; then say "NOT_LANDED=$not_landed"; fi

  # The diff base must be the code the host is running, not "whatever the ops
  # checkout HEAD happens to be". A dry run, an operator checkout or an earlier
  # run of the SAME sha leaves HEAD at $resolved; the diff is then empty and
  # every service reads reason_files=0 / NO_DEPLOY_PATHS even when the host is
  # still behind. Measured 2026-11-09: a #7243 plan printed p01:SKIP
  # reason_files=0 for exactly this reason. Fall back to the last applied sha,
  # then to the parent commit, and say which base was used.
  # After a run that did not land, HEAD is that run's commit, so the same record is the
  # base for the services it left behind; the others are compared from HEAD as before.
  diff_base=$old
  if [[ -n $not_landed || $diff_base == "$resolved" ]]; then
    if [[ -s $state_dir/last_applied_sha ]]; then
      candidate=$(tr -d '\r\n' < "$state_dir/last_applied_sha") || candidate=''
      if [[ -n $candidate ]] \
        && "$git_bin" -C "$ops_checkout" rev-parse --verify --quiet "$candidate^{commit}" >/dev/null; then
        diff_base=$candidate
        say 'DIFF_BASE=LAST_APPLIED_SHA'
      fi
    fi
    if [[ $diff_base == "$resolved" ]]; then
      say 'DIFF_BASE=CHECKOUT_AT_TARGET'
    fi
  fi
  say "DIFF_BASE_SHA=$diff_base"

  changed=$("$git_bin" -C "$ops_checkout" diff --name-only "$diff_base" "$resolved") \
    || fail GIT_DIFF_FAILED
  if [[ -n $not_landed && $diff_base != "$old" ]]; then
    since_checkout=$("$git_bin" -C "$ops_checkout" diff --name-only "$old" "$resolved") \
      || fail GIT_DIFF_FAILED
    changed=$(printf '%s\n%s\n' "$changed" "$since_checkout" | sort -u)
  else
    since_checkout=$changed
  fi
  while IFS= read -r line; do
    [[ -n $line ]] || continue
    say "CHANGED=$line"
    if [[ $line == deploy/host-com2/deploy_from_main.sh ]]; then
      deploy_script_changed=1
    fi
    # #8010: the file lane is installed by its own approved stage, never by
    # this deploy. Its changed paths decide whether the summary reports a
    # real state or an explicit SKIP, and whether an install needs approval.
    if [[ $line == apps/padiem-file-lane/* || $line == deploy/host-com2/file-lane/* ]]; then
      file_lane_changed=1
    fi
    if reason=$(deploy_path_exclusion "$line"); then
      case "$reason" in
        TEST_DIRECTORY|TEST_FILE) excluded_test=$((excluded_test + 1)) ;;
        DOCUMENTATION) excluded_docs=$((excluded_docs + 1)) ;;
        EXAMPLE_CONFIG) excluded_example=$((excluded_example + 1)) ;;
        REPO_META) excluded_meta=$((excluded_meta + 1)) ;;
      esac
      say "EXCLUDED=$line reason=$reason"
      continue
    fi
    mapped=$(service_for_path "$line")
    if [[ -z $mapped ]]; then
      excluded_unmapped=$((excluded_unmapped + 1))
      say "EXCLUDED=$line reason=NO_SERVICE_MAPPING"
      continue
    fi
    for service in $mapped; do
      # Already on the checkout's commit: only what changed after it counts.
      if (( ! release_pending[$service] )) && ! grep -Fqx -- "$line" <<<"$since_checkout"; then
        continue
      fi
      case "$service" in
        chat|p01|b14|queue|executor)
          wanted[$service]=1
          reason_files[$service]=$((reason_files[$service] + 1))
          ;;
        *) fail INVALID_SERVICE_PATH_MAPPING ;;
      esac
    done
    # A module the queue imports selects it even when the path maps elsewhere:
    # the Chat tree and the shared packages are linked into the queue root.
    if [[ -n $queue_dependent ]] && (( ! wanted[queue] )) \
      && grep -Fqx -- "$line" <<<"$since_checkout" && grep -Fqx -- "$line" <<<"$queue_dependent"; then
      wanted[queue]=1
      reason_files[queue]=$((reason_files[queue] + 1))
      say "QUEUE_IMPORTED=$line"
    fi
    # The executor stages kagent and the Core modules kagent imports, so the
    # same rule decides it: a path that maps elsewhere can still be its code.
    if [[ -n $executor_dependent ]] && (( ! wanted[executor] )) \
      && grep -Fqx -- "$line" <<<"$since_checkout" && grep -Fqx -- "$line" <<<"$executor_dependent"; then
      wanted[executor]=1
      reason_files[executor]=$((reason_files[executor] + 1))
      say "EXECUTOR_IMPORTED=$line"
    fi
  done <<<"$changed"
  # The queue's own files are compared above, the modules it links in are not. Its link
  # names the release they come from, so ask that one what changed since.
  queue_running=$(running_release queue)
  if (( ! wanted[queue] )) && [[ -n $queue_running && -n $queue_dependent && $queue_running != "$old" ]]; then
    while IFS= read -r line; do
      if [[ -n $line ]] && grep -Fqx -- "$line" <<<"$queue_dependent"; then
        wanted[queue]=1
        queue_mismatch=1
        say "QUEUE_IMPORTED_SINCE_RUNNING_RELEASE=$line"
        break
      fi
    done < <("$git_bin" -C "$ops_checkout" diff --name-only "$queue_running" "$resolved" 2>/dev/null || true)
  fi

  if (( file_lane_changed )); then
    say 'FILE_LANE_INSTALL_ACTION=APPROVAL_REQUIRED reason=SOURCE_CHANGED'
  fi
  say "EXCLUDED_COUNTS=tests:$excluded_test docs:$excluded_docs env_example:$excluded_example repo_meta:$excluded_meta unmapped:$excluded_unmapped"
  for line in chat p01 b14 queue executor; do
    if (( wanted[$line] )); then
      services+="${services:+,}$line"
    fi
    state=SKIP
    reason=NO_DEPLOY_PATHS
    if (( wanted[$line] )); then
      state=REDEPLOY
      reason=CHANGED_PATHS
    fi
    mismatch=0
    case $line in
      p01) mismatch=$p01_mismatch ;;
      executor) mismatch=$executor_mismatch ;;
      chat) mismatch=$chat_mismatch ;;
      b14) mismatch=$b14_mismatch ;;
      queue) mismatch=$queue_mismatch ;;
    esac
    if (( mismatch )); then
      if (( reason_files[$line] )); then
        reason=CHANGED_PATHS+RUNNING_CODE_MISMATCH
      else
        reason=RUNNING_CODE_MISMATCH
      fi
    fi
    if (( release_pending[$line] )); then
      if (( mismatch || reason_files[$line] )); then reason+=+NOT_LANDED; else reason=NOT_LANDED; fi
    fi
    say "DECISION_${line^^}=$state reason_files=${reason_files[$line]} reason=$reason"
  done
  say "SERVICES=${services:-none}"
  # Reported only, and only when planning: the deploy does not judge from this.
  if (( ! apply )); then
    for line in chat p01 b14 queue executor; do
      case $line in
        chat) unit=$CHAT_UNIT ;;
        p01) unit=$P01_UNIT ;;
        b14) unit=$B14_UNIT ;;
        queue) unit=$QUEUE_UNIT ;;
        executor) unit=$EXECUTOR_UNIT ;;
      esac
      say "UNIT_STATE_${line^^}=$(unit_state "$unit")"
    done
  fi
  if [[ $old == "$resolved" ]] && [[ -z $services ]]; then
    say 'NOOP=YES'
    say "SUMMARY=chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP $(file_lane_summary_word)"
    return 0
  fi

  status=0
  pending=$(pending_migrations) || status=$?
  if (( status != 0 )); then
    if (( status == 4 )); then
      if (( apply )); then fail CHAT_DB_UNREADABLE; fi
    elif (( apply )); then
      fail MIGRATION_CHECK_FAILED
    fi
    pending='__UNKNOWN__'
  fi
  if [[ $pending == '__UNKNOWN__' ]]; then
    say 'PENDING_MIGRATIONS=UNKNOWN'
  elif [[ -n $pending ]]; then
    say "PENDING_MIGRATIONS=$(printf '%s' "$pending" | paste -sd, -)"
    if (( apply )); then
      apply_pending_chat_migrations "$pending" || fail CHAT_MIGRATION_APPLY_FAILED
    else
      printf 'COM2_DEPLOY_MIGRATION_FIRST=YES\n' >&2
      printf '마이그레이션 먼저: %s\n' "$(printf '%s' "$pending" | paste -sd' ' -)" >&2
      printf 'COM2_DEPLOY=STOP\nCOM2_DEPLOY_REASON=MIGRATION_FIRST\n' >&2
      exit 3
    fi
  else
    say 'PENDING_MIGRATIONS=none'
  fi

  # Test/docs-only and unrelated changes must not move the production checkout
  # or mirrored source tree when no service was selected. The deploy script is
  # the exception: the next plan reads this checkout, so until it moves the host
  # keeps planning with the old script and a fix to the script itself never
  # reaches production (11-07: #7055's running-code comparison stayed unused).
  if [[ -z $services ]]; then
    if (( deploy_script_changed )); then
      if (( apply )); then
        move_checkout_to_target
        record_run_end
        say 'CHECKOUT_ONLY=YES reason=DEPLOY_SCRIPT_CHANGED'
        say "SUMMARY=chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP $(file_lane_summary_word)"
        # This run moved the checkout and kept the old release as a rollback worktree.
        prune_deploy_copies
        return 0
      fi
      say 'CHECKOUT_ONLY=WOULD reason=DEPLOY_SCRIPT_CHANGED'
      printf '적용하면 체크아웃만 새 SHA로 넘어가고, 다음 계획부터 새 스크립트가 쓰입니다.\n'
    fi
    say 'NO_SERVICE_CHANGES=YES'
    say "SUMMARY=chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP $(file_lane_summary_word)"
    return 0
  fi

  # Check the required QA capability before touching the checkout or services.
  # The operator can explicitly select --ai-check=warn on the next run.
  if (( apply )) && [[ $ai_check == required ]] && {
      [[ -z ${QA_DEPLOY_USERNAME:-} ]] || [[ -z ${QA_DEPLOY_PASSWORD:-} ]];
  }; then
    printf '%s\n' 'COM2_DEPLOY_AI_CHECK=REQUIRED_UNAVAILABLE' \
      'COM2_DEPLOY_AI_CHECK_ACTION=RERUN_WITH_CREDENTIALS_OR_EXPLICIT_WARN' >&2
    fail AI_CHECK_REQUIRED_CREDENTIALS_MISSING
  fi

  if ! (( apply )); then
    say "CRON_TIMER=$(if cron_timer_on; then printf 'WOULD_PAUSE'; else printf 'OFF'; fi)"
    for line in chat p01 b14 queue executor; do
      if (( wanted[$line] )); then result[$line]=WOULD_DEPLOY; fi
    done
    say "SUMMARY=chat:${result[chat]} p01:${result[p01]} b14:${result[b14]} queue:${result[queue]} executor:${result[executor]} $(file_lane_summary_word)"
    return 0
  fi

  # Before the host changes anything: stop the scheduled timer, wait out a tick
  # that is running (bounded, never killed), and abort here if it will not end.
  pause_cron_timer

  # Before the next step, which starts an enabled unit that was off.
  for line in b14 p01 chat queue executor; do
    (( wanted[$line] )) || continue
    on_before[$line]=0
    if unit_running_or_restarting "$(service_unit "$line")"; then on_before[$line]=1; fi
  done

  ensure_target_units_ready "$services"

  for line in b14 chat queue executor; do
    if (( wanted[$line] )); then resolve_rollback_base "$line"; fi
  done

  move_checkout_to_target

  # Nothing above touched a service; from here the host is being changed, so the
  # mirror and its permissions must already be proven.
  verify_staged_source

  local failed=0 ai_status=SKIP ai_code=none ai_output deploy_status=0 halt_service='' not_attempted=''
  declare -A was_active=([chat]=0 [p01]=0 [b14]=0 [queue]=0 [executor]=0)
  # Restart in the order the services depend on each other: B14, then the engine
  # (p01), then Chat (#10002, #9998). A Chat release can need the contract the
  # new B14 speaks (default model from the registry, admin grade) while the new
  # B14 still takes the old Chat's explicit model requests. Chat must never run
  # against the old B14, so Chat is not restarted first. queue and executor read
  # the trees the three above ship, so they stay behind them as before.
  # #10022: the first service that fails ends this loop, see rollback_this_run.
  for line in b14 p01 chat queue executor; do
    if (( ! wanted[$line] )); then continue; fi
    case "$line" in
      chat) if unit_running_or_restarting "$CHAT_UNIT"; then was_active[chat]=1; fi ;;
      p01) if unit_running_or_restarting "$P01_UNIT"; then was_active[p01]=1; fi ;;
      b14) if unit_running_or_restarting "$B14_UNIT"; then was_active[b14]=1; fi ;;
      queue) if unit_running_or_restarting "$QUEUE_UNIT"; then was_active[queue]=1; fi ;;
      executor) if unit_running_or_restarting "$EXECUTOR_UNIT"; then was_active[executor]=1; fi ;;
    esac
    if [[ -z $maintenance_id && ( $line == chat || $line == queue || $line == executor ) ]]; then
      begin_deploy_maintenance
    fi
    deploy_status=0
    run_touched=0
    run_service=$line
    timed_restart "$line" "deploy_$line" || deploy_status=$?
    if (( deploy_status == 0 )); then
      run_service=''
      result[$line]=PASS
      # A unit that was not running was not started either, so nothing answered; the queue
      # still has its presence check ahead.
      if (( was_active[$line] )) && [[ $line != queue ]]; then record_landed "$line"; fi
      continue
    fi
    failed=1
    if (( deploy_status == deploy_untouched_rc )); then
      # #9705: the service was never stopped, so there is nothing to roll back, and a
      # rollback would stop the one thing that is still serving.
      result[$line]=PREPARE_FAILED
      record_untouched "$line"
    elif timed_restart "$line-rollback" "rollback_$line"; then
      result[$line]=ROLLBACK
      record_rolled_back "$line"
      report_rollback done "$line" deploy_failed
    else
      result[$line]=ROLLBACK_FAILED
      report_rollback failed "$line" deploy_failed
      start_stopped_service "$line"
    fi
    run_service=''
    # #10022: whatever became of this service, the ones behind it would start on a
    # release the service in front of them does not run. End the run here; the next
    # run redeploys what did not land.
    halt_service=$line
    break
  done
  if [[ -n $halt_service ]]; then
    for line in b14 p01 chat queue executor; do
      if (( wanted[$line] )) && [[ ${result[$line]} == SKIP ]]; then
        result[$line]=NOT_ATTEMPTED
        record_untouched "$line"
        not_attempted+="${not_attempted:+,}$line"
      fi
    done
    say_journal "HALT=$halt_service result=${result[$halt_service]} stage=deploy not_attempted=${not_attempted:-none}"
  fi

  # 12-22 06:44 after-action (contract in queue_presence_check): after a queue
  # restart, a PC presence beat must reach the queue database. A missing beat is a
  # FAILED CHECK, not a failed rollback: nothing is rolled back here (the queue
  # answered its health check and may be perfectly fine; putting it back could
  # break a working lane), queue stays PASS, the summary carries
  # queue_presence:FAIL and the run stops before every later step, so the release
  # side goes no further.
  queue_presence=SKIP
  if [[ ${result[queue]} == PASS ]]; then
    queue_presence_word=$(queue_presence_check "$queue_restarted_at" "$queue_stopped_at")
    say "QUEUE_PRESENCE=$queue_presence_word"
    case $queue_presence_word in
      PASS\ *) queue_presence=PASS ;;
      UNVERIFIABLE\ *) queue_presence=UNVERIFIABLE ;;
      *) queue_presence=FAIL ;;
    esac
    if [[ $queue_presence == FAIL ]]; then
      failed=1
      # An executor that already ended the run keeps its own halt token.
      halt_service=${halt_service:-queue}
      say_journal "HALT=queue result=${result[queue]} stage=presence check=queue_presence:FAIL ${queue_presence_word#FAIL }"
    elif (( was_active[queue] )); then
      record_landed queue
    fi
  fi

  tools_serialization=SKIP
  if (( ! failed )) && [[ ${result[chat]} == PASS ]] && [[ -x "$chat_venv_python" ]]; then
    # The service's exact runtime: installed app root + its EnvironmentFile,
    # with the chat venv interpreter. ERROR (harness mismatch) continues the
    # deploy with a warning; FAIL (real serialization defect) stops it.
    tools_out=$("$chat_venv_python" "$staged/.github/scripts/post_deploy_tool_serialization_check.py" \
      --app-root "$chat_root" --env-file "$chat_env_file" 2>/dev/null) || true
    say "$tools_out"
    # #7155's check prints TOOLS_SERIALIZATION_ENV_FILE=... BEFORE the verdict.
    # Matching the raw multi-line output against a leading PASS*/FAIL* pattern
    # therefore never matched and every result became tools_serialization:ERROR
    # (measured on the 10th release, main c523d06a). Read the last bounded
    # verdict line instead; no verdict line means the check itself did not run.
    tools_verdict=$(printf '%s\n' "$tools_out" \
      | grep -E '^TOOLS_SERIALIZATION=(PASS|FAIL|ERROR)([[:space:]]|$)' \
      | tail -n 1 || true)
    case "$tools_verdict" in
      TOOLS_SERIALIZATION=PASS*) tools_serialization=PASS ;;
      TOOLS_SERIALIZATION=FAIL*) tools_serialization=FAIL; failed=1 ;;
      TOOLS_SERIALIZATION=ERROR*) tools_serialization=ERROR ;;
      *) tools_serialization=ERROR; say 'TOOLS_SERIALIZATION_ERROR=no_verdict_line' ;;
    esac
    # #9894: a FAIL verdict is a failed post-deploy check like any other —
    # the new code goes back before the run ends, instead of staying live
    # under a failed summary the lock then protects from the next deploy.
    if [[ $tools_serialization == FAIL ]]; then
      # The exact reverse of the forward order: the executor and the queue go back
      # first, then Chat comes off the new B14 before the engine and B14 go back, so
      # new Chat never sits on the old B14.
      rollback_this_run tools_serialization_failed
    fi
  fi

  if (( ! failed )); then
    ai_status=FAIL
    ai_code=ai_check_unavailable
    # DEGRADED exits 0 like PASS, but parse the verdict from the text rather
    # than the exit status: one bounded line is the whole check contract.
    ai_output=$("$python_bin" "$staged/.github/scripts/post_deploy_ai_answer_check.py" --base-url "$ai_base_url" 2>/dev/null) || true
    if [[ $ai_output == 'ai:PASS' ]]; then
      ai_status=PASS; ai_code=none
    elif [[ $ai_output =~ ^ai:DEGRADED\ error_code=([a-z][a-z0-9_]{0,80})$ ]]; then
      ai_status=DEGRADED; ai_code=${BASH_REMATCH[1]}
    elif [[ $ai_output =~ ^ai:FAIL\ error_code=([a-z][a-z0-9_]{0,80})$ ]]; then
      ai_code=${BASH_REMATCH[1]}
    fi
    # Two codes are raised before the check sends its request: no QA identity on
    # this host, or a base URL the canary refuses to sign in against. Nothing was
    # measured, so under --ai-check=warn the line says SKIP with the reason. On
    # 11-03 the run ended APPLY_EXIT=0 with "ai:FAIL error_code=qa_credential_missing",
    # which reads as a broken answer lane when the answer was never tried. Any code
    # from a check that did run (empty_answer, entitlement_unavailable,
    # qa_login_refused, ...) stays FAIL, and --ai-check=required keeps failing on
    # every code — there the operator asked for the guarantee, not the warning.
    if [[ $ai_status == FAIL && $ai_check == warn ]]; then
      case $ai_code in
        qa_credential_missing|invalid_chat_origin) ai_status=SKIP ;;
      esac
    fi
    if [[ $ai_status == FAIL && $ai_check == required ]]; then
      failed=1
      # Same reverse of the forward order as the rollback above.
      rollback_this_run ai_check_failed
    fi
  fi
  local ai_word="ai:$ai_status"
  if [[ $ai_status == FAIL ]]; then
    ai_word="ai:FAIL error_code=$ai_code"
  elif [[ $ai_status == DEGRADED ]]; then
    ai_word="ai:DEGRADED error_code=$ai_code"
    # #8629: leave the degraded verdict and its code in the journal even when
    # the release side only reads COM2_DEPLOY_SUMMARY.
    say "COM2_DEPLOY_AI_DEGRADED=YES error_code=$ai_code"
  elif [[ $ai_status == SKIP && $ai_code != none ]]; then
    ai_word="ai:SKIP reason=$ai_code"
  fi
  end_deploy_maintenance
  # The timer goes back before the summary is written. A timer that was running
  # but cannot be started again is named in the summary and fails the run; a
  # timer that was off was never touched.
  if (( cron_timer_was_on )); then
    resume_cron_timer || true
  fi
  # Reported only: an installer this run does not call may be behind the code.
  report_sidecar_drift || true
  # #10022: one line for what each service runs now, and a person for anything the
  # script could not put back. Both reach the journal when the run failed.
  local manual=''
  for line in b14 p01 chat queue executor; do
    case ${result[$line]} in
      ROLLBACK_FAILED|ROLLBACK_REQUIRED) manual+="${manual:+,}$line:${result[$line]}" ;;
    esac
  done
  if [[ -n $manual ]]; then
    say_journal "ROLLBACK_ACTION=OPERATOR_REQUIRED services=$manual"
  fi
  if [[ $manual == *:ROLLBACK_FAILED* ]]; then report_services_up; fi
  if (( failed )); then say_journal "$(final_state_line)"; else say "$(final_state_line)"; fi
  record_run_end
  local file_lane_word; file_lane_word=$(file_lane_summary_word)
  say "SUMMARY=chat:${result[chat]} p01:${result[p01]} b14:${result[b14]} queue:${result[queue]} executor:${result[executor]} tools_serialization:$tools_serialization queue_presence:$queue_presence $ai_word $file_lane_word $(cron_timer_word)${halt_service:+ halt:$halt_service}"
  if [[ $file_lane_word == file-lane:FAIL ]] && (( file_lane_changed )); then failed=1; fi
  if (( extended_smoke )); then
    "$python_bin" "$staged/deploy/host-com2/post_deploy_smoke.py" \
      --base-url "$ai_base_url" --chat-db "$chat_db" \
      --ai-status "$ai_status" --ai-code "${ai_code:-none}" || true
  fi
  if [[ $cron_timer_result == ERROR ]]; then
    # Loud, after the summary, and never a failure of this run.
    say_journal "WARNING=cron_timer_not_restarted unit=$CRON_TIMER_UNIT"
    say_journal "CRON_TIMER_ACTION=systemctl start $CRON_TIMER_UNIT"
  fi
  if (( failed )); then exit 1; fi
  prune_deploy_copies
  return 0
}

if [[ "${BASH_SOURCE[0]:-}" == "$0" ]]; then
  main "$@"
fi
