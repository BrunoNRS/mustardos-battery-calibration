#!/usr/bin/env python3
"""python3 battery-cal/tests/test_gui.py [pictures DIR].

Walks the app offscreen with a stand-in ctl.sh that runs the real bcal.py on
made-up sessions, and checks that no text is cut or leaves the screen.
BCAL_FONT picks the font on a PC.
"""

from __future__ import annotations

import ctypes
import os
import pathlib
import queue
import shutil
import sys
import tempfile
import time
import unittest

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_RENDER_DRIVER", "software")
sys.dont_write_bytecode = True
sys.path[:0] = [ROOT + "/app", ROOT]

import gui  # ruff: ignore[module-import-not-at-top-of-file] -- needs the path above

PICTURES: str | None = None
gui.WINDOW = 0
FAKE = """#!/bin/sh
d=%(dir)s; tool() { python3 -I %(root)s/bcal.py "$@"; }
fail() { echo "battery-cal: $2" >&2; exit $1; }
put() { sed -i "/^$1=/d" $d/info; echo "$1=$2" >> $d/info; }
echo "$*" >> $d/calls
case "$1" in
info) cat $d/info ;;
on) grep -q '^curve_file=' $d/info || fail 17 "no curve yet"; put running 1 ;;
off) put running 0 ;;
uninstall) put running 0; put curve ""; sed -i '/^curve_file=/d' $d/info ;;
update) [ ! -e $d/no_update ] || fail 1 "could not copy bcal.py"; put outdated 0 ;;
record) [ ! -e $d/not_full ] || fail 10 "charge fully first (3900 mV)"
  if [ "$2" = start ]; then for k in recording rec_seconds rec_mah rec_rows; do put $k 0; done
  else sed -i '/^rec/d' $d/info; fi ;;
sessions) tool sessions $d /none ;;
average) tool average $d /none ;;
export) : ;;
stock-curve) i=0; for v in 3165 3400 3500 3600 3650 3690 3720 3760 3820 3900 4000; do
  echo "$v:$i"; i=$((i + 10)); done ;;
review|apply) f=$d/$2; [ $2 != average ] || f=$d/average.conf; [ $2 != custom ] || f=$d/custom.csv
  [ -f $f ] || fail 12 "$f not found"
  echo file=$d/preview.conf
  out=$(tool curve $f $d/preview.conf /none); rc=$?; echo "$out"; [ $rc = 0 ] || exit $rc
  [ $1 = apply ] || exit 0
  case "$out$3" in *quality=incomplete*--force) ;; *quality=incomplete*) fail 15 "partial" ;; esac
  cp $d/preview.conf $d/curve.conf; put curve $2; put curve_file $d/curve.conf ;;
*) fail 2 "usage" ;;
esac
"""
INFO = """installed=1
running=1
shown=63
stock=94
mv=3712
ma=-548
status=Discharging
power=0
corrected=3741
curve=session-20261227-0930.csv
curve_file=%(dir)s/curve.conf
custom=1
sessions=4
outdated=0
"""
NEW = """installed=0
running=0
shown=94
stock=94
mv=4152
ma=120
status=Charging
power=1
corrected=
curve=
custom=0
sessions=0
"""
CURVE = "3250:0\n3450:10\n3600:30\n3700:50\n3800:70\n3950:88\n4150:100\n"


def session(path: str, minutes: int = 300, low: int = 3250, bend: int = 0) -> None:
    n = minutes * 6
    with pathlib.Path(path).open("w", encoding="utf-8") as f:
        f.write("seconds,voltage_mv,current_ma,stock_pct\n")
        for i in range(n):
            x = i / n
            mv = 4150 - (4150 - low) * x + bend * 4 * x * (1 - x)
            f.write(f"{i * 10},{int(mv)},-400,90\n")


def stand_in(info: str) -> str:
    """Return a new folder with ctl.sh, the info it prints and a curve."""
    folder = tempfile.mkdtemp()
    for name, text in (
        ("ctl.sh", FAKE % {"dir": folder, "root": ROOT}),
        ("info", info.replace("%(dir)s", folder)),
        ("curve.conf", CURVE),
    ):
        pathlib.Path(folder, name).write_text(text, encoding="utf-8")
    gui.CTL = folder + "/ctl.sh"
    if "BCAL_FONT" in os.environ:
        gui.FONTS = [os.environ["BCAL_FONT"]]
    return folder


