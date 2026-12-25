#!/bin/sh
# battery-cal control, on the console: see usage at the end.
# Called at boot by MUOS/init/battery-cal.sh ("boot") and by the app in
# Applications, from the copy it carries (install then copies it to $here).
here=/mnt/mmc/MUOS/battery-cal
src=$(cd "$(dirname "$0")" && pwd)
run=/run/muos/battery-cal
initdir=/run/muos/storage/init
init=$initdir/battery-cal.sh
user_init=/opt/muos/config/settings/advanced/user_init
sys=/sys/class/power_supply/battery
cap=$(readlink -f "$sys/capacity")
rec=$here/records # the user's: sessions, average, custom.csv
service='bcal.py supervise.sh ctl.sh' # copied from $src to $here
logf=/mnt/mmc/MUOS/log/battery-cal.log

# Exit codes the app translates: 10 not charged, 11 already recording,
# 12 file not found, 13 unusable data, 14 other init scripts, 15 incomplete
# session (apply needs --force), 16 too few good sessions, 17 no curve yet,
# 1 the rest.
fail() { code=$1; shift; echo "battery-cal: $*" >&2; exit "$code"; }
die() { fail 1 "$@"; }
mounted() { awk -v p="$cap" '$2 == p { f = 1 } END { exit !f }' /proc/mounts; }
alive() { # PIDFILE NAME: the pid is ours, not a reused one
    p=$(cat "$1" 2>/dev/null) && [ -n "$p" ] && tr "\0" " " 2>/dev/null < "/proc/$p/cmdline" | grep -q "$2"
}
end() { # PIDFILE NAME
    if alive "$1" "$2"; then
        kill "$p"; n=0
        while kill -0 "$p" 2>/dev/null && [ "$n" -lt 10 ]; do sleep 1; n=$((n + 1)); done
        ! kill -0 "$p" 2>/dev/null || kill -9 "$p"
    fi
    rm -f "$1"
}

start() {
    ! alive "$run/pid" supervise.sh || { echo "already running"; return 0; }
    mkdir -p "$run" || die "no $run"
    for f in bcal.py supervise.sh config curve.conf; do cp "$here/$f" "$run/" 2>/dev/null; done
    [ -f "$run/bcal.py" ] && [ -f "$run/supervise.sh" ] || die "files missing in $here"
    if [ -f "$logf" ] && [ "$(wc -c < "$logf")" -gt 200000 ]; then mv -f "$logf" "$logf.old"; fi
    rm -f "$run/state" "$run/status" # a fresh start does not keep the last %
    # Its own session: leaving the app ends the app's whole process group.
    # A pipe per line, so no process keeps a file open on the SD card.
    # shellcheck disable=SC2016
    env -u LD_PRELOAD setsid sh -c 'cd /; sh "$1/supervise.sh" 2>&1 | while IFS= read -r l; do
        echo "$l" >> "$2"; done' battery-cal "$run" "$logf" < /dev/null > /dev/null 2>&1 &
}

stop() {
    end "$run/pid" supervise.sh
    n=0
    while mounted && [ "$n" -lt 5 ]; do umount -l "$cap"; n=$((n + 1)); done
    ! mounted || die "could not unmount $cap"
}

need_curve() {
    [ -f "$here/curve.conf" ] || fail 17 "no curve yet: record a discharge and apply it in the app"
}
copy_service() { # a file is replaced whole or not at all
    [ "$src" != "$here" ] || return 0
    for f in $service; do
        cp "$src/$f" "$here/$f.new" && mv -f "$here/$f.new" "$here/$f" || die "could not copy $f"
    done
}
outdated() { # the installed service is not the one this app carries
    installed && [ "$src" != "$here" ] || return 1
    for f in $service; do cmp -s "$src/$f" "$here/$f" || return 0; done
    return 1
}
update() {
    installed || die "not installed"
    copy_service
    sync
    alive "$run/pid" supervise.sh || return 0
    stop; start; settle
    mounted || die "the service did not start, see $logf"
}

