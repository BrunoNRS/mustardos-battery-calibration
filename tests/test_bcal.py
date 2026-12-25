#!/usr/bin/env python3
"""python3 battery-cal/tests/test_bcal.py   (add "report" for the replay table)."""

from __future__ import annotations

import pathlib
import re
import sys
import tempfile
import unittest
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent))

import bcal  # ruff: ignore[module-import-not-at-top-of-file] -- needs the path above

HANG = HERE / "logs"
CURVE = bcal.Curve.load(str(HERE / "../curve-nov.conf"))
CFG: bcal.Config = {k: v[0] for k, v in bcal.DEFAULTS.items()}
LOGS = [
    "204558.log",
    "discharge-1220-0755.log",
    "discharge-1220-0808.log",
    "darkosen/battlog-1220-1213.txt",
    "darkosen/battlog-1220-1245.txt",
    "darkosen/battlog-1220-1518.txt",
]
LINE = re.compile(r"up=([\d.]+) (\d+)% (\d+)mV (-?\d+)mA (?:ac=(\d)|st=([\w ]+?) bl)")


Sample = tuple[float, int, int, int, str, bool]  # (uptime, stock %, mv, ma, status, on_power)


def readings(name: str) -> list[Sample]:
    """[(uptime, stock %, mv, ma, status, on_power)]."""
    text = (HANG / name).read_text(encoding="utf-8")
    out: list[Sample] = []
    for m in LINE.finditer(text):
        up, pct, mv, ma, ac, st = m.groups()
        on = ac == "1" if ac is not None else st in {"Charging", "Full"}
        st = st or ("Charging" if on else "Discharging")
        out.append((float(up), int(pct), int(mv), int(ma), st, on))
    return out


class System:
    """What mubattery (3 s, 2 points a time) and muos-lowbattery (10 s) do."""

    def __init__(self, up: float, pct: int) -> None:
        """Start both at the first reading."""
        self.menu = pct
        self.poll_menu, self.poll_low = up + 3, up + 10

    def poll(self, up: float, pct: int) -> bool:
        """Poll until `up`; True if muos-lowbattery saw 25% or less."""
        low = False
        while self.poll_menu <= up:
            self.menu += max(-2, min(2, pct - self.menu))
            self.poll_menu += 3
            if self.poll_menu > self.poll_low:
                self.poll_low += 10
                low = low or self.menu <= 25
        return low


Trace = list[tuple[float, int]]  # [(uptime, %)]


def replay(name: str, cfg: bcal.Config = CFG) -> tuple[Trace, Trace, float | None]:
    """[(uptime, shown %)], [(uptime, menu %)], uptime of the warning."""
    est = bcal.Estimator(CURVE, cfg)
    rows = readings(name)
    shown: Trace = []
    menu: Trace = []
    warn, last = None, rows[0][0]
    system = None
    for up, stock, mv, ma, st, on in rows:
        # what the system did with the previous value up to this reading
        low = system is not None and system.poll(up, shown[-1][1])
        if low and not on and warn is None:
            warn = up
        pct = est.step(up - last, bcal.Reading(mv, ma, st, on, stock))
        last = up
        if system is None:
            system = System(up, pct)
        shown.append((up, pct))
        menu.append((up, system.menu))
    return shown, menu, warn


def reading(
    mv: float, ma: float, status: str = "Discharging", *, on: bool = False, stock: int | None = None
) -> bcal.Reading:
    return bcal.Reading(mv, ma, status, on, stock)


def feed(est: bcal.Estimator, n: int, r: bcal.Reading, *, slept: bool = False) -> int:
    for _ in range(n):
        pct = est.step(5, r, slept=slept)
    return pct


class Replay(unittest.TestCase):
    def test_0808_crosses_low_battery(self) -> None:
        shown, _, warn = replay("discharge-1220-0808.log")
        self.assertIsNotNone(warn)
        self.assertGreater(shown[0][1], 25)
        crossed = [up for up, p in shown if p <= 25]
        self.assertTrue(crossed and crossed[0] < shown[-1][0])

    def test_deaths_end_low(self) -> None:
        for name in LOGS[2], LOGS[3], LOGS[5]:
            self.assertLessEqual(replay(name)[0][-1][1], 25, name)

    def test_never_rises_on_battery(self) -> None:
        for name in LOGS:
            rows, (shown, _, _) = readings(name), replay(name)
            for i in range(1, len(rows)):
                if not rows[i][5]:
                    self.assertLessEqual(shown[i][1], shown[i - 1][1], name)


