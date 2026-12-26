#!/usr/bin/env bash
# One look a minute at the MeshCentral service, started by padiem-mesh-health.timer.
# Installed as /opt/padiem/bin/health.sh. Writes one line per run to the log:
#
#   <time> mc=OK executor=OK
#
#   mc=INACTIVE      the service is not active. Recorded only.
#   mc=PORT_DOWN     active, but nothing listens on the port. The service is restarted.
#   mc=NO_ANSWER     the port is open and no HTTP reply came back. The line also says how
#                    many times in a row (3 means three or more), and what was done:
#                      action=WAIT        not three in a row yet
#                      action=HELD_YOUNG  the process started less than two minutes ago,
#                                         or its age cannot be read
#                      action=HELD_LIMIT  already restarted three times in the last hour
#                      action=WOULD_KILL  all conditions hold, the switch is off
#                      action=KILLED      the process was ended; systemd starts it again
#                      action=KILL_FAILED systemd refused
#   mc=CHECK_FAILED  this script could not look. Nothing is restarted on a failed look.
#
# A process that stopped answering does not react to a polite stop either, so it is ended
# with SIGKILL and Restart=always brings it back. That happens only when
# MESH_HEALTH_RESTART_NO_ANSWER=on. The log is the only memory: the run of failures and
# the restarts of the last hour are both counted from its lines.
set -uo pipefail

MESH_UNIT=padiem-meshcentral.service
EXECUTOR_UNIT=padiem-oracle-mesh-executor.service
PORT=4443
LOG=/opt/padiem/health.log
LOG_LINES=5000
FAILS_IN_A_ROW=3
MIN_AGE=120        # two minutes
WINDOW=3600        # one hour
MAX_RESTARTS=3
ANSWER_WAIT=10

now=$(date +%s)

# The epoch of a log line, or nothing when its time cannot be read.
line_epoch() { date -d "${1%% mc=*}" +%s 2>/dev/null; }

# Anything the server says over HTTP is an answer, an error page included.
answers() {
  local code
  code=$(curl -q -ks --noproxy '*' --max-time "$ANSWER_WAIT" -o /dev/null \
    -w '%{http_code}' "https://127.0.0.1:$PORT/" 2>/dev/null)
  [[ $code =~ ^[1-5][0-9][0-9]$ ]]
}

process_age() {
  local pid age
  pid=$(systemctl show -p MainPID --value "$MESH_UNIT" 2>/dev/null)
  [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
  age=$(ps -o etimes= -p "$pid" 2>/dev/null | tr -d '[:space:]')
  [[ $age =~ ^[0-9]+$ ]] || return 1
  printf '%s' "$age"
}

# NO_ANSWER lines directly before this one, from this process and the last hour.
earlier_fails() {
  local since=$1 count=0 line at
  while (( count < FAILS_IN_A_ROW - 1 )) && IFS= read -r line; do
    [[ $line == *' mc=NO_ANSWER '* && $line != *' action=KILLED'* ]] || break
    at=$(line_epoch "$line")
    [[ -n $at ]] && (( at >= since )) || break
    count=$((count + 1))
  done < <(tail -n "$FAILS_IN_A_ROW" "$LOG" 2>/dev/null | tac)
  printf '%s' "$count"
}

# Restarts by this script in the last hour. One whose time cannot be read counts too.
recent_restarts() {
  local count=0 line at
  while IFS= read -r line; do
    at=$(line_epoch "$line")
    if [[ -z $at ]] || (( at > now - WINDOW )); then count=$((count + 1)); fi
  done < <(grep -E ' mc=PORT_DOWN( |$)| action=KILLED( |$)' "$LOG" 2>/dev/null)
  printf '%s' "$count"
}

judge_no_answer() {
  local age since fails action
  since=$((now - WINDOW))
  if age=$(process_age); then
    (( now - age > since )) && since=$((now - age))
  else
    age=0
  fi
  fails=$(( $(earlier_fails "$since") + 1 ))
  if (( fails < FAILS_IN_A_ROW )); then action=WAIT
  elif (( age <= MIN_AGE )); then action=HELD_YOUNG
  elif (( $(recent_restarts) >= MAX_RESTARTS )); then action=HELD_LIMIT
  elif [[ ${MESH_HEALTH_RESTART_NO_ANSWER:-} != on ]]; then action=WOULD_KILL
  elif systemctl kill --signal=SIGKILL "$MESH_UNIT" >/dev/null 2>&1; then action=KILLED
  else action=KILL_FAILED
  fi
  detail=" fails=$fails action=$action"
}

detail=''
if ! systemctl is-active --quiet "$MESH_UNIT"; then
  mc=INACTIVE
elif ! command -v curl >/dev/null || ! listening=$(ss -Hltn "sport = :$PORT" 2>/dev/null); then
  mc=CHECK_FAILED
elif [[ -z $listening ]]; then
  mc=PORT_DOWN
elif answers; then
  mc=OK
else
  mc=NO_ANSWER
  judge_no_answer
fi
if systemctl is-active --quiet "$EXECUTOR_UNIT"; then executor=OK; else executor=INACTIVE; fi

printf '%s mc=%s executor=%s%s\n' "$(date -d "@$now" '+%Y-%m-%dT%H:%M:%S%z')" \
  "$mc" "$executor" "$detail" >> "$LOG"
if [[ $mc == PORT_DOWN ]]; then systemctl restart "$MESH_UNIT"; fi

if (( $(wc -l < "$LOG") > LOG_LINES )); then
  tail -n "$LOG_LINES" "$LOG" > "$LOG.tmp" && chmod --reference="$LOG" "$LOG.tmp" \
    && mv -f "$LOG.tmp" "$LOG"
fi
exit 0
