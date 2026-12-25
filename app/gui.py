#!/usr/bin/env python3
"""Battery Calibration: the gamepad screen over service/ctl.sh.

Menus and texts follow djparentx's R36S-Battery-Calibration-Tool (MIT, see
LICENSE-djparentx.txt). Draws with the firmware's own SDL2, SDL2_ttf and font.
All the work is done by ctl.sh; this only shows it.
"""

from __future__ import annotations

import ctypes
import itertools
import math
import os
import pathlib
import queue
import subprocess  # ruff: ignore[suspicious-subprocess-import] -- runs ctl.sh
import sys
import threading
import time
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import ClassVar, Literal

    RGB = tuple[int, int, int]
    Box = tuple[int, int, int, int]  # x, y, w, h
    Points = list[tuple[float, float]]  # [(mV, %)]
    Shape = tuple[str, bool, tuple[float, ...]]  # kind, cut out, numbers
    Hints = Sequence[tuple[str, str]]  # [(glyph, label)]
    type Screen = Menu | Status | Curves | Message | Ask

VERSION = "1.0.0"

HERE = str(pathlib.Path(__file__).absolute().parent)
CTL = os.environ.get("BCAL_CTL", HERE + "/service/ctl.sh")
CLOCK = "/opt/muos/config/clock"
FONTS = [
    "/opt/muos/share/font/internal/Noto Sans.ttf",  # MustardOS's default
    "/opt/muos/share/font/NotoSans/NotoSans-SemiBold.ttf",
    "/usr/share/fonts/noto/NotoSans-Medium.ttf",
]
W, H = 640, 480
WINDOW = 0x1001  # full screen
STICK_PUSH, STICK_REST = 20000, 10000  # of 32767: a push, and back at rest
TEXT_CACHE = 300  # textures kept before starting over
HEADING_MIN = 5  # a capitals line longer than this is a heading
LOW = 15  # % at or below which the battery is drawn as low
TOO_FEW_SESSIONS, NO_CURVE = 16, 17  # ctl.sh's exit codes
RECORD, APPLY, ENABLE = 1, 2, 3  # the steps to a first curve
DATE_DIGITS, TIME_DIGITS = 8, 4  # session-YYYYMMDD-HHMM.csv
# Readings that change all the time: only the screens showing them follow.
LIVE = {"ma", "mv", "corrected", "rec_seconds", "rec_mah"}

# The look of MustardOS 2606.0's bundled theme, share/theme/MustardOS:
# scheme/global.ini with alternate/muOS.ini over it, as active.txt says.
BG_TOP, BG_BOTTOM = (0x44, 0x44, 0x44), (0x00, 0x00, 0x00)
TEXT = (0xE8, 0xE8, 0xE8)  # LIST_DEFAULT_TEXT and most others
GOLD = (0xCB, 0xAA, 0x0F)  # LIST_FOCUS_BACKGROUND, NAV_*_GLYPH, DIALOGUE_SELECTION
INK = (0x10, 0x08, 0x08)  # LIST_FOCUS_TEXT, DIALOGUE_BACKGROUND
EDGE = (0xEF, 0xD6, 0x14)  # DIALOGUE_BORDER, DIALOGUE_TITLE
TRACK = (0x7E, 0x73, 0x0C)  # BAR_PROGRESS_BACKGROUND
GOOD, WARNING, ERROR = (0x4D, 0x9E, 0x4D), (0xD9, 0xA3, 0x3A), (0xC2, 0x4B, 0x4B)  # MSG_LEVEL_*
CHARGING, EMPTY = (0x2E, 0xB7, 0x74), (0xE6, 0x00, 0x12)  # BATTERY_ACTIVE, BATTERY_LOW
RULE = (0x92, 0x84, 0x10)  # EDGE at DIALOGUE_BORDER_ALPHA 155 over INK
SOFT, GRID = (0xB8, 0xB8, 0xB8), (0x55, 0x55, 0x55)  # ours: secondary text, graph lines
DIM, RADIUS = 200, 10  # DIALOGUE_DIM_ALPHA, *_RADIUS

BAR = 44  # HEADER_HEIGHT, FOOTER_HEIGHT
ROWS, PITCH = 9, 43  # CONTENT_ITEM_COUNT, and what it leaves for each row
LIST, HEAD, SMALL = 22, 24, 16  # FONT_LIST_SIZE, FONT_HEADER_SIZE, ours
LINE = 30  # from one line of LIST text to the next

