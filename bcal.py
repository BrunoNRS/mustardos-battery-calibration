#!/usr/bin/env python3
"""Battery % from voltage for MustardOS, through a recorded mV:percent curve.

Method, session checks and averaging after djparentx's
R36S-Battery-Calibration-Tool (MIT, see app/LICENSE-djparentx.txt).

    bcal.py daemon RUNDIR             publish the % (started by supervise.sh)
    bcal.py record RUNDIR LOG.csv     log one discharge
    bcal.py curve SRC OUT.conf CFG    curve from a session, custom CSV or .conf
    bcal.py sessions DIR CFG          list the sessions with their quality
    bcal.py average DIR CFG           DIR/average.conf and DIR/average.log
    bcal.py export CURVE OUT.csv      editable voltage_mv,percent file
    bcal.py stock                     the stock voltage table, mV:percent
"""

from __future__ import annotations

import csv
import glob
import itertools
import math
import operator
import os
import pathlib
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] -- mount and umount only
import sys
import time
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import NoReturn, TextIO

Config = dict[str, float]
Point = tuple[float, float]  # (mV, %)
Row = tuple[float, float, float | None, float]  # (seconds, mV at REF_MA, mA, mV)

BAT = os.environ.get("BCAL_SYSFS", "/sys/class/power_supply/battery")
AC = os.environ.get("BCAL_AC", "/sys/class/power_supply/ac/online")

DEFAULTS = {  # key: (default, min, max)
    "RES_MOHM": (200, 0, 1000),
    "REF_MA": (400, 0, 2000),
    "TAU_FALL": (15, 1, 120),
    "RISE_PER_MIN": (1, 0.1, 100),
    "INTERVAL": (5, 2, 10),
}
MV_MIN, MV_MAX = 2500, 4500  # outside: a bad reading
MA_MAX = 6000
SPIKE_MV = 250  # a jump this large must repeat once to count
MAX_BAD = 6  # bad readings in a row before stock comes back
WAKE_JUMP = 15  # points above the shown % that count as "charged asleep"
FULL_MIN_MV = 4000  # "Full" below this is not believed
STOCK_GUARD_MV = 3550  # muos-lowbattery's own guard and resistance
STOCK_GUARD_RES = 200
STOCK_EMPTY_PCT = 1  # the stock gauge at this or below: about to power off
WAKE_SAMPLES = 12  # readings after sleep in which a rise may count
WAKE_CONFIRMATIONS = 3  # high readings in a row that confirm it
WEAK_CHARGER_MA = -100  # draining this much on the charger lets the % fall
PCT_MAX = 100
MIN_POINTS = 5  # a usable curve: this many points,
START_MAX_PCT = 5  # starting no higher than this %
END_MIN_PCT = 95  # and ending no lower than this %
SLEPT_GAP_S = 2  # clocks this far apart mean the console slept
RESUME_S = 120  # a restart within this time keeps the last %
CHARGER_BACK_SAMPLES = 3  # readings on power that end a recording


class Reading(NamedTuple):
    """One look at the battery."""

    mv: float
    ma: float
    status: str
    on_power: bool
    stock: int | None = None


def log(msg: str) -> None:
    """Print a timestamped log line."""
    print(f"{time.strftime('%F %T')} {msg}", flush=True)


# pathlib rewrites "./a", "a//b" and "a/": errors must show, and fail on,
# the path as given.
def open_text(path: str, mode: str = "r", encoding: str = "utf-8") -> TextIO:
    """Open a text file named on the command line."""
    return open(path, mode, encoding=encoding)  # ruff: ignore[builtin-open] -- see above


def replace_file(src: str, dst: str) -> None:
    """Move src over dst atomically."""
    os.replace(src, dst)  # ruff: ignore[os-replace] -- see above


def load_config(path: str) -> Config:
    """Read a KEY=number file; missing or invalid values take the default."""
    cfg: Config = {k: v[0] for k, v in DEFAULTS.items()}
    try:
        with open_text(path) as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return cfg
    for line in lines:
        key, sep, value = line.split("#", 1)[0].partition("=")
        key = key.strip()
        if not sep or key not in DEFAULTS:
            continue
        _, low, high = DEFAULTS[key]
        try:
            number = float(value)
        except ValueError:
            number = math.nan
        if low <= number <= high:
            cfg[key] = number
        else:
            log(f"config: {line.strip()} ignored, using {cfg[key]}")
    return cfg


