"""The app's event loop under simulated buttons: fixed cases, then random ones."""

from __future__ import annotations

import ctypes
import os
import pathlib
import random
import shutil
import sys
import threading
import time
import traceback
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

R = str(pathlib.Path(__file__).resolve().parent.parent)
os.environ.update(SDL_VIDEODRIVER="dummy", SDL_RENDER_DRIVER="software")
sys.dont_write_bytecode = True
sys.path[:0] = [R + "/tests", R + "/app", R]

import gui  # ruff: ignore[module-import-not-at-top-of-file] -- needs the path above
import test_gui  # ruff: ignore[module-import-not-at-top-of-file] -- needs the path above

BAD: list[str] = []


def setup(info: str) -> str:
    d = test_gui.stand_in(info)
    test_gui.session(d + "/session-20261227-0930.csv")
    test_gui.session(d + "/session-20261231-0800.csv", minutes=12)
    return d


def push(disp: gui.Display, event: str | int) -> None:
    """Queue a button press, or a stick position if event is a number."""
    b = bytearray(56)
    if isinstance(event, int):
        kind, idx = disp.AXIS, 1
        b[16:18] = event.to_bytes(2, sys.byteorder, signed=True)
    else:
        kind, idx = disp.BUTTON, {v: k for k, v in disp.BUTTONS.items()}[event]
    b[0:4] = kind.to_bytes(4, sys.byteorder)
    b[12] = idx
    disp.sdl.SDL_PushEvent(ctypes.create_string_buffer(bytes(b), 56))


def feed(
    app: gui.App, events: Sequence[str | int], *, delay: float, trail: list[str], err: list[str]
) -> None:
    """Play the events, then press B until the app leaves."""
    time.sleep(0.5)
    for e in events:
        if not app.running:
            break
        push(app.d, e)
        time.sleep(delay)
        trail.append(app.stack[-1].title if app.stack else "EXIT")
    n = 0
    while app.running and n < 40:
        push(app.d, "b")
        time.sleep(0.15)
        n += 1
    if app.running:
        err.append("did not exit")
        app.running = False


def run(
    events: Sequence[str | int], name: str, delay: float = 0.25, info: str = test_gui.INFO
) -> None:
    d = setup(info)
    disp = gui.Display()
    app = gui.App(disp)
    err: list[str] = []
    trail: list[str] = []
    th = threading.Thread(
        target=feed,
        args=(app, events),
        kwargs={"delay": delay, "trail": trail, "err": err},
        daemon=True,
    )
    th.start()
    t0 = time.process_time()
    w = time.time()
    try:
        app.loop()
    except Exception as x:  # ruff: ignore[catch-exception-or-base-exception] -- any crash is a failure to report
        traceback.print_exc()
        err.append(repr(x))
        app.running = False
    th.join(20)
    BAD.extend(err)
    cpu = 100 * (time.process_time() - t0) / (time.time() - w)
    print(name, err or "OK", f"cpu {cpu:.0f}%", trail[:14])
    disp.close()
    shutil.rmtree(d)


run(["down", "a", "b"], "buttons")
run([25000, 25000, 0, "a", "b", -30000, 0, "a", "b"], "stick (held counts once)")
random.seed(7)
for s in range(6):
    run(
        [random.choice(["up", "down", "a", "a", "a", "b"]) for _ in range(150)],
        f"random{s}",
        0.04,
        test_gui.NEW if s % 2 else test_gui.INFO,
    )
run([], "idle-exit")
run([], "update-exit", info=test_gui.INFO.replace("outdated=0", "outdated=1"))
sys.exit(bool(BAD))
