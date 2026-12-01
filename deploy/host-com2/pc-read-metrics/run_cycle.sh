#!/usr/bin/env bash
# One monitoring cycle: one pc_read probe per device. Both devices are always
# attempted so one PC's failure never hides the other PC's data; a failing or
# over-30s probe already printed its one journal warning line
# (PC_READ_METRICS WARN ...) and makes this unit fail for systemd visibility.
set -u
# The server sends a PC nothing on its own while MESH_QUEUE_PC_PROBE is off. This timer
# would read from each monitored PC every thirty minutes, so it runs only when the switch
# is on (a unit drop-in with Environment=MESH_QUEUE_PC_PROBE=on). A manual run of
# pc_read_measure.py is not affected.
case "${MESH_QUEUE_PC_PROBE:-}" in
  1|true|TRUE|on|ON) ;;
  *) echo "PC_READ_METRICS skipped=pc_probe_off"; exit 0 ;;
esac
measure=/opt/padiem/pc-read-metrics/pc_read_measure.py
failed=0
python3 "$measure" run --device comp1 --label timer || failed=1
python3 "$measure" run --device comp2 --label timer || failed=1
exit "$failed"