class Curve:
    """Ascending mV:percent points. Raises ValueError if unusable."""

    def __init__(self, points: list[Point]) -> None:
        """Check the points and drop repeated voltages."""
        self.points: list[Point] = []
        for mv, pct in points:
            if not (MV_MIN <= mv <= MV_MAX and 0 <= pct <= PCT_MAX):
                msg = f"point out of range: {mv}:{pct}"
                raise ValueError(msg)
            if self.points:
                last_mv, last_pct = self.points[-1]
                if mv < last_mv or pct < last_pct:
                    msg = f"not ascending at {mv}:{pct}"
                    raise ValueError(msg)
                if mv == last_mv:
                    continue
            self.points.append((mv, pct))
        if (
            len(self.points) < MIN_POINTS
            or self.points[0][1] > START_MAX_PCT
            or self.points[-1][1] < END_MIN_PCT
        ):
            msg = "curve does not cover 0-100%"
            raise ValueError(msg)

    @classmethod
    def load(cls, path: str) -> Curve:
        """Read a .conf of mV:percent lines."""
        points: list[Point] = []
        with open_text(path) as f:
            for raw in f:
                line = raw.split("#", 1)[0].strip()
                if line:
                    mv, pct = line.split(":")
                    points.append((float(mv), float(pct)))
        return cls(points)

    def percent(self, mv: float) -> float:
        """% at this voltage, interpolated and clamped to the ends."""
        pts = self.points
        if mv <= pts[0][0]:
            return float(pts[0][1])
        for (v0, p0), (v1, p1) in itertools.pairwise(pts):
            if mv <= v1:
                return p0 + (mv - v0) / (v1 - v0) * (p1 - p0)
        return float(pts[-1][1])


def shown_pct(pct: float, reading: Reading) -> int:
    """Whole % to publish for pct."""
    # The stock gauge at <= 1% on a low battery makes muos-lowbattery power
    # off cleanly. Pass that through, so this never holds it back.
    stock, on_power = reading.stock, reading.on_power
    stock_empty = stock is not None and stock <= STOCK_EMPTY_PCT and not on_power
    if stock_empty and reading.mv - min(reading.ma, 0) * STOCK_GUARD_RES / 1000 < STOCK_GUARD_MV:
        return 1
    # Never 0: mubattery then stops reading the capacity file for good.
    return max(1, min(PCT_MAX, int(pct + 1e-6)))


class Estimator:
    """Turns readings into the shown %. Pure logic: the tests replay logs."""

    def __init__(self, curve: Curve, cfg: Config, pct: float | None = None) -> None:
        """Start from pct, or from the first reading."""
        self.curve, self.cfg = curve, cfg
        self.pct = pct
        self.vref: float | None = None
        self.target: float | None = None
        self.pending: float | None = None  # an unconfirmed jump
        self.wake_left = 0  # samples in which a rise after sleep may count
        self.wake_high = 0

    def corrected(self, mv: float, ma: float) -> float:
        """Voltage expected at REF_MA of discharge (ma < 0 discharges)."""
        return mv - (ma + self.cfg["REF_MA"]) * self.cfg["RES_MOHM"] / 1000

    def _is_spike(self, vref: float) -> bool:
        if self.vref is None or abs(vref - self.vref) <= SPIKE_MV:
            self.pending = None
            return False
        if self.pending is not None and abs(vref - self.pending) <= SPIKE_MV:
            self.pending = None
            return False
        self.pending = vref
        return True

    def step(self, dt: float, reading: Reading, *, slept: bool = False) -> int:
        """Take one reading; returns the % to publish."""
        dt = min(max(dt, 0), 2 * self.cfg["INTERVAL"])
        if slept:
            self.vref = self.pending = None
            self.wake_left, self.wake_high = WAKE_SAMPLES, 0
        vref = self.corrected(reading.mv, reading.ma)
        if self.pct is not None and self._is_spike(vref):
            return shown_pct(self.pct, reading)
        self.vref = vref
        self.target = target = self.curve.percent(vref)
        full = reading.on_power and reading.status == "Full" and reading.mv >= FULL_MIN_MV
        if reading.on_power and not full:
            target = min(target, 99.0)
        if self.pct is None or full:
            self.pct = 100.0 if full else target
        elif reading.on_power:
            self.pct = self._charged(self.pct, target, dt, reading.ma)
        else:
            self.pct = self._discharged(self.pct, target, dt)
        return shown_pct(self.pct, reading)

    def _charged(self, pct: float, target: float, dt: float, ma: float) -> float:
        self.wake_left = 0
        if target > pct:
            pct += min(target - pct, self.cfg["RISE_PER_MIN"] * dt / 60)
        elif ma < WEAK_CHARGER_MA:  # the charger can't keep up
            pct = self._fall(pct, target, dt)
        return pct

    def _discharged(self, pct: float, target: float, dt: float) -> float:
        if self.wake_left:
            self.wake_left -= 1
            high = target >= pct + WAKE_JUMP
            self.wake_high = self.wake_high + 1 if high else 0
            if self.wake_high >= WAKE_CONFIRMATIONS:
                pct, self.wake_left = target, 0
        if target < pct:
            pct = self._fall(pct, target, dt)
        return pct

    def _fall(self, pct: float, target: float, dt: float) -> float:
        return pct + (target - pct) * (1 - math.exp(-dt / self.cfg["TAU_FALL"]))


