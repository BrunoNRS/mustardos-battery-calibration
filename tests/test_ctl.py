#!/usr/bin/env python3
"""Tests of the real ctl.sh, from the built bundle, on a pretend console.

Runs in its own user and mount namespace (unshare), because the service mounts
a file over the battery's capacity. The console's paths become a temp folder.
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVICE = ("bcal.py", "supervise.sh", "ctl.sh")


class Console(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="bcal-ctl-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.here = self.dir / "mmc/MUOS/battery-cal"
        self.battery = self.dir / "power/battery"
        self.user_init = self.dir / "opt/config/settings/advanced/user_init"
        for d in ("mmc/MUOS/log", "run/storage/init", "power/ac", "power/battery"):
            (self.dir / d).mkdir(parents=True)
        self.user_init.parent.mkdir(parents=True)
        self.user_init.write_text("0\n")
        (self.dir / "power/ac/online").write_text("0\n")
        for name, value in {
            "capacity": "94",
            "voltage_now": "3750000",
            "current_now": "-400000",
            "status": "Discharging",
            "uevent": "POWER_SUPPLY_CAPACITY=94",
        }.items():
            (self.battery / name).write_text(value + "\n")
        self.app = self.unpack("app")
        self.addCleanup(self.ctl, "off")

    def unpack(self, name: str) -> pathlib.Path:
        """Install the bundle as Archive Manager would; paths moved to self.dir."""
        made = subprocess.run(
            [ROOT / "bin/build", self.dir / "dist"], check=True, capture_output=True, text=True
        )
        with zipfile.ZipFile(made.stdout.strip()) as z:
            z.extractall(self.dir / name)
        service = self.dir / name / "Battery Calibration/service"
        for script in ("ctl.sh", "supervise.sh"):
            text = (service / script).read_text()
            for old, new in {
                "/mnt/mmc": "mmc",
                "/run/muos": "run",
                "/opt/muos": "opt",
                "/sys/class/power_supply": "power",
            }.items():
                text = text.replace(old, f"{self.dir}/{new}")
            (service / script).write_text(text)
        return service

    def ctl(self, *args: str, app: pathlib.Path | None = None) -> int:
        env = os.environ | {
            "BCAL_SYSFS": str(self.battery),
            "BCAL_AC": str(self.dir / "power/ac/online"),
        }
        r = subprocess.run(
            ["sh", str((app or self.app) / "ctl.sh"), *args],
            env=env, check=False, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        self.out = r.stdout
        self.err = r.stderr
        return r.returncode

    def info(self) -> dict[str, str]:
        self.assertEqual(self.ctl("info"), 0, self.err)
        return dict(line.split("=", 1) for line in self.out.splitlines())

    def shown(self) -> int:
        return int((self.battery / "capacity").read_text())

    def give_curve(self) -> None:
        records = self.here / "records"
        records.mkdir(parents=True, exist_ok=True)
        points = "".join(f"{3300 + 9 * p},{p}\n" for p in range(0, 101, 5))
        (records / "custom.csv").write_text("voltage_mv,percent\n" + points)
        self.assertEqual(self.ctl("apply", "custom"), 0, self.err)

    def test_no_curve_changes_nothing(self) -> None:
        for command in ("on", "install"):
            self.assertEqual(self.ctl(command), 17)
        self.assertFalse(self.here.exists())
        self.assertEqual(self.user_init.read_text(), "0\n")
        self.assertEqual(self.shown(), 94)
        info = self.info()
        self.assertEqual((info["installed"], info["outdated"]), ("0", "0"))
        self.assertNotIn("curve_file", info)

    def test_apply_on_off_restore(self) -> None:
        self.give_curve()
        self.assertEqual(self.ctl("on"), 0, self.err)
        self.assertNotEqual(self.shown(), 94)
        info = self.info()
        self.assertEqual((info["running"], info["outdated"], info["curve"]), ("1", "0", "custom"))
        self.assertEqual(self.user_init.read_text(), "1\n")
        self.assertEqual(self.ctl("off"), 0, self.err)
        self.assertEqual(self.shown(), 94)
        self.assertEqual(self.ctl("on"), 0, self.err)
        self.assertEqual(self.ctl("uninstall"), 0, self.err)
        self.assertEqual(self.shown(), 94)
        self.assertEqual(self.user_init.read_text(), "0\n")
        self.assertEqual([p.name for p in self.here.iterdir()], ["records"])
        self.assertEqual(self.ctl("on"), 17)

    def test_update_replaces_the_service(self) -> None:
        self.give_curve()
        self.assertEqual(self.ctl("on"), 0, self.err)
        curve = (self.here / "curve.conf").read_text()
        old = (self.dir / "run/battery-cal/pid").read_text()
        newer = self.unpack("newer")
        with (newer / "bcal.py").open("a") as f:
            f.write("# newer\n")
        self.app = newer
        self.assertEqual(self.info()["outdated"], "1")
        self.assertEqual(self.ctl("update"), 0, self.err)
        for name in SERVICE:
            self.assertEqual((self.here / name).read_bytes(), (newer / name).read_bytes())
        info = self.info()
        self.assertEqual((info["running"], info["outdated"]), ("1", "0"))
        self.assertNotEqual((self.dir / "run/battery-cal/pid").read_text(), old)
        self.assertEqual((self.here / "curve.conf").read_text(), curve)

    def test_update_keeps_the_service_off(self) -> None:
        self.give_curve()
        self.assertEqual(self.ctl("on"), 0, self.err)
        self.assertEqual(self.ctl("off"), 0, self.err)
        with (self.app / "bcal.py").open("a") as f:
            f.write("# newer\n")
        self.assertEqual(self.ctl("update"), 0, self.err)
        self.assertEqual(self.info()["running"], "0")
        self.assertEqual(self.ctl("boot"), 0, self.err)
        time.sleep(1)
        self.assertEqual(self.info()["running"], "0")

    def test_boot_starts_the_installed_copy(self) -> None:
        self.give_curve()
        self.assertEqual(self.ctl("on"), 0, self.err)
        self.assertEqual(self.ctl("off"), 0, self.err)
        (self.here / "off").unlink()
        self.assertEqual(self.ctl("boot", app=self.here), 0, self.err)
        time.sleep(3)
        self.assertEqual(self.info()["running"], "1")

    def test_no_curve_ships(self) -> None:
        names = {p.name for p in self.app.iterdir()}
        self.assertEqual(names, {*SERVICE, "config"})
        self.assertEqual(self.ctl("review", "november"), 12)


if __name__ == "__main__":
    if "BCAL_UNSHARED" not in os.environ:
        env = os.environ | {"BCAL_UNSHARED": "1"}
        os.execvpe("unshare", ["unshare", "-rm", sys.executable, *sys.argv], env)
    unittest.main()
