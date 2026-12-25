#!/bin/sh
# Runs the battery-cal daemon and brings the stock % back if it dies or hangs.
# The daemon does the same if this script dies. Runs from /run (tmpfs), so it
# never keeps the SD card busy.
run=/run/muos/battery-cal
cap=$(readlink -f /sys/class/power_supply/battery/capacity)
child=

mounted() { awk -v p="$cap" '$2 == p { f = 1 } END { exit !f }' /proc/mounts; }
restore() {
    n=0
    while mounted && [ "$n" -lt 5 ]; do umount -l "$cap"; n=$((n + 1)); done
}
finish() {
    trap '' TERM INT
    [ -z "$child" ] || { kill "$child"; wait "$child"; } 2>/dev/null
    restore
    rm -f "$run/pid"
    exit 0
}
trap finish TERM INT

cd /
echo $$ > "$run/pid"
restore
fails=0
while [ "$fails" -lt 5 ]; do
    python3 -I "$run/bcal.py" daemon "$run" &
    child=$!
    still=0 last=
    while kill -0 "$child" 2>/dev/null; do
        sleep 5 & wait $!
        beat=$(cat "$run/heartbeat" 2>/dev/null)
        if [ "$beat" = "$last" ]; then still=$((still + 1)); else still=0; last=$beat; fi
        [ "$still" -lt 6 ] || { echo "daemon hung, killed"; kill -9 "$child"; break; }
    done
    wait "$child"; rc=$?
    child=
    restore
    echo "daemon ended ($rc), stock % is back"
    [ "$rc" != 3 ] || break
    fails=$((fails + 1))
    sleep 10 & wait $!
done
echo "not restarting"
rm -f "$run/pid"