def read(path: str) -> str:
    """Return the stripped text of a small file."""
    return pathlib.Path(path).read_text(encoding="utf-8").strip()


def read_battery() -> Reading | None:
    """Read sysfs; None for a bad reading."""
    try:
        mv = int(read(BAT + "/voltage_now")) / 1000
        ma = int(read(BAT + "/current_now")) / 1000
        status = read(BAT + "/status")
    except (OSError, ValueError):
        return None
    if not MV_MIN <= mv <= MV_MAX or abs(ma) > MA_MAX:
        return None
    try:
        on_power = int(read(AC)) == 1
    except (OSError, ValueError):
        on_power = status in {"Charging", "Full"}
    stock = None
    try:  # uevent still has the kernel's own % once "capacity" is covered
        for line in read(BAT + "/uevent").splitlines():
            if line.startswith("POWER_SUPPLY_CAPACITY="):
                stock = int(line.split("=", 1)[1])
    except (OSError, ValueError):
        pass
    return Reading(mv, ma, status, on_power, stock)


def clocks() -> tuple[float, float]:
    """(seconds with sleep, seconds without)."""
    return (time.clock_gettime(time.CLOCK_BOOTTIME), time.clock_gettime(time.CLOCK_MONOTONIC))


class Publisher:
    """The file bind-mounted over sysfs capacity."""

    def __init__(self, rundir: str) -> None:
        """Open the file to mount over the battery's capacity."""
        self.file = rundir + "/capacity"
        self.path = os.path.realpath(BAT + "/capacity")
        self.fd = os.open(self.file, os.O_RDWR | os.O_CREAT, 0o644)
        self.last: int | None = None

    def mounted(self) -> bool:
        """Whether something is mounted over sysfs capacity."""
        with pathlib.Path("/proc/mounts").open(encoding="utf-8") as f:
            return any(line.split()[1] == self.path for line in f)

    def publish(self, pct: int) -> None:
        """Write the % and mount the file if it is not mounted."""
        if pct != self.last:
            # In place: a rename would leave the mount on the old file.
            data = b"%d\n" % pct
            os.pwrite(self.fd, data, 0)
            os.ftruncate(self.fd, len(data))
            self.last = pct
        if not self.mounted():
            subprocess.run(["mount", "--bind", self.file, self.path], check=True)  # ruff: ignore[subprocess-without-shell-equals-true, start-process-with-partial-path] -- fixed command, own paths
            log(f"mounted over {self.path} ({pct}%)")

    def withdraw(self) -> None:
        """Unmount, so the stock % shows again."""
        for _ in range(5):
            if not self.mounted():
                return
            subprocess.run(["umount", "-l", self.path], check=False)  # ruff: ignore[subprocess-without-shell-equals-true, start-process-with-partial-path] -- fixed command, own path
            log("unmounted, stock % is back")


def write_file(path: str, text: str) -> None:
    """Replace the file through a temporary one."""
    with open_text(path + ".tmp", "w") as f:
        f.write(text)
    replace_file(path + ".tmp", path)


def saved_pct(path: str, now: float) -> float | None:
    """Give the last % of a daemon that stopped less than 2 minutes ago."""
    try:
        when, pct = map(float, read(path).split())
    except (OSError, ValueError):
        return None
    return pct if 0 <= now - when <= RESUME_S and 0 <= pct <= PCT_MAX else None