T = {
    "app": "Battery Calibration",
    "wait": "Please Wait",
    "wait_text": "This can take a few seconds.",
    "select": "Select",
    "back": "Back",
    "exit": "Exit",
    "ok": "OK",
    "cancel": "Cancel",
    "apply": "Apply",
    "continue": "Continue",
    "begin": "Start",
    "scroll": "Scroll",
    # main menu
    "calibrate": "Calibrate Battery",
    "status": "Battery Status",
    "curve": "Battery Curve",
    "service": "Battery Service",
    "enabled": "Enabled",
    "disabled": "Disabled",
    "help": "Instructions",
    "restore": "Restore Stock",
    "none": "None",
    "average": "Average",
    "custom": "Custom curve",
    # the way to a first curve
    "step_1": "Record",
    "step_2": "Apply",
    "step_3": "Enable service",
    "next_1": "No curve yet: showing the stock percentage",
    "next_2": "Recording saved: apply it to get a curve",
    "next_3": "Curve ready: enable the service to use it",
    "next_unplug": "Unplug the charger to start recording",
    "next_recording": "Recording: use the console until it turns off",
    "no_curve": "No Curve Yet",
    "no_curve_text": (
        "The console is showing its stock percentage. To correct it:\n\n"
        "1. Record a calibration of your battery.\n"
        "2. Apply it.\n"
        "3. Enable the battery service."
    ),
    "no_curve_status": "The console is showing its stock percentage.",
    # status
    "shown": "Shown",
    "stock": "Stock",
    "voltage": "Voltage",
    "current": "Current",
    "state": "State",
    "service_short": "Service",
    # calibrate menu
    "start": "Start New Calibration",
    "stop": "Stop Calibration",
    "quality": "Session Quality",
    "avg": "Create Session Average",
    "apply_data": "Apply Calibration Data",
    "recording": "Recording",
    "samples": "Samples",
    "time": "Time",
    "used": "Used",
    "left": "Left, by the curve in use",
    "unplug": "Unplug the charger to start",
    "unplug_text": "Recording begins by itself once the charger is out.",
    "not_recording": "Before you start",
    "not_recording_text": (
        "Charge with the console turned off until the light goes out. Then turn it on with "
        "the cable still connected."
    ),
    "plug_title": "Check the Battery First",
    "plug": (
        "The curve describes the battery as it is now, faults included.\n\n"
        "Before recording, make sure that:\n- the console does not turn off early\n"
        "- the battery plug is firmly in place\n"
        "- the battery is not swollen: if it is, stop using it and replace it\n\n"
        "If you change the battery, record a new curve."
    ),
    "before_title": "Before You Begin",
    "before": (
        "Calibration drains the battery completely. It can take several hours.\n\n"
        "- Turn Wi-Fi and Bluetooth off\n- Do NOT charge the console\n"
        "- Do NOT turn it off or let it sleep\n- Turning off at the end is NORMAL\n\n"
        "A sample is saved every 10 seconds, also with this app closed."
    ),
    "started_title": "Calibration Started",
    "started": (
        "Unplug the charger now, if it is connected: recording starts then.\n\n"
        "Use the console normally until it turns off. Then charge it and come back to "
        "Apply Calibration Data."
    ),
    "stop_ask": "The samples so far are kept, but the session will be incomplete.",
    "stop_yes": "Stop",
    # quality
    "good": "Good",
    "bad": "Bad",
    "incomplete": "Incomplete",
    "r_ok": "Complete discharge, no bad data.",
    "r_short": "Too short: at least 30 minutes are needed.",
    "r_gap": "There is a gap in the samples: the console slept or was turned off.",
    "r_clock": "The clock went backwards during the session.",
    "r_spikes": "The voltage jumped several times: charging, or a loose battery plug.",
    "r_no_current": "Almost no discharge current was recorded.",
    "r_top": "It did not start from a full battery: the top of the curve may be wrong.",
    "r_bottom": (
        "It did not run until the battery was empty: the bottom of the curve may be wrong."
    ),
    "r_outlier": "Too different from the other sessions.",
    "no_sessions": "No calibration session found.\n\nRun Start New Calibration first.",
    "bad_title": "Quality Check Failed",
    "bad_msg": "Cannot apply bad data.",
    "inc_title": "Incomplete Session",
    "anyway": "Apply Anyway",
    # average
    "report": "Session Quality Report",
    "deviation": "Deviation from the average:",
    "excellent": "Excellent",
    "fair": "Fair",
    "excluded": "Excluded from the average:",
    "ratings": "Excellent up to 3%, Good up to 6%, Fair above.",
    "unreliable": "The sessions differ a lot. For best results apply this one directly:",
    "avg_done": "The average was saved. Choose it in Apply Calibration Data.",
    "avg_few": "At least 2 good sessions are needed (3 is better, 5 is best).",
    # review
    "review": "Review Curve",
    "new": "New",
    "in_use": "In use",
    "range": "Range",
    "applied_title": "Curve Applied",
    "applied": "The new curve is in use.",
    "applied_off": (
        "The curve was saved, but the stock percentage is still showing. Enable the battery "
        "service now?"
    ),
    "enable": "Enable",
    "later": "Not Now",
    "unchanged": "This curve is already the one in use. Nothing changed.",
    # curve menu
    "compare": "Stock vs Corrected",
    "corrected": "Corrected",
    "compare_note": (
        "Stock is the console's voltage table. The stock % on screen also depends on its "
        "charge counter."
    ),
    "compare_none": "The console's voltage table could not be read.",
    "export": "Export Curve",
    "exported": (
        "The curve in use was exported to the SD card:\n\n"
        "MUOS/battery-cal/records/custom.csv\n\nEdit voltage_mv and percent in a text or "
        "spreadsheet editor, save, then use Apply Calibration Data > Custom curve."
    ),
    "export_over": ("There is already a custom.csv on the SD card. Replace it, losing any edits?"),
    "replace": "Replace",
    # service
    "on_done": (
        "The corrected percentage is live. The number in the menu takes a few seconds to follow."
    ),
    "off_done": "The stock percentage is back, also after a restart.",
    "off_rec": "The recording continues.",
    "restore_ask": (
        "This removes the service, its settings and the curve in use, stops a recording, and "
        "brings back the stock percentage.\n\nRecorded sessions and this app stay."
    ),
    "restore_yes": "Restore",
    "restored": "The stock behaviour is back.",
    "update_failed": (
        "The battery service could not be updated. The app tries again each time it opens."
    ),
    # errors
    "error": "It Did Not Work",
    "e10": (
        "The battery is not full. Charge it with the console turned off until the light goes "
        "out, turn it on with the cable connected and try again."
    ),
    "e11": "A calibration session is already in progress.",
    "e12": (
        "File not found. For the average, use Create Session Average first; for the custom "
        "curve, Export Curve."
    ),
    "e13": "The data can't be used for a curve.",
    "e14": (
        "Other scripts in MUOS/init would also start at boot. Remove them, or install from "
        "the PC with --force."
    ),
    "help_text": (
        "BEFORE YOU START\nMake sure the battery is in good shape and its plug isn't loose. "
        "This app fixes the percentage you see. It won't make the battery last longer.\n\n"
        "RECORDING\n1. Turn the console off and charge it until the light goes out.\n"
        "2. Turn it on with the cable still in and open this app.\n"
        "3. Go to Calibrate Battery > Start New Calibration, then unplug the charger.\n"
        "4. Play as usual until the console turns itself off. Don't charge it or let it "
        "sleep, keep Wi-Fi and Bluetooth off, and don't leave it anywhere very hot or "
        "cold.\n\n"
        "USING THE CURVE\n1. Charge the console and turn it back on.\n"
        "2. Go to Calibrate Battery > Apply Calibration Data and pick your session.\n"
        "3. Enable the battery service. You'll see the stock percentage until you do.\n\n"
        "MORE THAN ONE SESSION\nOne session is enough, but you can record 3 to 5 and "
        "average them for a better curve. Create Session Average skips bad sessions and "
        "any that don't match the rest.\n\n"
        "EDITING THE CURVE\nExport Curve saves the curve to the SD card so you can edit it "
        "on a PC. To use your version, pick Custom curve in Apply Calibration Data.\n\n"
        f"ABOUT THIS APP\nBattery Calibration {VERSION}\n"
        "Based on djparentx's R36S Battery Calibration Tool (MIT licence)."
    ),
}


def t(key: str) -> str:
    """Text for key; unknown keys show as they are."""
    return T.get(key, key)


def source_name(source: str) -> str:
    """Readable name: session-20261225-1530.csv -> 2026-12-25 15:30."""
    if source in T:
        return t(source)
    if source.startswith("session-") and source.endswith(".csv"):
        day, _, rest = source[8:-4].partition("-")
        if len(day) == DATE_DIGITS and day.isdigit():
            if len(rest) == TIME_DIGITS and rest.isdigit():
                rest = rest[:2] + ":" + rest[2:]
            return f"{day[:4]}-{day[4:6]}-{day[6:]} {rest}".strip()
    return source or t("none")


def clock_format() -> str:
    """Return the time format for the console's 12 or 24-hour setting."""

    def setting(name: str) -> str:
        try:
            return pathlib.Path(CLOCK, name).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    # Even: 12 hours; odd: 24; above 5 the user's own format. The formats with a
    # date lose it here: it would run into the title.
    notation = setting("notation")
    day = notation in {"1", "3", "5"} or (notation == "6" and "%H" in setting("custom"))
    return "%H:%M" if day else "%I:%M %p"


# --- glyphs ------------------------------------------------------------------
# Drawn here, not taken from the theme, whose licence is not this app's: each
# is a list of shapes in a 24 x 24 box, added or cut out in order.


def _line(*xy: float, w: float = 2.2, cut: bool = False) -> list[Shape]:
    """Strokes of width w through the points x, y, x, y..."""
    return [("line", cut, (*xy[n : n + 4], w)) for n in range(0, len(xy) - 2, 2)]


def _box(*xywhr: float, cut: bool = False) -> list[Shape]:
    """Fill a rounded rectangle: x, y, width, height, radius."""
    return [("box", cut, xywhr)]


def _ring(*xyrw: float) -> list[Shape]:
    """Circle outline: centre x, y, radius, stroke width."""
    return [("ring", False, xyrw)]