install_() {
    need_curve
    [ -d "$initdir" ] || die "no $initdir"
    others=
    for s in "$initdir"/*.sh; do
        [ ! -f "$s" ] || [ "$s" = "$init" ] || others="$others ${s##*/}"
    done
    if [ -n "$others" ] && [ "$(cat "$user_init" 2>/dev/null)" != 1 ] && [ "${1:-}" != --force ]; then
        fail 14 "turning on user_init would also run:$others (install --force accepts that)"
    fi
    mkdir -p "$here"
    copy_service
    [ -f "$here/config" ] || cp "$src/config" "$here/config" || die "no config"
    mkdir -p "$run" "$rec"
    python3 -I "$here/bcal.py" curve "$here/curve.conf" "$run/check.conf" "$here/config" > /dev/null ||
        fail 13 "curve.conf unusable"
    # Only the first install sees the user's own value.
    if [ ! -f "$here/user_init.prev" ]; then
        if [ -f "$user_init" ]; then cp "$user_init" "$here/user_init.prev"; else : > "$here/user_init.prev"; fi
        [ -f "$here/user_init.prev" ] || die "could not back up user_init"
    fi
    printf '%s\n' '#!/bin/sh' '# battery-cal: % from the battery voltage' \
        "exec sh $here/ctl.sh boot" > "$init" || die "could not write $init"
    echo 1 > "$user_init" || die "could not set user_init"
    rm -f "$here/off"
    sync
    stop; start; settle
    status
}

settle() { # wait for the first % (up to 8 s)
    n=0; while ! mounted && [ "$n" -lt 8 ]; do sleep 1; n=$((n + 1)); done
}
installed() { [ -f "$here/ctl.sh" ] && [ -f "$init" ]; }
on() {
    need_curve
    if installed; then rm -f "$here/off"; sync; start; settle; else install_; fi
    mounted || die "the service did not start, see $logf"
}
off() { [ ! -d "$here" ] || : > "$here/off"; sync; stop; }

uninstall() {
    record_stop
    stop
    rm -f "$init"
    if [ -s "$here/user_init.prev" ]; then cat "$here/user_init.prev" > "$user_init"
    elif [ -f "$here/user_init.prev" ]; then rm -f "$user_init"; fi
    rm -rf "$run"
    rm -f "$here"/bcal.py "$here"/supervise.sh "$here"/config "$here"/curve.conf "$here"/curve.name "$here"/off \
        "$here"/user_init.prev "$logf" "$logf.old" "$here/ctl.sh"
    rmdir "$rec" 2>/dev/null; rmdir "$here" 2>/dev/null
    sync
    echo "uninstalled: stock $(cat "$sys/capacity")%, user_init=$(cat "$user_init" 2>/dev/null)"
    [ ! -d "$here" ] || echo "recordings kept in $here/records"
}

status() {
    if alive "$run/pid" supervise.sh; then echo "running (pid $p)"; else echo "not running"; fi
    if mounted; then echo "mounted over sysfs"; else echo "not mounted: stock %"; fi
    echo "start at boot: user_init=$(cat "$user_init" 2>/dev/null) script=$([ -f "$init" ] && echo yes || echo no)"
    echo "sysfs $(cat "$sys/capacity")%  menu $(cat /run/muos/battery/capacity)%"
    ! mounted || cat "$run/status"
    ! alive "$run/record.pid" "bcal.py record" || echo "recording: $(cat "$run/record.file")"
    tail -n 3 "$logf" 2>/dev/null
}

info() { # key=value lines for the app
    echo "installed=$(installed && echo 1 || echo 0)"
    echo "outdated=$(outdated && echo 1 || echo 0)"
    echo "running=$(alive "$run/pid" supervise.sh && mounted && echo 1 || echo 0)"
    echo "shown=$(cat "$sys/capacity")"
    echo "stock=$(sed -n 's/^POWER_SUPPLY_CAPACITY=//p' "$sys/uevent")"
    echo "mv=$(($(cat "$sys/voltage_now") / 1000))"
    echo "ma=$(($(cat "$sys/current_now") / 1000))"
    echo "status=$(cat "$sys/status")"
    echo "power=$(cat /sys/class/power_supply/ac/online)"
    echo "corrected=$(mounted && sed -n 's/.* corrected=\([0-9]*\).*/\1/p' "$run/status")"
    echo "curve=$(cat "$here/curve.name" 2>/dev/null)"
    [ ! -f "$here/curve.conf" ] || echo "curve_file=$here/curve.conf"
    echo "custom=$([ -f "$rec/custom.csv" ] && echo 1 || echo 0)"
    echo "sessions=$(ls "$rec"/session*.csv 2>/dev/null | wc -l)"
    if alive "$run/record.pid" "bcal.py record"; then
        f=$(cat "$run/record.file")
        echo "recording=$f"
        # seconds, mAh used and readings so far
        awk -F, '/^[0-9]/ && NF == 4 { if (n++) q -= ($3 + i) / 2 * ($1 - t); t = $1; i = $3 }
            END { printf "rec_seconds=%d\nrec_mah=%d\nrec_rows=%d\n", t, q / 3600, n }' "$f"
    fi
}