class Monitor:
    """The daemon's loop state: one reading per tick."""

    def __init__(
        self, rundir: str, est: Estimator, out: Publisher, started: tuple[float, float]
    ) -> None:
        """Count time from the started clocks()."""
        self.rundir, self.est, self.out = rundir, est, out
        self.boot, self.mono = started
        self.bad = self.beat = 0
        self.was_on: bool | None = None

    def tick(self) -> None:
        """Read, publish and beat once."""
        new_boot, new_mono = clocks()
        slept = (new_boot - self.boot) - (new_mono - self.mono) > SLEPT_GAP_S
        dt, self.boot, self.mono = new_boot - self.boot, new_boot, new_mono
        reading = read_battery()
        if reading is None:
            self.bad += 1
            if self.bad == MAX_BAD:
                log("no valid battery reading")
                self.out.withdraw()
        else:
            self.bad = 0
            self._show(dt, reading, slept=slept)
        self.beat += 1
        write_file(self.rundir + "/heartbeat", f"{self.beat}\n")

    def _show(self, dt: float, reading: Reading, *, slept: bool) -> None:
        mv, ma, status, on_power, stock = reading
        pct = self.est.step(dt, reading, slept=slept)
        self.out.publish(pct)
        write_file(self.rundir + "/state", f"{self.boot:.1f} {self.est.pct:.3f}\n")
        write_file(
            self.rundir + "/status",
            f"shown={pct} stock={stock} mv={int(mv)} ma={int(ma)} "
            f"corrected={int(self.est.corrected(mv, ma))} "
            f"curve={self.est.curve.percent(self.est.corrected(mv, ma)):.1f} "
            f"status={status.replace(' ', '_')} power={int(on_power)}\n",
        )
        if slept or on_power != self.was_on:
            cause = "wake" if slept else "charger" if on_power else "battery"
            log(f"{cause}: {int(mv)} mV {int(ma)} mA -> {pct}% (stock {stock}%)")
        self.was_on = on_power


def daemon(rundir: str) -> int:
    """Publish the % until the supervisor goes away or a signal arrives."""
    parent = os.getppid()
    cfg = load_config(rundir + "/config")
    try:
        curve = Curve.load(rundir + "/curve.conf")
    except (OSError, ValueError) as e:
        log(f"curve.conf unusable, stock % stays: {e}")
        return 3  # supervise.sh does not retry this
    log("start: " + " ".join(f"{k}={v:g}" for k, v in cfg.items()))

    def stop(*_: object) -> NoReturn:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    boot, mono = clocks()
    est = Estimator(curve, cfg, saved_pct(rundir + "/state", boot))
    out = Publisher(rundir)
    monitor = Monitor(rundir, est, out, (boot, mono))
    try:
        while os.getppid() == parent:
            monitor.tick()
            time.sleep(cfg["INTERVAL"])
        log("supervisor is gone")
        return 1
    finally:
        out.withdraw()


def record(_rundir: str, path: str) -> int:
    """Wait for the charger to come out, then log until it comes back."""
    with open_text(path, "x") as f:

        def put(line: str) -> None:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())

        put("seconds,voltage_mv,current_ma,stock_pct\n")
        _log_discharge(put)
    return 0


def _log_discharge(put: Callable[[str], None]) -> None:
    start = None
    powered = 0
    while powered < CHARGER_BACK_SAMPLES:
        r = read_battery()
        if r and r.on_power:
            powered = powered + 1 if start is not None else 0
        elif r:
            powered = 0
            now = clocks()[0]
            if start is None:
                start = now
            stock = "" if r.stock is None else r.stock
            put(f"{now - start:.0f},{r.mv:.0f},{r.ma:.0f},{stock}\n")
        time.sleep(10)


# Sessions. The voltage-range and rating limits are the original tool's,
# except LOW_MV: MustardOS switches off at 3300 mV under load, so a complete
# session here never gets down to the original's 3200.
MIN_ROWS = 30
HIGH_MV, LOW_MV = 3950, 3450
OUTLIER_POINTS = 7
MIN_MINUTES = 30
MAX_GAP_S = 180
MAX_RISES = 3
MIN_MAH = 100
MIN_FOR_OUTLIERS = 3  # good sessions needed to call one an outlier
MIN_TO_AVERAGE = 2
RATINGS = ((3, "excellent"), (6, "good"), (math.inf, "fair"))
UNRELIABLE = 8