_DISC = _box(2, 2, 20, 20, 10)
_TRAY = _line(4, 15, 4, 20, 20, 20, 20, 15)
GLYPHS: dict[str, list[Shape]] = {
    "a": (
        _DISC
        + _line(8, 17, 12, 7, 16, 17, w=2.4, cut=True)
        + _line(9.5, 14, 14.5, 14, w=2, cut=True)
    ),
    "b": (
        _DISC
        + _line(9, 7.2, 9, 16.8, w=2.4, cut=True)
        + _line(9, 7.2, 13, 7.2, 14.6, 9.4, 13, 11.8, 9, 11.8, w=2.1, cut=True)
        + _line(13, 11.8, 15.2, 14.3, 13.4, 16.8, 9, 16.8, w=2.1, cut=True)
    ),
    "ud": (
        _box(8, 2, 8, 20, 2)
        + _box(2, 8, 20, 8, 2)
        + _line(12, 5, 11, 6.4, 13, 6.4, 12, 5, w=1.8, cut=True)
        + _line(12, 19, 11, 17.6, 13, 17.6, 12, 19, w=1.8, cut=True)
    ),
    "battery": (
        _box(2, 6.5, 18.5, 11, 2.4)
        + _box(19, 9.5, 3, 5, 0.9)
        + _box(3.7, 8.2, 15.1, 7.6, 1, cut=True)
    ),
    "calibrate": _ring(12, 12, 8.8, 2.2) + _box(7.5, 7.5, 9, 9, 4.5),
    "stop": _DISC + _box(8, 8, 8, 8, 1, cut=True),
    "status": (
        _box(2, 6.5, 18.5, 11, 2.4)
        + _box(19, 9.5, 3, 5, 0.9)
        + _line(6, 10, 6, 14, w=1.6, cut=True)
        + _line(9.4, 10, 9.4, 14, w=1.6, cut=True)
    ),
    "curve": _line(3, 3, 3, 21, 21, 21) + _line(7, 6, 11, 10.5, 16, 11.5, 20, 17, w=2.4),
    "service": (
        _ring(12, 13, 8, 2.4) + _box(8.6, 2, 6.8, 8, 0, cut=True) + _line(12, 3, 12, 11, w=2.4)
    ),
    "help": (
        _DISC + _line(12, 11.2, 12, 17, w=2.4, cut=True) + _line(12, 7.3, 12, 7.4, w=2.6, cut=True)
    ),
    "restore": (
        _ring(12.5, 12.5, 7.8, 2.4)
        + _box(2, 2, 8, 8.5, 0, cut=True)
        + _line(5, 3.5, 5, 9.5, 11, 9.5, w=2.3)
    ),
    "good": _DISC + _line(7.6, 12.4, 10.8, 15.4, 16.4, 8.8, cut=True),
    "incomplete": (
        _DISC
        + _line(12, 6.8, 12, 12.6, w=2.4, cut=True)
        + _line(12, 16.6, 12, 16.7, w=2.6, cut=True)
    ),
    "bad": (_DISC + _line(8.4, 8.4, 15.6, 15.6, cut=True) + _line(15.6, 8.4, 8.4, 15.6, cut=True)),
    "average": _box(3, 12, 4.5, 9, 1) + _box(9.75, 3, 4.5, 18, 1) + _box(16.5, 8, 4.5, 13, 1),
    "apply": _TRAY + _line(12, 3.5, 12, 14.5, w=2.4) + _line(7.5, 10.5, 12, 15, 16.5, 10.5),
    "export": _TRAY + _line(12, 4, 12, 15, w=2.4) + _line(7.5, 8, 12, 3.5, 16.5, 8),
    "custom": _line(5, 19, 17.5, 6.5, w=5) + _line(13, 7, 17, 11, w=1.2, cut=True),
    "compare": (
        _line(3.5, 8, 20, 8)
        + _line(16, 4, 20.3, 8, 16, 12)
        + _line(20.5, 16, 4, 16)
        + _line(8, 12, 3.7, 16, 8, 20)
    ),
}


def _from_line(x: float, y: float, n: tuple[float, ...]) -> float:
    x0, y0, x1, y1, w = n
    dx, dy = x1 - x0, y1 - y0
    length = dx * dx + dy * dy
    along = max(0, min(1, ((x - x0) * dx + (y - y0) * dy) / length)) if length else 0
    return math.hypot(x - x0 - along * dx, y - y0 - along * dy) - w / 2


def _from_box(x: float, y: float, n: tuple[float, ...]) -> float:
    left, top, w, h, r = n
    dx = abs(x - left - w / 2) - w / 2 + r
    dy = abs(y - top - h / 2) - h / 2 + r
    return math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0) - r


def _from_ring(x: float, y: float, n: tuple[float, ...]) -> float:
    cx, cy, r, w = n
    return abs(math.hypot(x - cx, y - cy) - r) - w / 2


# How far a point is from a shape's edge; negative inside.
DISTANCE = {"line": _from_line, "box": _from_box, "ring": _from_ring}


def drawn(shapes: Sequence[Shape], size: int, scale: float) -> bytes:
    """Return the shapes as white RGBA pixels, size x size, with smooth edges."""
    out = bytearray()
    for py, px in itertools.product(range(size), repeat=2):
        cover = 0.0
        for kind, cut, numbers in shapes:
            if cover == (0 if cut else 1):
                continue  # nothing left to cut, or to add
            far = DISTANCE[kind]((px + 0.5) / scale, (py + 0.5) / scale, numbers) * scale
            here = max(0.0, min(1.0, 0.5 - far))
            cover = min(cover, 1 - here) if cut else max(cover, here)
        out += b"\xff\xff\xff" + bytes([round(cover * 255)])
    return bytes(out)


# --- SDL ---------------------------------------------------------------------


class Rect(ctypes.Structure):
    """SDL_Rect."""

    _fields_: ClassVar = [(n, ctypes.c_int) for n in "xywh"]


class Color(ctypes.Structure):
    """SDL_Color."""

    _fields_: ClassVar = [(n, ctypes.c_uint8) for n in "rgba"]


class Style(NamedTuple):
    """How a line of text is drawn."""

    size: int = LIST
    color: RGB = TEXT
    align: Literal["left", "right", "center"] = "left"
    limit: int | None = None  # cut with "…" beyond this width


PLAIN = Style()