record_stop() { end "$run/record.pid" "bcal.py record"; }

record() {
    case "${1:-}" in
    start)
        ! alive "$run/record.pid" "bcal.py record" || fail 11 "already recording"
        # Charged, by the port's own test (muos-battery-capacity); or, with
        # the charger already out, the original tool's 4050 mV.
        mv=$(($(cat $sys/voltage_now) / 1000)) ma=$(($(cat $sys/current_now) / 1000))
        [ "$(cat /sys/class/power_supply/ac/online)" = 1 ] && [ "$mv" -ge 4150 ] && [ "$ma" -le 300 ] &&
            { [ "$ma" -le 150 ] || [ "$(cat $sys/status)" = Full ]; } ||
            { [ "$(cat /sys/class/power_supply/ac/online)" = 0 ] && [ "$mv" -ge 4050 ]; } ||
            fail 10 "charge fully first ($mv mV, $ma mA)"
        mkdir -p "$rec" "$run"
        cp "$src/bcal.py" "$run/"
        cp "$here/config" "$run/" 2>/dev/null || cp "$src/config" "$run/"
        f=$rec/session-$(date +%Y%m%d-%H%M).csv
        [ ! -e "$f" ] || die "$f exists"
        echo "$f" > "$run/record.file"
        ( cd / && exec env -u LD_PRELOAD setsid python3 -I "$run/bcal.py" record "$run" "$f" ) < /dev/null > /dev/null 2>&1 &
        echo $! > "$run/record.pid"
        echo "ready: unplug the charger and use the console until it turns off ($f)" ;;
    stop) record_stop; echo "stopped" ;;
    *) die "record start|stop" ;;
    esac
}

conf() { if [ -f "$here/config" ]; then echo "$here/config"; else echo "$src/config"; fi; }
tool() { python3 -I "$src/bcal.py" "$@"; }

review() { # SOURCE: average, custom or a session file name
    case "${1:-}" in
        average) f=$rec/average.conf ;;
        custom) f=$rec/custom.csv ;;
        active) f=$here/curve.conf ;;
        */* | '') die "review average|custom|SESSION.csv" ;;
        *) f=$rec/$1 ;;
    esac
    [ -f "$f" ] || fail 12 "$f not found"
    mkdir -p "$run"
    echo "file=$run/preview.conf"
    tool curve "$f" "$run/preview.conf" "$(conf)"
}
apply() { # SOURCE [--force]
    out=$(review "${1:-}") || { rc=$?; echo "$out"; exit "$rc"; }
    echo "$out"
    case "$out" in
        *quality=incomplete*) [ "${2:-}" = --force ] || fail 15 "incomplete session (apply $1 --force accepts it)" ;;
    esac
    mkdir -p "$here"
    if cmp -s "$run/preview.conf" "$here/curve.conf"; then echo "unchanged=1"; return; fi
    cp "$run/preview.conf" "$here/curve.conf.new" && mv -f "$here/curve.conf.new" "$here/curve.conf" ||
        die "copy failed"
    echo "$1" > "$here/curve.name"
    sync
    if alive "$run/pid" supervise.sh; then stop; start; settle; fi
}

case "${1:-}" in
    install) install_ "${2:-}" ;;
    update) update ;;
    uninstall) uninstall ;;
    boot) [ -e "$here/off" ] || start ;;
    on) on ;;
    off) off ;;
    info) info ;;
    status) status ;;
    record) shift; record "$@" ;;
    review) review "${2:-}" ;;
    apply) apply "${2:-}" "${3:-}" ;;
    sessions) tool sessions "$rec" "$(conf)" ;;
    average) tool average "$rec" "$(conf)" ;;
    export) mkdir -p "$rec"; [ -f "$here/curve.conf" ] || fail 12 "no curve in use"
        tool export "$here/curve.conf" "$rec/custom.csv" && echo "$rec/custom.csv" ;;
    stock-curve) tool stock ;;
    *) echo "usage: install [--force] | update | uninstall | on | off | status | info |
  record start|stop | sessions | average | export | stock-curve |
  review SOURCE | apply SOURCE [--force]   (SOURCE: average, custom, SESSION.csv)" >&2; exit 2 ;;
esac