class Session:
    """A recorded discharge: ours, or the original tool's (no current)."""

    def __init__(self, path: str, cfg: Config) -> None:
        """Read the CSV and rate it."""
        self.name = os.path.split(path)[1]
        self.rows: list[Row] = []
        # a power loss can leave null bytes
        with open(path, "rb") as f:  # ruff: ignore[builtin-open, manual-path-read] -- path as given
            raw = f.read()
        text = raw.replace(b"\0", b"").decode("utf-8", "replace")
        for row in csv.DictReader(text.splitlines()):
            try:
                t = float(row.get("seconds") or row["timestamp"])
                mv = float(row["voltage_mv"])
                ma = float(row["current_ma"]) if "current_ma" in row else None
            except (KeyError, TypeError, ValueError):
                continue  # the last line can be cut short
            if MV_MIN <= mv <= MV_MAX:
                shift = 0 if ma is None else (ma + cfg["REF_MA"]) * cfg["RES_MOHM"] / 1000
                self.rows.append((t, mv - shift, ma, mv))
        self.minutes = (self.rows[-1][0] - self.rows[0][0]) / 60 if self.rows else 0
        self.used = [0.0]  # mAh so far, or seconds when there is no current
        for a, b in itertools.pairwise(self.rows):
            rate = 1 if a[2] is None or b[2] is None else max(0, -(a[2] + b[2]) / 7200)
            self.used.append(self.used[-1] + rate * (b[0] - a[0]))
        self.has_current = bool(self.rows) and self.rows[0][2] is not None
        self.mah = self.used[-1] if self.has_current else None
        self.quality, self.reason = self._check()

    def _check(self) -> tuple[str, str]:
        fault = self._timing_fault() or self._reading_fault()
        if fault:
            return "bad", fault
        volts = [r[1] for r in self.rows]
        if max(volts) < HIGH_MV:
            return "incomplete", "top"
        if min(volts) > LOW_MV:
            return "incomplete", "bottom"
        return "good", "ok"

    def _timing_fault(self) -> str | None:
        steps = [b[0] - a[0] for a, b in itertools.pairwise(self.rows)]
        if steps and min(steps) < 0:
            return "clock"
        if len(self.rows) < MIN_ROWS or self.minutes < MIN_MINUTES:
            return "short"
        if max(steps) > max(MAX_GAP_S, 3 * sorted(steps)[len(steps) // 2]):
            return "gap"
        return None

    def _reading_fault(self) -> str | None:
        # a single dip gives one rise; a charger or a loose plug gives many
        rises = sum(b[1] - a[1] > SPIKE_MV for a, b in itertools.pairwise(self.rows))
        if rises > MAX_RISES:
            return "spikes"
        if self.mah is not None and self.mah < MIN_MAH:
            return "no_current"
        return None

    def curve(self) -> Curve:
        """% = charge left (time left without current), always ascending."""
        total = self.used[-1]
        bins: dict[int, list[float]] = {}
        # with no rows, used still holds its starting 0
        for row, used in zip(self.rows, self.used, strict=False):
            bins.setdefault(round(100 * (1 - used / total)), []).append(row[1])
        points = _pooled_means(bins)
        volts = [r[1] for r in self.rows]
        first, last = sorted(volts[:5])[2], sorted(volts[-5:])[2]
        inner = [(mv, pct) for mv, pct in points if 0 < pct < PCT_MAX]
        return Curve([
            (min(last, inner[0][0] - 1), 0),
            *inner,
            (max(first, inner[-1][0] + 1), 100),
        ])


def _pooled_means(bins: dict[int, list[float]]) -> list[Point]:
    """Ascending (mV, %) from the voltages seen at each percent."""
    # Mean voltage of each percent; neighbours out of order are pooled.
    # (Sorting them instead, as the original does, lets one early dip
    # push everything above its voltage up to that %.)
    pools: list[tuple[float, int, list[int]]] = []  # (sum, count, percents)
    for pct in sorted(bins):
        pools.append((sum(bins[pct]), len(bins[pct]), [pct]))
        while len(pools) > 1 and pools[-2][0] / pools[-2][1] >= pools[-1][0] / pools[-1][1]:
            total_mv, count, pcts = pools.pop()
            below_mv, below_count, below_pcts = pools[-1]
            pools[-1] = (below_mv + total_mv, below_count + count, below_pcts + pcts)
    return [(s / n, sum(p) / len(p)) for s, n, p in pools]


def mv_at(curve: Curve, pct: float) -> float:
    """Voltage at this %, the reverse of Curve.percent."""
    pts = curve.points
    if pct <= pts[0][1]:
        return pts[0][0]
    for (v0, p0), (v1, p1) in itertools.pairwise(pts):
        if pct <= p1 and p1 > p0:
            return v0 + (pct - p0) / (p1 - p0) * (v1 - v0)
    return pts[-1][0]


def load_custom(path: str) -> Curve:
    """voltage_mv,percent rows in any order. ValueError says what is wrong."""
    points: list[Point] = []
    with open_text(path, encoding="utf-8-sig") as f:
        text = f.read()
    text = text.replace(";", ",")  # spreadsheets in Portuguese
    for n, row in enumerate(csv.reader(text.splitlines()), 1):
        cells = [c.strip() for c in row if c.strip()]
        if not cells or cells == ["voltage_mv", "percent"]:
            continue
        try:
            mv, pct = map(float, cells)
        except ValueError:
            msg = f"line {n}: {','.join(cells)}"
            raise ValueError(msg) from None
        points.append((mv, pct))
    return Curve(sorted(points, key=operator.itemgetter(1, 0)))


def write_curve(path: str, curve: Curve, note: str = "") -> None:
    """Save a .conf, synced before it replaces the old one."""
    with open_text(path + ".tmp", "w") as f:
        f.write(f"# {note}\n")
        f.writelines(f"{mv:.1f}:{pct:.1f}\n" for mv, pct in curve.points)
        f.flush()
        os.fsync(f.fileno())
    replace_file(path + ".tmp", path)


def make_curve(src: str, dst: str, cfg: Config) -> int:
    """Curve from any source; prints key=value facts for the review."""
    quality = reason = "ok"
    if src.endswith(".conf"):
        curve = Curve.load(src)
    elif os.path.split(src)[1] == "custom.csv":
        curve = load_custom(src)
    else:
        s = Session(src, cfg)
        quality, reason = s.quality, s.reason
        mah = "" if s.mah is None else int(s.mah)
        print(f"samples={len(s.rows)}\nminutes={int(s.minutes)}\nmah={mah}")
        if quality == "bad":
            print(f"quality=bad\nreason={reason}")
            return 13
        curve = s.curve()
    high, low = int(curve.points[-1][0]), int(curve.points[0][0])
    print(f"quality={quality}\nreason={reason}\nhigh={high}\nlow={low}")
    write_curve(dst, curve, "from " + os.path.split(src)[1])
    return 0


def load_sessions(folder: str, cfg: Config) -> list[Session]:
    """Every session*.csv in the folder, by name."""
    paths = glob.glob(folder + "/session*.csv")  # ruff: ignore[glob] -- Path.glob reads "" and [] differently
    return [Session(p, cfg) for p in sorted(paths)]


def list_sessions(folder: str, cfg: Config) -> int:
    """Print one tab-separated line per session."""
    for s in load_sessions(folder, cfg):
        volts = [r[3] for r in s.rows] or [0]
        mah = "" if s.mah is None else int(s.mah)
        print(
            f"{s.name}\t{s.quality}\t{s.reason}\t{len(s.rows)}\t{int(s.minutes)}\t{mah}"
            f"\t{int(max(volts))}\t{int(min(volts))}"
        )
    return 0


Named = tuple[str, Curve]  # (session name, its curve)
Excluded = tuple[str, str, float]  # (session name, reason, deviation)
Rated = tuple[float, str, str]  # (deviation, session name, rating)


def _split_outliers(kept: list[Named]) -> tuple[list[Named], list[Excluded]]:
    low = max(c.points[0][0] for _, c in kept)
    high = min(c.points[-1][0] for _, c in kept)
    grid = range(int(low), int(high) + 1, 10)
    spread = [sorted(c.percent(v) for _, c in kept) for v in grid]
    middle = [(m[(len(m) - 1) // 2] + m[len(m) // 2]) / 2 for m in spread]
    inside: list[Named] = []
    outliers: list[Excluded] = []
    for name, c in kept:
        dev = sum(abs(c.percent(v) - m) for v, m in zip(grid, middle, strict=True)) / len(grid)
        if dev > OUTLIER_POINTS:
            outliers.append((name, "outlier", dev))
        else:
            inside.append((name, c))
    return inside, outliers


def _rate(kept: list[Named], mean: list[float]) -> list[Rated]:
    span = mean[-1] - mean[0]
    report: list[Rated] = []
    for name, c in kept:
        dev = max(abs(mv_at(c, p) - mean[p]) for p in range(3, 98)) / span * 100
        rating = next(r for limit, r in RATINGS if dev <= limit)
        report.append((dev, name, rating))
        print(f"session\t{name}\t{rating}\t{dev:.1f}")
    return report


def _write_report(path: str, report: list[Rated], excluded: list[Excluded]) -> None:
    with open_text(path, "w") as f:
        f.write(f"Battery calibration - average of sessions, {time.strftime('%F %T')}\n\n")
        f.writelines(f"{n}: max deviation {d:.1f}% ({r})\n" for d, n, r in report)
        f.write(f"\nExcluded:{'' if excluded else ' none'}\n")
        f.writelines(f"{n}: {why} {d:.1f}\n" for n, why, d in excluded)
        f.write(f"\nexcellent <= 3, good <= 6, fair > 6; outlier > {OUTLIER_POINTS} points\n")
        f.flush()
        os.fsync(f.fileno())


def average(folder: str, cfg: Config) -> int:
    """Mean of the good sessions, without outliers; prints the report."""
    sessions = load_sessions(folder, cfg)
    excluded = [(s.name, s.reason, 0.0) for s in sessions if s.quality != "good"]
    kept = [(s.name, s.curve()) for s in sessions if s.quality == "good"]
    if len(kept) >= MIN_FOR_OUTLIERS:
        kept, outliers = _split_outliers(kept)
        excluded += outliers
    for name, reason, dev in excluded:
        print(f"excluded\t{name}\t{reason}\t{dev:.1f}")
    if len(kept) < MIN_TO_AVERAGE:
        print(f"average needs 2 good sessions, found {len(kept)}", file=sys.stderr)
        return 16
    mean = [sum(mv_at(c, pct) for _, c in kept) / len(kept) for pct in range(101)]
    curve = Curve([(mv, pct) for pct, mv in enumerate(mean)])
    report = _rate(kept, mean)
    if max(report)[0] > UNRELIABLE:
        print(f"warn\t{min(report)[1]}\tbest\t{min(report)[0]:.1f}")
    write_curve(folder + "/average.conf", curve, f"average of {len(kept)} sessions")
    _write_report(folder + "/average.log", report, excluded)
    return 0


def export(src: str, dst: str) -> int:
    """Write the curve as an editable CSV, every 5%."""
    curve = Curve.load(src)
    with open_text(dst + ".tmp", "w") as f:
        f.write("voltage_mv,percent\n")
        f.writelines(f"{round(mv_at(curve, p))},{p}\n" for p in range(100, -1, -5))
        f.flush()
        os.fsync(f.fileno())
    replace_file(dst + ".tmp", dst)
    return 0


def stock_table() -> int:
    """Print the device tree's open-circuit voltages, 0 to 100% in equal steps."""
    for folder, _, files in os.walk("/sys/firmware/devicetree/base"):
        if os.path.split(folder)[1] == "battery" and "ocv_table" in files:
            raw = pathlib.Path(folder + "/ocv_table").read_bytes()
            mv = [int.from_bytes(raw[i : i + 4], "big") for i in range(0, len(raw), 4)]
            for i, v in enumerate(mv):
                print(f"{v}:{100 * i / (len(mv) - 1):.1f}")
            return 0
    return 1


def main(argv: list[str]) -> int:
    """Run one command; returns the exit code."""
    commands: dict[str, tuple[int, Callable[..., int]]] = {
        "daemon": (1, daemon),
        "record": (2, record),
        "curve": (3, lambda src, dst, cfg: make_curve(src, dst, load_config(cfg))),
        "sessions": (2, lambda d, cfg: list_sessions(d, load_config(cfg))),
        "average": (2, lambda d, cfg: average(d, load_config(cfg))),
        "export": (2, export),
        "stock": (0, stock_table),
    }
    command = commands.get(argv[0] if argv else "")
    if command is None or command[0] != len(argv) - 1:
        print(__doc__, file=sys.stderr)
        return 2
    run = command[1]
    if argv[0] == "daemon":
        return run(argv[1])
    try:
        return run(*argv[1:])
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 13


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
