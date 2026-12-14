# Armoury Tweaks

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin with the controller and
fan settings that Armoury Crate has on Windows, for the ROG Ally and Ally X on SteamOS. Made and
used on an Ally X.

## What it does

* **Vibration:** intensity per motor, up to the MCU's full 100. The kernel's sysfs attribute
  rejects values above 64, so the plugin writes the MCU feature report directly.
* **Sticks and triggers:** inner and outer deadzones, and anti-deadzone for the sticks.
* **Boot sound:** turns the POST sound on or off through `asus-armoury`.
* **Fans:** leave the firmware curve alone (the default), use the ASUS Turbo curve, or edit a
  custom 8-point curve per fan. The panel shows live fan speeds.

Settings are applied on startup, after resume and when the controller reconnects. Nothing polls
the MCU in between; the fan check reads two sysfs flags every 10 seconds.

## Notes

* Needs the `root` flag, since it writes hidraw feature reports and hwmon files.
* Fan curves go through the `asus_custom_fan_curve` hwmon. Past the last point of a curve the
  firmware runs the fans at full speed, so keep the last point at a high temperature.
* The firmware smooths fan changes over a long window. A new curve can take a while to show up
  in the fan speed.

## Building

```sh
pnpm install
pnpm build
```

Copy `dist/`, `main.py`, `plugin.json`, `package.json` and `LICENSE` into
`~/homebrew/plugins/Armoury Tweaks` and restart Decky.

## License

BSD 3-Clause, see [LICENSE](LICENSE).