class Logic(unittest.TestCase):
    @staticmethod
    def est(pct: float | None = None) -> bcal.Estimator:
        return bcal.Estimator(CURVE, CFG, pct)

    def test_load_step_is_gradual_and_does_not_bounce(self) -> None:
        est = self.est()
        before = feed(est, 5, reading(3700, -400))
        first = feed(est, 1, reading(3600, -900))  # 200 mOhm x 500 mA: fully explained
        self.assertEqual(before, first)
        low = feed(est, 10, reading(3560, -900))
        self.assertLess(low, before)
        self.assertEqual(feed(est, 20, reading(3700, -400)), low)

    def test_collapse_is_followed_within_half_a_minute(self) -> None:
        est = self.est()
        feed(est, 5, reading(3600, -400))
        self.assertLessEqual(feed(est, 6, reading(3380, -400)), 15)

    def test_single_spike_ignored(self) -> None:
        est = self.est()
        before = feed(est, 5, reading(3700, -400))
        self.assertEqual(feed(est, 1, reading(2600, -400)), before)
        self.assertEqual(feed(est, 1, reading(3700, -400)), before)

    def test_plug_in_rises_slowly_and_full_is_100(self) -> None:
        est = self.est()
        before = feed(est, 5, reading(3600, -400))
        after = feed(est, 1, reading(4100, 300, "Charging", on=True))
        self.assertEqual(before, after)
        self.assertAlmostEqual(
            feed(est, 120, reading(4100, 300, "Charging", on=True)), before + 10, delta=1
        )
        self.assertLessEqual(feed(est, 9999, reading(4190, 300, "Charging", on=True)), 99)
        self.assertEqual(feed(est, 2, reading(4190, 50, "Full", on=True)), 100)
        self.assertGreaterEqual(feed(est, 1, reading(3970, -550)), 99)  # unplug

    def test_false_full(self) -> None:
        self.assertLess(feed(self.est(), 5, reading(3600, 0, "Full", on=True)), 60)

    def test_wake(self) -> None:
        est = self.est()
        before = feed(est, 5, reading(3600, -400))
        feed(est, 1, reading(3630, -400), slept=True)
        self.assertEqual(feed(est, 11, reading(3630, -400)), before)  # cell rested
        feed(est, 1, reading(3750, -400), slept=True)  # charged asleep
        self.assertGreater(feed(est, 4, reading(3750, -400)), before + 15)

    def test_never_zero(self) -> None:
        self.assertEqual(feed(self.est(), 50, reading(2900, -400)), 1)

    def test_stock_shutdown_is_passed_through(self) -> None:
        est = self.est()
        self.assertGreater(feed(est, 5, reading(3450, -400, stock=2)), 1)
        self.assertEqual(feed(est, 1, reading(3450, -400, stock=1)), 1)
        self.assertGreater(feed(self.est(), 5, reading(3700, -400, stock=0)), 1)
        self.assertGreater(feed(self.est(), 5, reading(3450, 0, "Charging", on=True, stock=0)), 1)

    def test_bad_curves(self) -> None:
        for points in (
            [],
            [(3000, 0), (4000, 100)],
            [(3000 + i, 100 - i) for i in range(100)],
            [(i, i) for i in range(100)],
        ):
            with self.assertRaises(ValueError):
                bcal.Curve(points)

    def test_config(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".conf", encoding="utf-8") as f:
            f.write("RES_MOHM=300 # x\nREF_MA=oops\nINTERVAL=0\nTAU_FALL=nan\n")
            f.flush()
            cfg = bcal.load_config(f.name)
        self.assertEqual(cfg, dict(CFG, RES_MOHM=300))
        self.assertEqual(bcal.load_config("/nonexistent"), CFG)

    def test_bad_readings(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.addCleanup(setattr, bcal, "BAT", bcal.BAT)
            bcal.BAT = d
            self.assertIsNone(bcal.read_battery())
            for mv, good in (("3700000", True), ("0", False), ("", False)):
                write_sysfs(d, mv)
                r = bcal.read_battery()
                self.assertEqual(r is not None, good)
                if good:
                    self.assertEqual(r[4], 64)


def write_sysfs(d: str, mv: str) -> None:
    for name, text in (
        ("voltage_now", mv),
        ("current_now", "-1000"),
        ("status", "Discharging"),
        ("uevent", "POWER_SUPPLY_CAPACITY=64"),
    ):
        pathlib.Path(d + "/" + name).write_text(text, encoding="utf-8")


Rows = list[list[int]]  # [[seconds, mv, ma, stock %]]


class Shape(NamedTuple):
    """A made-up discharge."""

    minutes: int = 300
    high: int = 4150
    low: int = 3250
    bend: int = 0
    mangle: Callable[[Rows], Rows] | None = None


class Sessions(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def write(self, name: str, shape: Shape | None = None) -> bcal.Session:
        """Record a made-up cell with a load that comes and goes, every 10 s."""
        minutes, high, low, bend, mangle = shape or Shape()
        n = minutes * 6
        rows: Rows = []
        for i in range(n):
            ma = -400 if i % 60 < 40 else -800
            x = i / n
            mv = high - (high - low) * x + bend * 4 * x * (1 - x)
            rows.append([i * 10, round(mv + (ma + 400) * 0.2), ma, 64])
        if mangle:
            rows = mangle(rows)
        path = f"{self.dir}/{name}"
        with pathlib.Path(path).open("w", encoding="utf-8") as f:
            f.write("seconds,voltage_mv,current_ma,stock_pct\n")
            f.writelines(f"{t},{mv},{ma},{pct}\n" for t, mv, ma, pct in rows)
            f.write("180")  # cut short by the power loss
        return bcal.Session(path, CFG)

    def test_good(self) -> None:
        s = self.write("session1.csv")
        self.assertEqual((s.quality, s.reason), ("good", "ok"))
        self.assertAlmostEqual(s.mah, 533 * 5, delta=30)
        self.assertAlmostEqual(s.curve().percent(3700), 50, delta=2)

    def test_quality(self) -> None:
        def charge(rows: Rows) -> Rows:
            for i in range(100, 1300, 200):
                for r in rows[i : i + 50]:
                    r[1] -= 400
            return rows

        for reason, shape in {
            "short": Shape(minutes=10),
            "gap": Shape(mangle=lambda r: r[:500] + r[600:]),
            "clock": Shape(mangle=lambda r: r[500:] + r[:500]),
            "spikes": Shape(mangle=charge),
            "top": Shape(high=3900),
            "bottom": Shape(low=3500),
        }.items():
            s = self.write("session1.csv", shape)
            self.assertEqual(s.reason, reason)
            self.assertEqual(s.quality, "incomplete" if reason in {"top", "bottom"} else "bad")

    def test_november_session_has_no_cliff(self) -> None:
        s = bcal.Session(str(HERE / "../session-20261116.csv"), CFG)
        self.assertEqual(s.quality, "good")
        curve = s.curve()
        steps = [curve.percent(v + 10) - curve.percent(v) for v in range(3100, 4000, 10)]
        self.assertLess(max(steps), 8)
        self.assertGreater(CURVE.percent(3812) - CURVE.percent(3802), 20)

    def test_average_excludes_outlier_and_bad(self) -> None:
        self.write("session1.csv")
        self.write("session2.csv", Shape(bend=30))
        self.write("session3.csv", Shape(bend=-300))
        self.write("session4.csv", Shape(minutes=10))
        self.assertEqual(bcal.average(self.dir, CFG), 0)
        text = pathlib.Path(self.dir + "/average.log").read_text(encoding="utf-8")
        self.assertIn("session3.csv: outlier", text)
        self.assertIn("session4.csv: short", text)
        self.assertIn("session2.csv: max deviation", text)
        self.assertAlmostEqual(
            bcal.Curve.load(self.dir + "/average.conf").percent(3715), 50, delta=2
        )

    def test_average_needs_two(self) -> None:
        self.write("session1.csv")
        self.assertEqual(bcal.average(self.dir, CFG), 16)

    def test_custom_round_trip(self) -> None:
        src, out = self.dir + "/c.conf", self.dir + "/custom.csv"
        bcal.write_curve(src, CURVE)
        bcal.export(src, out)
        curve = bcal.load_custom(out)
        for pct in range(0, 101, 5):
            self.assertAlmostEqual(bcal.mv_at(curve, pct), bcal.mv_at(CURVE, pct), delta=1)

    def test_custom_errors(self) -> None:
        for text in (
            "voltage_mv,percent\n4000,100\nabc,50\n3000,0\n",
            "4000,0\n3900,25\n3800,50\n3700,75\n3000,100\n",
            "",
        ):
            pathlib.Path(self.dir + "/custom.csv").write_text(text, encoding="utf-8")
            self.assertEqual(
                bcal.main(["curve", self.dir + "/custom.csv", self.dir + "/o.conf", "/none"]), 13
            )


def report() -> None:
    print(
        f"{'log':<32} {'stock':>13} {'new':>13} {'menu':>6} {'<=25 before':>11} {'warn before':>11}"
    )
    for name in LOGS:
        rows, (shown, menu, warn) = readings(name), replay(name)
        end = rows[-1][0]
        low = next((up for up, p in shown if p <= 25), None)
        low_before = "-" if low is None else f"{int(end - low)} s"
        warn_before = "-" if warn is None else f"{int(end - warn)} s"
        print(
            f"{name:<32} {rows[0][1]:5d} -> {rows[-1][1]:3d}% "
            f"{shown[0][1]:5d} -> {shown[-1][1]:3d}% {menu[-1][1]:5d}% "
            f"{low_before:>11} {warn_before:>11}"
        )
    print("\ndischarge-1220-0808, seconds between <=25% and the end:")
    for res in 100, 200, 420:
        for ref in 300, 400, 500:
            shown = replay(LOGS[2], dict(CFG, RES_MOHM=res, REF_MA=ref))[0]
            low = next((up for up, p in shown if p <= 25), None)
            left = "never" if low is None else f"{int(shown[-1][0] - low)} s"
            print(f"  RES_MOHM={res} REF_MA={ref}: {left}, last {shown[-1][1]}%")


if __name__ == "__main__":
    report() if sys.argv[1:] == ["report"] else unittest.main()
