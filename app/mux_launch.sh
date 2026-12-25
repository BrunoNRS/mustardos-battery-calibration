#!/bin/sh
# HELP: Battery percentage from its voltage: status, recording and curves
# ICON: battery_cal
# GRID: Battery

# No SETUP_APP: this port's muos-frontend already sets the SDL environment,
# and SETUP_APP would replace its button map (A and B come out swapped).
cd /tmp || exit 1
exec python3 -I -B "$1/gui.py"