class Checked(gui.Display):
    """Remembers every text that was cut or left the screen."""

    def __init__(self) -> None:
        """Start with nothing cut."""
        super().__init__()
        self.cut: list[str] = []

    def text(self, x: int, y: int, text: str, style: gui.Style = gui.PLAIN) -> int:
        full = self.width(text, style.size)
        left = x - {"left": 0, "right": full, "center": full // 2}[style.align]
        if full > (style.limit or gui.W) or left < 0 or left + full > gui.W:
            self.cut.append(text)
        return super().text(x, y, text, style)


class Case(unittest.TestCase):
    def folder(self, info: str) -> None:
        self.dir = stand_in(info)
        self.addCleanup(shutil.rmtree, self.dir)

    def start(self) -> None:
        self.display = Checked()
        self.addCleanup(self.display.close)
        self.app = gui.App(self.display)
        self.app.clock = "02:28 PM"
        self.app.draw()

    def tearDown(self) -> None:
        self.assertEqual(self.display.cut, [])

    def settle(self) -> None:
        end = time.monotonic() + 20
        while self.app.busy and time.monotonic() < end:
            try:
                fn, args = self.app.done.get(timeout=0.1)
                fn(*args)
            except queue.Empty:
                pass
        self.assertFalse(self.app.busy)

    def press(self, *keys: str) -> None:
        for key in keys:
            self.app.stack[-1].key(self.app, key)
            self.settle()
            if self.app.running:
                self.app.draw()

    def at(self, title: str) -> None:
        self.assertEqual(self.app.stack[-1].title, title)

    def row(self) -> str:
        """Glyph of the chosen line."""
        menu = self.app.stack[-1]
        return menu.items(self.app)[menu.at].glyph

    def set_info(self, **values: str) -> None:
        self.app.info = {**self.app.info, **values}

    def picture(self, name: str) -> None:
        self.app.draw()
        if not PICTURES:
            return
        d = self.display
        pixels = (ctypes.c_uint8 * (gui.W * gui.H * 3))()
        d.sdl.SDL_RenderReadPixels.argtypes = [ctypes.c_void_p] * 2 + [
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        d.sdl.SDL_RenderReadPixels(d.ren, None, 0x17101803, pixels, gui.W * 3)  # RGB24
        ppm = f"{PICTURES}/{name}.ppm"
        pathlib.Path(ppm).write_bytes(b"P6 %d %d 255\n" % (gui.W, gui.H) + bytes(pixels))

    def calls(self) -> list[str]:
        return pathlib.Path(self.dir + "/calls").read_text(encoding="utf-8").splitlines()


class Walk(Case):
    """A console with a curve in use and four sessions."""

    def setUp(self) -> None:
        self.folder(INFO)
        session(self.dir + "/session-20261227-0930.csv")
        session(self.dir + "/session-20261229-1015.csv", bend=60)
        session(self.dir + "/session-20261230-1015.csv", low=3600)
        session(self.dir + "/session-20261231-0800.csv", minutes=12)
        self.start()

    def test_status_and_recording(self) -> None:
        self.picture("01-main")
        self.press("down", "a")
        self.at("status")
        self.picture("02-status")
        self.press("b", "up", "a")
        self.at("calibrate")
        self.picture("03-calibrate")
        self.press("a")
        self.at("plug_title")
        self.picture("04-plug")
        self.press("a")
        self.at("before_title")
        self.picture("05-before")
        self.assertNotIn("record start", self.calls())
        self.press("a")
        self.at("started_title")
        self.picture("06-started")
        self.assertIn("record start", self.calls())
        self.press("a")
        self.picture("07-unplug")
        self.set_info(rec_rows="412", rec_seconds="4120", rec_mah="611")
        self.picture("08-recording")
        self.press("a")
        self.at("stop")
        self.picture("09-stop")
        self.press("a")  # starts on Cancel
        self.assertTrue(self.app.recording())
        self.press("a", "up", "a")
        self.assertFalse(self.app.recording())

    def test_sessions(self) -> None:
        self.press("a", "down", "a")
        self.at("quality")
        self.picture("10-sessions")
        self.press("down", "down", "a")
        self.picture("11-incomplete")
        self.press("a", "b", "down", "a")
        self.at("report")
        self.picture("12-report")

    def test_apply(self) -> None:
        self.press("a", "up", "a")
        self.at("apply_data")
        self.picture("13-apply")
        self.press("down", "a")
        self.at("review")
        self.picture("14-review")
        self.press("a")
        self.at("applied_title")
        self.picture("15-applied")
        self.press("a", "down", "a", "a")
        self.at("inc_title")
        self.picture("16-incomplete-apply")
        self.press("a")  # Cancel
        self.at("review")
        self.assertFalse([c for c in self.calls() if "--force" in c])
        self.press("a", "up", "a")
        self.at("applied_title")
        self.assertIn("apply session-20261230-1015.csv --force", self.calls())
        self.press("a", "down", "a")
        self.at("bad_title")
        self.picture("17-bad")
        self.press("a", "down", "a")
        self.at("error")
        self.picture("18-error-no-average")

    def test_curves_and_service(self) -> None:
        self.press("down", "down", "a")
        self.at("curve")
        self.picture("19-curve")
        self.press("a")
        self.at("compare")
        self.picture("20-compare")
        self.press("b", "down", "a")
        self.at("export")
        self.picture("21-export-over")
        self.press("a")
        self.assertNotIn("export", self.calls())
        self.press("a", "up", "a")
        self.assertIn("export", self.calls())
        self.picture("22-exported")
        self.press("a", "b", "down", "a")
        self.at("service")
        self.picture("23-disabled")
        self.assertFalse(self.app.on())
        self.press("a")
        self.picture("24-main-step-3")

    def test_help_and_restore(self) -> None:
        self.press("up", "up", "a")
        self.at("help")
        self.picture("25-help")
        self.press(*["down"] * 20)
        self.picture("26-help-end")
        self.press("a", "down", "a")
        self.at("restore")
        self.picture("27-restore")
        self.press("a")
        self.assertNotIn("uninstall", self.calls())
        self.press("a", "up", "a")
        self.assertIn("uninstall", self.calls())
        self.picture("28-restored")
        self.press("a", "b")
        self.assertFalse(self.app.running)

    def test_long_list(self) -> None:
        for day in range(1, 11):
            session(f"{self.dir}/session-202611{day:02d}-1200.csv")
        self.press("a", "up", "a", "up")
        self.picture("29-long-list")
        self.assertEqual(self.row(), "custom")

    def test_low_and_charging(self) -> None:
        self.set_info(shown="100", status="Not charging", ma="-1548", stock="100")
        self.press("down", "a")
        self.picture("30-full")
        self.set_info(shown="7")
        self.picture("31-low")
        self.set_info(status="Charging", shown="41")
        self.picture("32-charging")

    def test_only_visible_changes_redraw(self) -> None:
        info = self.app.info
        self.assertFalse(self.app.refresh(dict(info)))
        self.assertFalse(self.app.refresh({**info, "ma": "-300"}))
        self.assertTrue(self.app.refresh({**info, "shown": "62"}))
        self.press("down", "a")  # the status shows the current
        self.assertTrue(self.app.refresh({**info, "shown": "62", "ma": "-200"}))
        self.assertFalse(self.app.finished() and self.app.finished())


class NoCurve(Case):
    """A console where the app was just installed."""

    def setUp(self) -> None:
        self.folder(NEW)
        self.start()

    def test_from_nothing_to_a_working_curve(self) -> None:
        self.assertEqual(self.app.step(), 1)
        self.picture("40-new-main")
        self.press("down", "a")
        self.picture("41-new-status")
        self.press("b", "up", "a")
        self.assertEqual(self.row(), "calibrate")
        self.picture("42-new-calibrate")
        self.press("a", "a", "a", "a", "b")
        self.picture("43-new-unplug")
        self.set_info(rec_rows="9")
        self.picture("44-new-recording")
        self.press("a", "a", "up", "a", "b")

        session(self.dir + "/session-20261227-0930.csv")
        self.set_info(sessions="1")
        self.assertEqual(self.app.step(), 2)
        self.picture("45-new-step-2")
        self.press("a")
        self.assertEqual(self.row(), "apply")
        self.press("a", "a")
        self.at("review")
        self.picture("46-new-review")
        self.press("a")
        self.at("applied_title")
        self.picture("47-new-enable")
        self.press("a")
        self.assertIn("on", self.calls())
        self.assertTrue(self.app.on())
        self.assertEqual(self.app.step(), 0)

    def test_not_now(self) -> None:
        session(self.dir + "/session-20261227-0930.csv")
        self.set_info(sessions="1")
        self.press("a", "a", "a", "a", "down", "a")
        self.assertNotIn("on", self.calls())
        self.assertEqual(self.app.step(), 3)

    def test_enable_leads_to_recording(self) -> None:
        self.press("down", "down", "down", "a")
        self.assertIn("on", self.calls())
        self.at("no_curve")
        self.picture("48-no-curve")
        self.press("a")
        self.at("calibrate")

    def test_curve_menu_leads_to_recording(self) -> None:
        self.press("down", "down", "a")
        self.at("no_curve")

    def test_no_sessions(self) -> None:
        self.press("a", "up", "a")
        self.at("apply_data")
        self.picture("49-no-sessions")

    def test_average_of_nothing(self) -> None:
        self.press("a", "down", "down", "a")
        self.at("report")
        self.picture("50-too-few")

    def test_not_full(self) -> None:
        pathlib.Path(self.dir + "/not_full").touch()
        self.press("a", "a", "a", "a")
        self.at("error")
        self.assertIn("not full", self.app.stack[-1].text)
        self.picture("51-not-full")


class Update(Case):
    """The service on the console is older than the app's."""

    def setUp(self) -> None:
        self.folder(INFO.replace("outdated=0", "outdated=1"))

    def test_runs_once(self) -> None:
        self.start()
        self.assertTrue(self.app.busy)
        self.picture("60-updating")
        self.settle()
        self.at("app")
        self.press("down", "up")
        self.assertEqual(self.calls().count("update"), 1)

    def test_failure_is_shown(self) -> None:
        pathlib.Path(self.dir + "/no_update").touch()
        self.start()
        self.settle()
        self.at("error")
        self.assertIn("could not be updated", self.app.stack[-1].text)
        self.picture("61-update-failed")
        self.press("a")
        self.at("app")
        self.assertEqual(self.calls().count("update"), 1)

    def test_not_needed(self) -> None:
        for line in ("outdated=0\n", ""):  # an older ctl.sh prints no such line
            info = INFO.replace("outdated=0\n", line).replace("%(dir)s", self.dir)
            pathlib.Path(self.dir + "/info").write_text(info, encoding="utf-8")
            self.start()
            self.assertFalse(self.app.busy)
        self.assertNotIn("update", self.calls())


class Parts(unittest.TestCase):
    def test_number(self) -> None:
        for text in ("inf", "-inf", "nan", "1e999", "", "x", None):
            self.assertEqual(gui.number(text, 7), 7, text)
        self.assertEqual(gui.number("-12.9"), -12)

    def test_points_skip_what_cannot_be_drawn(self) -> None:
        self.assertEqual(gui.points("inf:5\n3600:nan\nx\n3700:50 # note\n"), [(3700, 50)])

    def test_clock_follows_the_console(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            gui.CLOCK = folder
            self.assertEqual(gui.clock_format(), "%I:%M %p")
            for notation, expected in (("0", "%I:%M %p"), ("1", "%H:%M"), ("5", "%H:%M")):
                pathlib.Path(folder, "notation").write_text(notation, encoding="utf-8")
                self.assertEqual(gui.clock_format(), expected)

    def test_glyphs_stay_in_their_box(self) -> None:
        for name, shapes in gui.GLYPHS.items():
            alpha = gui.drawn(shapes, 24, 1)[3::4]
            self.assertGreater(max(alpha), 200, name)
            self.assertLess(max(alpha[:24] + alpha[-24:] + alpha[::24] + alpha[23::24]), 60, name)

    def test_version_line(self) -> None:
        source = pathlib.Path(gui.__file__).read_text(encoding="utf-8")
        self.assertIn('\nVERSION = "1.0.0"\n', source)


if __name__ == "__main__":
    if sys.argv[1:2] == ["pictures"]:
        PICTURES = sys.argv[2]
        pathlib.Path(PICTURES).mkdir(exist_ok=True, parents=True)
        del sys.argv[1:]
    unittest.main()
