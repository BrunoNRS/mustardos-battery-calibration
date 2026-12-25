# Battery Calibration for MustardOS (R36S)

My R36S once said 94% when the battery was nearly dead. This app ignores the system's counter and works out the percentage from the battery voltage, using a discharge recorded on your own console.

It only fixes the number. Your battery won't last any longer.

It's made for the unofficial [MustardOS-R36S-port](https://github.com/laurorual/MustardOS-R36S-port), v1.3.3, at 640x480.

## Install

1. Download the `.muxapp` from [Releases](https://github.com/BrunoNRS/mustardos-battery-calibration/releases).
2. Copy it to the `ARCHIVE` folder on the SD card.
3. On the console, install it from Applications > Archive Manager.

Do the same to update. You'll keep seeing the stock percentage until you record and apply a curve.

## Calibrate

Don't bother if the battery is swollen or worn out, or if its plug is loose. The curve will be wrong.

1. Charge the console while it's off, until the light goes out. Turn it on with the cable still in.
2. In the app, go to Calibrate Battery > Start New Calibration, then unplug the charger.
3. Play until it turns itself off. This takes hours. You can close the app, but don't charge the console or let it sleep.
4. Charge it, turn it on, and pick your session in Calibrate Battery > Apply Calibration Data.
5. Enable the battery service.

To go back to the stock percentage, use Restore Stock. It keeps your recordings.

The app doesn't change the system partition, and the low-voltage shutdown still works. It does turn on MustardOS's "User Init Scripts" setting so the service can start at boot.

## Development

`bin/build` puts the `.muxapp` in `dist/`.

You can also install over Wi-Fi. You'll need `sshpass` on the PC:

```
cp config.env.example config.env   # set your console's IP
bin/bcal install
bin/bcal status
bin/bcal on                        # or off
bin/bcal uninstall
```

The tests run on a PC and need SDL2 and SDL2_ttf. Set `BCAL_FONT` to any .ttf file.

```
python3 tests/test_bcal.py
python3 tests/test_ctl.py
BCAL_FONT=/path/to/font.ttf python3 tests/test_gui.py
BCAL_FONT=/path/to/font.ttf python3 tests/test_loop.py
```

To save a picture of every screen, run `tests/test_gui.py pictures DIR`.

`config` has the internal resistance and reference current used in the calculation. The reference current is a guess based on one console. `curve-nov.conf` and `session-20261116.csv` also come from one console and are only there for the tests, so don't use them on yours.

## Credits

Based on djparentx's [R36S Battery Calibration Tool](https://github.com/djparentx/R36S-Battery-Calibration-Tool) (MIT, see `app/LICENSE-djparentx.txt`).

## License

MIT, see `LICENSE`.