class Display:
    """The SDL window, its input and the drawing calls."""

    QUIT, AXIS, BUTTON, DEVICE = 0x100, 0x650, 0x651, 0x653
    BUTTONS: ClassVar = {0: "a", 1: "b", 11: "up", 12: "down", 13: "left", 14: "right"}
    RGBA = 0x16762004 if sys.byteorder == "little" else 0x16462004  # bytes in that order

    def __init__(self) -> None:
        """Load SDL2 and open the window."""
        s = self.sdl = ctypes.CDLL("libSDL2-2.0.so.0")
        f = self.ttf = ctypes.CDLL("libSDL2_ttf-2.0.so.0")
        ptr, i, cstr = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
        u8, u32 = ctypes.c_uint8, ctypes.c_uint32
        for lib, name, result, args in (
            (s, "SDL_GetError", cstr, []),
            (s, "SDL_CreateWindow", ptr, [cstr, i, i, i, i, u32]),
            (s, "SDL_CreateRenderer", ptr, [ptr, i, u32]),
            (s, "SDL_RenderSetLogicalSize", i, [ptr, i, i]),
            (s, "SDL_SetRenderDrawColor", i, [ptr, u8, u8, u8, u8]),
            (s, "SDL_SetRenderDrawBlendMode", i, [ptr, i]),
            (s, "SDL_RenderFillRect", i, [ptr, ptr]),
            (s, "SDL_RenderDrawLine", i, [ptr, i, i, i, i]),
            (s, "SDL_RenderCopy", i, [ptr, ptr, ptr, ptr]),
            (s, "SDL_RenderPresent", None, [ptr]),
            (s, "SDL_CreateRGBSurfaceWithFormatFrom", ptr, [cstr, i, i, i, i, u32]),
            (s, "SDL_CreateTextureFromSurface", ptr, [ptr, ptr]),
            (s, "SDL_SetTextureColorMod", i, [ptr, u8, u8, u8]),
            (s, "SDL_QueryTexture", i, [ptr] * 5),
            (s, "SDL_FreeSurface", None, [ptr]),
            (s, "SDL_DestroyTexture", None, [ptr]),
            (s, "SDL_DestroyRenderer", None, [ptr]),
            (s, "SDL_DestroyWindow", None, [ptr]),
            (s, "SDL_PollEvent", i, [ptr]),
            (s, "SDL_GameControllerOpen", ptr, [i]),
            (f, "TTF_OpenFont", ptr, [cstr, i]),
            (f, "TTF_RenderUTF8_Blended", ptr, [ptr, cstr, Color]),
            (f, "TTF_SizeUTF8", i, [ptr, cstr, ptr, ptr]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = result, args
        self.window = self.ren = None
        if s.SDL_Init(0x20 | 0x2000) or f.TTF_Init():  # video, game controller
            raise RuntimeError(s.SDL_GetError().decode())
        s.SDL_ShowCursor(0)
        self.window = s.SDL_CreateWindow(b"bcal", 0, 0, W, H, WINDOW)
        self.ren = s.SDL_CreateRenderer(self.window, -1, 0)
        if not self.ren:
            raise RuntimeError(s.SDL_GetError().decode())
        s.SDL_RenderSetLogicalSize(self.ren, W, H)
        s.SDL_SetRenderDrawBlendMode(self.ren, 1)
        self.font_file = next(p for p in FONTS if pathlib.Path(p).exists()).encode()
        self.fonts: dict[int, int] = {}
        # (text, size, colour): (texture, width, height)
        self.cache: dict[tuple[str, int, RGB], tuple[int, int, int]] = {}
        self.images: dict[tuple[str, int], int] = {}  # glyphs, corners, background
        self.event = (ctypes.c_uint8 * 64)()
        self.stick: str | None = None

    def close(self) -> None:
        """Destroy the window and quit SDL."""
        if self.ren:
            self.sdl.SDL_DestroyRenderer(self.ren)
        if self.window:
            self.sdl.SDL_DestroyWindow(self.window)
        self.sdl.SDL_Quit()

    def poll(self, timeout_ms: int) -> str | None:
        """Wait for input: a, b, up..., quit, or None."""
        # Not SDL_WaitEventTimeout: on KMSDRM it wakes up every millisecond.
        end = time.monotonic() + timeout_ms / 1000
        while not self.sdl.SDL_PollEvent(self.event):
            if time.monotonic() >= end:
                return None
            time.sleep(0.02)
        return self._decode(bytes(self.event))

    def _decode(self, raw: bytes) -> str | None:
        kind = int.from_bytes(raw[0:4], sys.byteorder)
        key = None
        if kind == self.QUIT:
            key = "quit"
        elif kind == self.DEVICE:
            self.sdl.SDL_GameControllerOpen(int.from_bytes(raw[8:12], sys.byteorder))
        elif kind == self.BUTTON:
            key = self.BUTTONS.get(raw[12])
        elif kind == self.AXIS and raw[12] == 1:  # left stick, vertical
            key = self._push_stick(int.from_bytes(raw[16:18], sys.byteorder, signed=True))
        return key

    def _push_stick(self, value: int) -> str | None:
        way = "up" if value < -STICK_PUSH else "down" if value > STICK_PUSH else None
        if abs(value) < STICK_REST:
            self.stick = None
        elif way and way != self.stick:
            self.stick = way
            return way
        return None

    def font(self, size: int) -> int:
        """Return the font at this size, opened once."""
        if size not in self.fonts:
            self.fonts[size] = self.ttf.TTF_OpenFont(self.font_file, size)
        return self.fonts[size]

    def width(self, text: str, size: int) -> int:
        """Pixel width of one line."""
        w = ctypes.c_int()
        self.ttf.TTF_SizeUTF8(self.font(size), text.encode(), ctypes.byref(w), None)
        return w.value

    def rect(self, box: Box, c: RGB, alpha: int = 255) -> None:
        """Fill a rectangle."""
        self.sdl.SDL_SetRenderDrawColor(self.ren, *c, alpha)
        self.sdl.SDL_RenderFillRect(self.ren, ctypes.byref(Rect(*box)))

    def line(self, start: tuple[int, int], end: tuple[int, int], c: RGB, thick: int = 1) -> None:
        """Draw a line, thickened across its main direction."""
        (x0, y0), (x1, y1) = start, end
        self.sdl.SDL_SetRenderDrawColor(self.ren, *c, 255)
        for d in range(thick):
            dx, dy = (0, d) if abs(x1 - x0) >= abs(y1 - y0) else (d, 0)
            self.sdl.SDL_RenderDrawLine(self.ren, x0 + dx, y0 + dy, x1 + dx, y1 + dy)

    def _image(self, key: tuple[str, int], make: Callable[[], bytes], width: int) -> int:
        """Texture of the RGBA pixels from make(), built the first time only."""
        if key not in self.images:
            pixels = make()
            surface = self.sdl.SDL_CreateRGBSurfaceWithFormatFrom(
                pixels, width, len(pixels) // width // 4, 32, width * 4, self.RGBA
            )
            self.images[key] = self.sdl.SDL_CreateTextureFromSurface(self.ren, surface)
            self.sdl.SDL_FreeSurface(surface)
        return self.images[key]

    def background(self) -> None:
        """Fill the screen with the theme's gradient."""

        def column() -> bytes:
            return b"".join(
                bytes(
                    round(a + (b - a) * y / (H - 1)) for a, b in zip(BG_TOP, BG_BOTTOM, strict=True)
                )
                + b"\xff"
                for y in range(H)
            )

        self.sdl.SDL_RenderCopy(self.ren, self._image(("background", H), column, 1), None, None)

    def glyph(self, at: tuple[int, int], name: str, size: int, c: RGB) -> None:
        """Draw a glyph with its top left corner at x, y."""
        image = self._image((name, size), lambda: drawn(GLYPHS[name], size, size / 24), size)
        self.sdl.SDL_SetTextureColorMod(image, *c)
        self.sdl.SDL_RenderCopy(self.ren, image, None, ctypes.byref(Rect(*at, size, size)))

    def pill(self, box: Box, c: RGB, r: int = RADIUS) -> None:
        """Fill a rectangle with round corners."""
        x, y, w, h = box
        r = min(r, w // 2, h // 2)
        if r < 1:
            return
        disc = self._image(("disc", r), lambda: drawn(_box(0, 0, 2 * r, 2 * r, r), 2 * r, 1), 2 * r)
        self.sdl.SDL_SetTextureColorMod(disc, *c)
        for (cut_x, to_x), (cut_y, to_y) in itertools.product(
            ((0, x), (r, x + w - r)), ((0, y), (r, y + h - r))
        ):
            part, to = Rect(cut_x, cut_y, r, r), Rect(to_x, to_y, r, r)
            self.sdl.SDL_RenderCopy(self.ren, disc, ctypes.byref(part), ctypes.byref(to))
        self.rect((x + r, y, w - 2 * r, h), c)
        self.rect((x, y + r, r, h - 2 * r), c)
        self.rect((x + w - r, y + r, r, h - 2 * r), c)

    def text(self, x: int, y: int, text: str, style: Style = PLAIN) -> int:
        """Draw one line (y is its top); returns its width."""
        size, c, align, limit = style
        if not text:
            return 0
        if limit and self.width(text, size) > limit:
            while text and self.width(text + "…", size) > limit:
                text = text[:-1]
            text += "…"
        texture, w, h = self._texture(text, size, c)
        x -= {"left": 0, "right": w, "center": w // 2}[align]
        self.sdl.SDL_RenderCopy(self.ren, texture, None, ctypes.byref(Rect(x, y, w, h)))
        return w

    def _texture(self, text: str, size: int, c: RGB) -> tuple[int, int, int]:
        key = (text, size, c)
        if key not in self.cache:
            if len(self.cache) > TEXT_CACHE:
                for texture, _, _ in self.cache.values():
                    self.sdl.SDL_DestroyTexture(texture)
                self.cache.clear()
            surface = self.ttf.TTF_RenderUTF8_Blended(
                self.font(size), text.encode(), Color(*c, 255)
            )
            texture = self.sdl.SDL_CreateTextureFromSurface(self.ren, surface)
            self.sdl.SDL_FreeSurface(surface)
            w, h = ctypes.c_int(), ctypes.c_int()
            self.sdl.SDL_QueryTexture(texture, None, None, ctypes.byref(w), ctypes.byref(h))
            self.cache[key] = (texture, w.value, h.value)
        return self.cache[key]

    def wrap(self, text: str, size: int, limit: int) -> list[str]:
        """Break text into lines no wider than limit."""
        lines = []
        for paragraph in text.split("\n"):
            line = ""
            for word in paragraph.split(" "):
                longer = line + " " + word if line else word
                if line and self.width(longer, size) > limit:
                    lines.append(line)
                    line = word
                else:
                    line = longer
            lines.append(line)
        return lines

    def present(self) -> None:
        """Show the frame."""
        self.sdl.SDL_RenderPresent(self.ren)


# --- control script ----------------------------------------------------------


def ctl(*args: str) -> tuple[int, str, str]:
    """(exit code, stdout, stderr). Own session: leaving the app never cuts it."""
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    try:
        p = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] -- own script and arguments
            ["sh", CTL, *args],  # ruff: ignore[start-process-with-partial-path] -- the console's sh
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=90,
            start_new_session=True,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)
    return (
        p.returncode,
        p.stdout.decode("utf-8", "replace"),
        p.stderr.decode("utf-8", "replace").strip(),
    )


def facts(text: str) -> dict[str, str]:
    """Parse key=value lines."""
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def number(value: str | None, default: int = 0) -> int:
    """Whole part of value, or default if it is not a finite number."""
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def span(seconds: int) -> str:
    """Hours and minutes: 4 h 05 min."""
    return f"{seconds // 3600} h {seconds // 60 % 60:02d} min"


def points(text: str) -> Points:
    """mV:percent lines -> [(mV, %)]."""
    out: Points = []
    for line in text.splitlines():
        try:
            mv, pct = map(float, line.split("#")[0].split(":"))
        except ValueError:
            continue
        if math.isfinite(mv) and math.isfinite(pct):
            out.append((mv, pct))
    return out


def read_points(path: str) -> Points:
    """Points of a curve file; none if it can't be read."""
    try:
        return points(pathlib.Path(path).read_text(encoding="utf-8"))
    except OSError:
        return []


def percent_at(curve: Points, mv: float) -> float:
    """% at this voltage, interpolated and clamped to the ends."""
    if mv <= curve[0][0]:
        return curve[0][1]
    for (v0, p0), (v1, p1) in itertools.pairwise(curve):
        if mv <= v1:
            return p1 if v1 == v0 else p0 + (mv - v0) / (v1 - v0) * (p1 - p0)
    return curve[-1][1]


# --- parts of a screen -------------------------------------------------------


def hint_bar(d: Display, hints: Hints, y: int, *, center: bool = False) -> None:
    """Draw button glyphs and what they do: from the left, or centred."""
    x = 17
    if center:
        x = (W - sum(36 + d.width(label, HEAD) for _, label in hints) + 9) // 2
    for button, label in hints:
        d.glyph((x, y + 7), button, 24, GOLD)
        x += 26 + d.text(x + 26, y, label, Style(HEAD)) + 10


def header(d: Display, title: str, clock: str, info: dict[str, str]) -> None:
    """Draw the clock, the title and the battery, as MustardOS does."""
    d.text(10, 3, clock, Style(HEAD))
    d.text(W // 2, 3, t(title), Style(HEAD, align="center", limit=360))
    shown = number(info.get("shown"))
    charging = info.get("status") == "Charging"
    color = CHARGING if charging else EMPTY if shown <= LOW else TEXT
    x = W - 44
    d.glyph((x, 5), "battery", 34, color)
    d.pill((x + 7, 18, max(2, 18 * min(shown, 100) // 100), 8), color, 1)
    # The number stays legible when low: the theme's red is too dark for text.
    label = Style(HEAD, CHARGING if charging else TEXT, "right")
    d.text(x - 3, 3, info.get("shown", "--") + "%", label)


def frame(d: Display, box: Box, color: RGB = RULE, border: int = 2) -> None:
    """Draw a dialogue's background and border."""
    x, y, w, h = box
    d.pill(box, color)
    d.pill((x + border, y + border, w - 2 * border, h - 2 * border), INK, RADIUS - border)


def titled(d: Display, box: Box, title: str, color: RGB = EDGE) -> None:
    """Draw a dialogue with its title; a level's colour also brings its glyph."""
    x, y, w, _ = box
    frame(d, box, RULE if color == EDGE else color)
    name = {GOOD: "good", WARNING: "incomplete", ERROR: "bad"}.get(color)
    middle = x + w // 2
    if name:
        middle += 15
        d.glyph((middle - d.width(t(title), LIST) // 2 - 32, y + 12), name, 24, color)
    d.text(middle, y + 8, t(title), Style(LIST, EDGE, "center"))
    d.rect((x + 16, y + 46, w - 32, 1), RULE)


def _plot_area(box: Box) -> Box:
    """Left, right, top and bottom of the axes inside a graph's box."""
    x, y, w, h = box
    return x + 38, x + w - 8, y + 10, y + h - 28


def _axes(d: Display, box: Box, low: int, high: int) -> None:
    """Draw the grid: volts every 0.2 V, % every quarter."""
    left, right, top, bottom = _plot_area(box)
    for mv in range(low, high + 1, 200):
        y = int(bottom - (mv - low) / (high - low) * (bottom - top))
        d.line((left, y), (right, y), GRID)
        d.text(left - 6, y - 11, f"{mv / 1000:.1f}", Style(SMALL, SOFT, "right"))
    for quarter in range(5):
        x = left + quarter * (right - left) // 4
        d.line((x, top), (x, bottom), GRID)
        if quarter % 2 == 0:
            align = {0: "left", 4: "right"}.get(quarter, "center")
            d.text(x, bottom + 4, f"{100 - quarter * 25}%", Style(SMALL, SOFT, align))


def graph(
    d: Display,
    box: Box,
    curves: Sequence[tuple[Points, RGB]],
    now: tuple[float, float] | None = None,
) -> None:
    """curves: [([(mV, %)], colour)]; full battery on the left, as it drains."""
    volts = [mv for curve, _ in curves for mv, _ in curve] or [3000, 4200]
    low = int(min(volts) // 200 * 200)
    high = max(int(-(-max(volts) // 200) * 200), low + 200)
    left, right, top, bottom = _plot_area(box)

    def px(pct: float) -> int:
        return int(left + (100 - pct) / 100 * (right - left))

    def py(mv: float) -> int:
        return int(bottom - (min(max(mv, low), high) - low) / (high - low) * (bottom - top))

    _axes(d, box, low, high)
    for curve, color in curves:
        for (v0, p0), (v1, p1) in itertools.pairwise(curve):
            d.line((px(p0), py(v0)), (px(p1), py(v1)), color, 3)
    if now:
        mv, pct = now
        d.pill((px(pct) - 8, py(mv) - 7, 18, 18), INK, 9)
        d.pill((px(pct) - 5, py(mv) - 4, 12, 12), TEXT, 6)


# --- screens -----------------------------------------------------------------


class Item(NamedTuple):
    """A line of a menu."""

    glyph: str
    label: str
    value: str
    action: Callable[[], object]


class Menu:
    """A list, and below a short one a panel."""

    overlay = False

    def __init__(
        self,
        title: str,
        items: Callable[[App], list[Item]],
        panel: Callable[[App, Display], None] | None = None,
        *,
        back: str = "back",
        at: int = 0,
    ) -> None:
        """Items are asked for again on every draw and key."""
        self.title, self.items, self.panel = title, items, panel
        self.back, self.at, self.top = back, at, 0
        self.live = title == "calibrate"

    def draw(self, app: App, d: Display) -> None:
        """Draw the list, its panel and the hints."""
        items = self.items(app)
        self.at = min(self.at, len(items) - 1)
        self.top = max(self.at - ROWS + 1, min(self.top, self.at))
        for n, item in enumerate(items[self.top : self.top + ROWS]):
            y, on = BAR + n * PITCH, n + self.top == self.at
            color = INK if on else TEXT
            if on:
                d.pill((0, y, W, PITCH - 2), GOLD)
            d.glyph((7, y + 9), item.glyph, 24, color)
            room = W - 48 - (d.width(item.value, LIST) + 16 if item.value else 0)
            d.text(37, y + 4, item.label, Style(LIST, color, limit=room))
            d.text(W - 11, y + 4, item.value, Style(LIST, color, "right"))
        if self.panel:
            self.panel(app, d)
        note = "v" + VERSION if self.back == "exit" else ""
        if len(items) > ROWS:
            note = f"{self.at + 1} / {len(items)}"
        d.text(W - 11, H - 32, note, Style(SMALL, SOFT, "right"))
        hint_bar(d, [("a", t("select")), ("b", t(self.back))], H - 41)

    def key(self, app: App, key: str) -> None:
        """Move, choose or go back."""
        items = self.items(app)
        if key in {"up", "down"}:
            self.at = (self.at + (1 if key == "down" else -1)) % len(items)
        elif key == "a":
            items[self.at].action()
        elif key == "b":
            app.pop()


class Message:
    """Text with scrolling. With `yes`, A goes on and B goes back."""

    overlay, live = True, False
    WIDTH, FIT = 576, 10  # of the panel, and its lines when full

    def __init__(
        self,
        title: str,
        text: str,
        yes: Callable[[], object] | None = None,
        *,
        label: str = "continue",
        color: RGB = EDGE,
    ) -> None:
        """Start at the top."""
        self.title, self.text, self.yes = title, text, yes
        self.label, self.color = label, color
        self.top, self.last = 0, 0

    def draw(self, _app: App, d: Display) -> None:
        """Draw the visible lines, scroll bar and hints."""
        lines = d.wrap(self.text, LIST, self.WIDTH - 48)
        self.last = max(0, len(lines) - self.FIT)
        self.top = min(self.top, self.last)
        tall = min(len(lines), self.FIT) * LINE
        x, h = (W - self.WIDTH) // 2, tall + 122
        y = (H - h) // 2
        titled(d, (x, y, self.WIDTH, h), self.title, self.color)
        for n, line in enumerate(lines[self.top : self.top + self.FIT]):
            heading = line.isupper() and len(line) > HEADING_MIN
            style = Style(LIST, EDGE if heading else TEXT)
            d.text(x + 20, y + 58 + n * LINE, line, style)
        if self.last:
            size = tall * self.FIT // len(lines)
            track = x + self.WIDTH - 14
            d.pill((track, y + 60, 6, tall), TRACK, 3)
            d.pill((track, y + 60 + (tall - size) * self.top // self.last, 6, size), GOLD, 3)
        d.rect((x + 16, y + h - 52, self.WIDTH - 32, 1), RULE)
        hints = [("a", t(self.label)), ("b", t("back"))] if self.yes else [("a", t("ok"))]
        if self.last:
            hints.insert(0, ("ud", t("scroll")))
        hint_bar(d, hints, y + h - 44, center=True)

    def key(self, app: App, key: str) -> None:
        """Scroll, go on or close."""
        if key == "down":
            self.top = min(self.top + 3, self.last)
        elif key == "up":
            self.top = max(self.top - 3, 0)
        elif key == "a":
            app.pop()
            if self.yes:
                self.yes()
        elif key == "b":
            app.pop()


class Ask:
    """A question with two answers; it starts on the one that changes nothing."""

    overlay, live = True, False
    OPTION = 42

    def __init__(
        self,
        title: str,
        text: str,
        yes: Callable[[], object],
        labels: tuple[str, str],
        *,
        at: int = 1,
    ) -> None:
        """Labels are the keys of the two answers, yes first."""
        self.title, self.text, self.yes = title, text, yes
        self.labels, self.at = labels, at

    def draw(self, _app: App, d: Display) -> None:
        """Draw the question, as narrow as MustardOS would, and the answers."""
        for percent in (60, 75, 90):
            w = W * percent // 100
            lines = d.wrap(self.text, LIST, w - 36)
            h = len(lines) * LINE + 2 * self.OPTION + 135
            if h <= H * 92 // 100:
                break
        x, y = (W - w) // 2, (H - h) // 2
        titled(d, (x, y, w, h), self.title)
        for n, line in enumerate(lines):
            d.text(W // 2, y + 55 + n * LINE, line, Style(align="center"))
        y += 64 + len(lines) * LINE
        d.rect((x + 16, y, w - 32, 1), RULE)
        for n, label in enumerate(self.labels):
            top, on = y + 9 + n * self.OPTION, n == self.at
            if on:
                d.pill((x + 16, top, w - 32, self.OPTION), GOLD, 5)
            d.text(W // 2, top + 5, t(label), Style(LIST, INK if on else TEXT, "center"))
        y += 18 + 2 * self.OPTION
        d.rect((x + 16, y, w - 32, 1), RULE)
        hint_bar(d, [("a", t("select")), ("b", t("back"))], y + 7, center=True)

    def key(self, app: App, key: str) -> None:
        """Change the answer, give it, or go back."""
        if key in {"up", "down"}:
            self.at = 1 - self.at
        elif key in {"a", "b"}:
            app.pop()
            if key == "a" and self.at == 0:
                self.yes()


class Status:
    """The live readings beside the curve in use."""

    title, overlay, live = "status", False, True

    @staticmethod
    def draw(app: App, d: Display) -> None:
        """Draw the readings and the graph."""
        i = app.info
        for n, (label, value) in enumerate((
            ("shown", i.get("shown", "--") + "%"),
            ("stock", i.get("stock", "--") + "%"),
            ("voltage", f"{number(i.get('mv')) / 1000:.3f} V"),
            ("current", f"{number(i.get('ma')):+d} mA"),
            ("state", i.get("status", "")),
            ("service_short", t(app.service())),
        )):
            y = BAR + 4 + n * PITCH
            used = d.text(14, y, t(label), Style(LIST, SOFT))
            d.text(310, y, value, Style(align="right", limit=280 - used))
        curve = app.curve()
        if curve:
            mv = number(i.get("corrected"))
            now = (mv, percent_at(curve, mv)) if mv else None
            graph(d, (330, BAR, 306, 320), [(curve, GOLD)], now)
            name = source_name(i.get("curve", ""))
            d.text(498, 372, name, Style(LIST, align="center", limit=280))
        else:
            d.text(484, 160, t("no_curve"), Style(LIST, EDGE, "center"))
            for n, line in enumerate(d.wrap(t("no_curve_status"), LIST, 270)):
                d.text(484, 196 + n * LINE, line, Style(LIST, align="center"))
        hint_bar(d, [("b", t("back"))], H - 41)

    @staticmethod
    def key(app: App, key: str) -> None:
        """Go back on A or B."""
        if key in {"a", "b"}:
            app.pop()


class Curves:
    """Curves and their values side by side; A applies when reviewing."""

    overlay, live = False, False

    def __init__(
        self,
        title: str,
        curves: Sequence[tuple[str, Points]],
        *,
        note: str = "",
        apply: Callable[[], None] | None = None,
    ) -> None:
        """Up to two (name, curve); an empty curve is left out."""
        self.title, self.note, self.apply = title, note, apply
        colors = (GOLD, TEXT)
        self.curves = [(*c, rgb) for c, rgb in zip(curves, colors, strict=False) if c[1]]

    def draw(self, _app: App, d: Display) -> None:
        """Draw the graph, the table and the note."""
        x = 46
        for name, _, color in self.curves:
            d.pill((x, 58, 16, 6), color, 3)
            x += 22 + d.text(x + 22, 49, name, Style(SMALL)) + 20
        graph(d, (8, 74, 376, 258), [(c, color) for _, c, color in reversed(self.curves)])
        d.text(448, 49, "mV", Style(SMALL, SOFT, "right"))
        columns = [(538 + 91 * n, *c) for n, c in enumerate(self.curves)]
        for right, name, _, color in columns:
            d.text(right, 49, name, Style(SMALL, color, "right", 84))
        d.rect((400, 74, W - 411, 1), GRID)
        for n, mv in enumerate(range(4100, 2999, -100)):
            y = 79 + n * 29
            d.text(448, y, str(mv), Style(18, SOFT, "right"))
            for right, _, curve, _ in columns:
                d.text(right, y, f"{int(percent_at(curve, mv))}%", Style(18, TEXT, "right"))
        for n, line in enumerate(d.wrap(self.note, SMALL, 360)[:4]):
            d.text(14, 340 + n * 23, line, Style(SMALL, SOFT))
        back = ("b", t("back"))
        hint_bar(d, [("a", t("apply")), back] if self.apply else [back], H - 41)

    def key(self, app: App, key: str) -> None:
        """Apply on A when reviewing; otherwise go back on A or B."""
        if key == "a" and self.apply:
            self.apply()
        elif key in {"a", "b"}:
            app.pop()


def review_note(source: str, f: dict[str, str]) -> str:
    """Line under a reviewed curve: source, range and, for a session, its size."""
    note = f"{source_name(source)}\n{t('range')}: {f.get('high')} to {f.get('low')} mV"
    if "minutes" in f:
        note += f"\n{t('samples')}: {f.get('samples')}, {span(number(f['minutes']) * 60)}"
    return note


class App:  # ruff: ignore[too-many-public-methods] -- panels, menus and actions share its state
    """The screen stack and what the menus do."""

    def __init__(self, display: Display) -> None:
        """Read the first info, refresh an old service and start following it."""
        self.d = display
        self.info = facts(ctl("info")[1])
        # (function, arguments) for the main thread; False: nothing to redraw
        self.done: queue.Queue[tuple[Callable[..., object], tuple[object, ...]]] = queue.Queue()
        self.busy = False
        self.running = True
        self.clock_format = clock_format()
        self.clock = time.strftime(self.clock_format)
        self._curve: tuple[tuple[str, str | None] | None, Points] = (None, [])
        first = 3 if self.step() == ENABLE else 0
        self.stack: list[Screen] = [
            Menu("app", App.main_items, App.main_panel, back="exit", at=first)
        ]
        if self.info.get("outdated") == "1":
            self.run(["update"], self.updated)
        threading.Thread(target=self._watch, daemon=True).start()

    # -- plumbing

    def _watch(self) -> None:
        while self.running:
            time.sleep(2)
            code, out, _ = ctl("info")
            if code == 0:
                self.done.put((self.refresh, (facts(out),)))

    def refresh(self, info: dict[str, str]) -> bool:
        """Take new info; returns whether the screen on show changes with it."""
        old, self.info = self.info, info
        changed = {k for k in old.keys() | info.keys() if old.get(k) != info.get(k)}
        return bool(changed if self.base().live else changed - LIVE)

    def run(self, args: list[str], then: Callable[[int, str, str], object]) -> None:
        """ctl.sh in the background, "please wait" meanwhile, then(code, out, err)."""
        self.busy = True

        def work() -> None:
            result = ctl(*args)
            info = facts(ctl("info")[1])

            def finish() -> None:
                self.busy, self.info = False, info
                self._curve = (None, [])
                then(*result)

            self.done.put((finish, ()))

        threading.Thread(target=work, daemon=True).start()

    def push(self, screen: Screen) -> None:
        """Open a screen on top."""
        self.stack.append(screen)

    def pop(self) -> None:
        """Close the top screen; closing the last one exits."""
        self.stack.pop()
        self.running = bool(self.stack)

    def base(self) -> Screen:
        """Return the last full screen: dialogues show over it."""
        return next(s for s in reversed(self.stack) if not s.overlay)

    def say(self, title: str, text: str, color: RGB = GOOD) -> None:
        """Show a message."""
        self.push(Message(title, text, color=color))

    def fail(self, code: int, err: str, extra: str = "") -> None:
        """Show what ctl.sh's exit code and stderr mean."""
        text = t(f"e{code}") if f"e{code}" in T else ""
        detail = err.replace("battery-cal: ", "")
        self.say("error", "\n\n".join(s for s in (extra, text, detail) if s), ERROR)

    def finished(self) -> bool:
        """Take what the threads left; returns whether to draw again."""
        changed = False
        while not self.done.empty():
            fn, args = self.done.get()
            changed |= fn(*args) is not False
        clock = time.strftime(self.clock_format)
        changed |= clock != self.clock
        self.clock = clock
        return changed

    def loop(self) -> None:
        """Handle input and draw until the last screen closes."""
        # Drawn only when something changes, to spare the battery; and then a few
        # times, because KMSDRM shows a frame one or two presents late.
        dirty = 4
        while self.running:
            key = self.d.poll(15 if dirty else 100)
            if key == "quit":
                return
            if key and not self.busy:
                self.stack[-1].key(self, key)
                dirty = 4
            if self.finished():
                dirty = 4
            if self.running and dirty:
                self.draw()
                dirty -= 1

    def draw(self) -> None:
        """Draw one frame."""
        d, screen, base = self.d, self.stack[-1], self.base()
        d.background()
        header(d, base.title, self.clock, self.info)
        base.draw(self, d)
        if screen is not base:
            d.rect((0, 0, W, H), (0, 0, 0), DIM)
            screen.draw(self, d)
        if self.busy:
            d.rect((0, 0, W, H), (0, 0, 0), DIM)
            titled(d, (64, 186, 512, 108), "wait")
            d.text(W // 2, 246, t("wait_text"), Style(align="center"))
        d.present()

    # -- what the panels show

    def on(self) -> bool:
        """Whether the service is running."""
        return self.info.get("running") == "1"

    def recording(self) -> bool:
        """Whether a calibration is being recorded."""
        return "recording" in self.info

    def service(self) -> str:
        """Key of the service's state."""
        return "enabled" if self.on() else "disabled"

    def step(self) -> int:
        """Next step to a working curve: 1 record, 2 apply, 3 enable, 0 none."""
        if self.info.get("curve_file"):
            return 0 if self.on() else ENABLE
        saved = number(self.info.get("sessions")) and not self.recording()
        return APPLY if saved else RECORD

    def curve(self) -> Points:
        """Return the curve in use, re-read only when it changes."""
        path = self.info.get("curve_file", "")
        key = (path, self.info.get("curve"))
        if self._curve[0] != key:
            self._curve = (key, read_points(path) if path else [])
        return self._curve[1]

    def main_panel(self, d: Display) -> None:
        """Draw the way to a first curve, until it is in use."""
        step = self.step()
        if not step:
            return
        text = f"next_{step}"
        if self.recording():
            text = "next_recording" if number(self.info.get("rec_rows")) else "next_unplug"
        frame(d, (8, 310, W - 16, 118))
        d.text(24, 318, t(text), Style(LIST, EDGE, limit=W - 48))
        for n, x in zip((RECORD, APPLY, ENABLE), (24, 190, 346), strict=True):
            if n < step:
                d.glyph((x - 3, 367), "good", 38, GOLD)
            else:
                d.pill((x, 370, 32, 32), GOLD if n == step else GRID, 16)
                d.text(x + 16, 371, str(n), Style(20, INK if n == step else TEXT, "center"))
            d.text(x + 42, 370, t(f"step_{n}"))

    def calibrate_panel(self, d: Display) -> None:
        """Draw the running recording, or how to prepare one."""
        i = self.info
        count = number(i.get("rec_rows"))
        if not (self.recording() and count):
            key = "unplug" if self.recording() else "not_recording"
            lines = d.wrap(t(key + "_text"), LIST, W - 48)
            frame(d, (8, 224, W - 16, 62 + len(lines) * LINE))
            d.text(24, 236, t(key), Style(LIST, EDGE))
            for n, line in enumerate(lines):
                d.text(24, 272 + n * LINE, line)
            return
        frame(d, (8, 224, W - 16, 196 if self.curve() else 100))
        for n, (label, value) in enumerate((
            ("time", span(number(i.get("rec_seconds")))),
            ("samples", str(count)),
            ("used", f"{i.get('rec_mah')} mAh"),
            ("voltage", f"{i.get('mv')} mV"),
        )):
            x, y = 24 + n % 2 * 312, 236 + n // 2 * 38
            d.text(x, y, t(label), Style(LIST, SOFT))
            d.text(x + 280, y, value, Style(align="right"))
        curve = self.curve()
        if curve:
            left = percent_at(curve, number(i.get("corrected") or i.get("mv")))
            d.text(24, 336, t("left"), Style(LIST, SOFT))
            d.text(W - 24, 336, f"{int(left)}%", Style(align="right"))
            d.pill((24, 382, W - 48, 16), TRACK, 8)
            d.pill((24, 382, int((W - 48) * left / 100), 16), GOLD, 8)

    # -- menus

    def main_items(self) -> list[Item]:
        """Entries of the main menu."""
        now = t("recording") if self.recording() else ""
        return [
            Item("calibrate", t("calibrate"), now, self.open_calibrate),
            Item("status", t("status"), "", lambda: self.push(Status())),
            Item("curve", t("curve"), source_name(self.info.get("curve", "")), self.open_curve),
            Item("service", t("service"), t(self.service()), self.toggle),
            Item("help", t("help"), "", lambda: self.push(Message("help", t("help_text")))),
            Item("restore", t("restore"), "", self.ask_restore),
        ]

    def calibrate_items(self) -> list[Item]:
        """Entries of the calibration menu."""
        first = (
            Item("stop", t("stop"), "", self.ask_stop)
            if self.recording()
            else Item("calibrate", t("start"), "", self.ask_start)
        )
        return [
            first,
            Item(
                "good",
                t("quality"),
                self.info.get("sessions", "0"),
                lambda: self.sessions(sources=False),
            ),
            Item("average", t("avg"), "", lambda: self.run(["average"], self.averaged)),
            Item("apply", t("apply_data"), "", lambda: self.sessions(sources=True)),
        ]

    def curve_items(self) -> list[Item]:
        """Entries of the curve menu."""
        return [
            Item("compare", t("compare"), "", self.compare),
            Item("export", t("export"), "", self.export),
        ]

    def open_calibrate(self) -> None:
        """Open the calibration menu, on Apply when that is the next step."""
        at = 3 if self.step() == APPLY else 0
        self.push(Menu("calibrate", App.calibrate_items, App.calibrate_panel, at=at))

    def open_curve(self) -> None:
        """Open the curve menu, if there is a curve."""
        if self.curve():
            self.push(Menu("curve", App.curve_items))
        else:
            self.explain_no_curve()

    def explain_no_curve(self) -> None:
        """Say how to get a first curve; A goes there."""
        text = t("no_curve_text")
        self.push(Message("no_curve", text, self.open_calibrate, label="calibrate"))

    # -- service

    def updated(self, code: int, _: str, err: str) -> None:
        """Report an update of the installed service only if it failed."""
        if code:
            self.fail(code, err, t("update_failed"))

    def toggle(self) -> None:
        """Turn the service on or off."""

        def after(code: int, _: str, err: str) -> None:
            if code == NO_CURVE:
                self.explain_no_curve()
            elif code:
                self.fail(code, err)
            elif self.on():
                self.say("service", t("on_done"))
            else:
                self.say(
                    "service", t("off_done") + ("\n\n" + t("off_rec") if self.recording() else "")
                )

        self.run(["off" if self.on() else "on"], after)

    def ask_restore(self) -> None:
        """Confirm, then uninstall: back to stock."""

        def after(code: int, _: str, err: str) -> None:
            if code:
                self.fail(code, err)
            else:
                self.say("restore", t("restored"))

        self.push(
            Ask(
                "restore",
                t("restore_ask"),
                lambda: self.run(["uninstall"], after),
                ("restore_yes", "cancel"),
            )
        )

    # -- recording

    def ask_start(self) -> None:
        """Two warnings before a recording starts."""

        def second() -> None:
            text = t("before")
            self.push(Message("before_title", text, self.start_recording, label="begin"))

        self.push(Message("plug_title", t("plug"), second, color=WARNING))

    def start_recording(self) -> None:
        """Ask ctl.sh to record."""
        self.run(
            ["record", "start"],
            lambda code, _, err: (
                self.fail(code, err) if code else self.say("started_title", t("started"))
            ),
        )

    def ask_stop(self) -> None:
        """Confirm, then stop the recording."""

        def stop() -> None:
            self.run(
                ["record", "stop"], lambda code, _, err: self.fail(code, err) if code else None
            )

        self.push(Ask("stop", t("stop_ask"), stop, ("stop_yes", "cancel")))

    # -- sessions and curves

    def sessions(self, *, sources: bool) -> None:
        """List the sessions; with `sources`, the other curves too."""

        def after(code: int, out: str, err: str) -> None:
            if code:
                self.fail(code, err)
                return
            items = [self._session_item(line, sources=sources) for line in out.splitlines()]
            if sources and (items or self.info.get("custom") == "1"):
                items += [
                    Item(s, t(s), "", lambda s=s: self.review(s)) for s in ("average", "custom")
                ]
            title = "apply_data" if sources else "quality"
            if items:
                self.push(Menu(title, lambda _: items))
            else:
                self.say(title, t("no_sessions"), WARNING)

        self.run(["sessions"], after)

    def _session_item(self, line: str, *, sources: bool) -> Item:
        """Entry for one `bcal.py sessions` line: A reviews it or shows its quality."""
        name, quality, reason, count, minutes, mah, high, low = line.split("\t")
        detail = (
            f"{source_name(name)}: {t(quality)}\n\n{t('r_' + reason)}\n\n"
            f"{t('samples')}: {count}\n"
            f"{t('time')}: {span(number(minutes) * 60)}\n"
            f"{t('range')}: {high} to {low} mV"
        )
        if mah:
            detail += f"\n{t('used')}: {mah} mAh"
        color = {"good": GOOD, "incomplete": WARNING, "bad": ERROR}[quality]

        def choose() -> None:
            if sources:
                self.review(name)
            else:
                self.say("quality", detail, color)

        return Item(quality, source_name(name), t(quality), choose)

    def review(self, source: str) -> None:
        """Derive the curve from source and show it before applying."""

        def after(code: int, out: str, err: str) -> None:
            f = facts(out)
            reason = t("r_" + f["reason"]) if f.get("reason", "ok") != "ok" else ""
            if f.get("quality") == "bad":
                self.say("bad_title", t("bad_msg") + "\n\n" + reason, ERROR)
                return
            if code:
                self.fail(code, err)
                return

            def apply() -> None:
                if not reason:
                    self.apply(source)
                    return
                self.push(
                    Ask(
                        "inc_title",
                        reason,
                        lambda: self.apply(source, "--force"),
                        ("anyway", "cancel"),
                    )
                )

            curves = ((t("new"), read_points(f["file"])), (t("in_use"), self.curve()))
            self.push(Curves("review", curves, note=review_note(source, f), apply=apply))

        self.run(["review", source], after)

    def apply(self, source: str, *force: str) -> None:
        """Put the reviewed curve in use."""

        def after(code: int, out: str, err: str) -> None:
            if code:
                self.fail(code, err)
                return
            self.pop()  # the review
            if not self.on():
                labels = ("enable", "later")
                self.push(Ask("applied_title", t("applied_off"), self.toggle, labels, at=0))
            else:
                same = "unchanged=1" in out
                self.say("applied_title", t("unchanged" if same else "applied"))

        self.run(["apply", source, *force], after)

    def averaged(self, code: int, out: str, err: str) -> None:
        """Show the report of the average just made."""
        rows = [line.split("\t") for line in out.splitlines()]
        kept = [
            f"{source_name(n)}: {dev}% ({t(rating)})"
            for kind, n, rating, dev in rows
            if kind == "session"
        ]
        left_out = [
            f"{source_name(n)}: {t('r_' + why)}" for kind, n, why, _ in rows if kind == "excluded"
        ]
        parts = []
        if code == TOO_FEW_SESSIONS:
            parts.append(t("avg_few"))
        elif code:
            self.fail(code, err)
            return
        else:
            parts += [t("avg_done"), t("deviation") + "\n" + "\n".join(kept)]
            parts += [
                t("unreliable") + " " + source_name(n) for kind, n, _, _ in rows if kind == "warn"
            ]
        if left_out:
            parts.append(t("excluded") + "\n" + "\n".join(left_out))
        if not code:
            parts.append(t("ratings"))
        self.say("report", "\n\n".join(parts), WARNING if code else GOOD)

    def compare(self) -> None:
        """Curve in use against the console's voltage table."""

        def after(code: int, out: str, err: str) -> None:
            stock = points(out)
            if code or not stock:
                self.fail(code, err, t("compare_none"))
                return
            curves = ((t("corrected"), self.curve()), (t("stock"), stock))
            self.push(Curves("compare", curves, note=t("compare_note")))

        self.run(["stock-curve"], after)

    def export(self) -> None:
        """Write the curve to custom.csv, asking before replacing it."""

        def write() -> None:
            self.run(
                ["export"],
                lambda code, _, err: (
                    self.fail(code, err) if code else self.say("export", t("exported"))
                ),
            )

        if self.info.get("custom") == "1":
            self.push(Ask("export", t("export_over"), write, ("replace", "cancel")))
        else:
            write()


def main() -> None:
    """Open the window and run the app."""
    display = Display()
    try:
        App(display).loop()
    finally:
        display.close()


if __name__ == "__main__":
    main()
