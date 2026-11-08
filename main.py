import asyncio
import fcntl
import glob
import json
import math
import os

import decky

# The Ally MCU configuration interface is the HID device that the kernel's
# hid-asus-ally driver adds its gamepad attributes to.
CONFIG_ATTR_GLOB = "/sys/bus/hid/devices/0003:0B05:*/vibration_intensity"
# Gamepad interface that accepts rumble output reports
GAMEPAD_INTERFACE = ":1.5"
BOOT_SOUND_ATTR = "/sys/class/firmware-attributes/asus-armoury/attributes/boot_sound/current_value"
# Sustained power limit (W), set by SimpleDeckyTDP
TDP_ATTR = "/sys/class/firmware-attributes/asus-armoury/attributes/ppt_pl1_spl/current_value"
FAN_CURVE_HWMON = "asus_custom_fan_curve"
FAN_RPM_HWMON = "asus"
CPU_TEMP_HWMON = "k10temp"

MCU_REPORT_ID = 0x5A
MCU_CODE_PAGE = 0xD1
MCU_REPORT_SIZE = 64
MCU_SET_STICK_DEADZONES = 0x04
MCU_SET_TRIGGER_DEADZONES = 0x05
MCU_SET_VIBRATION_INTENSITY = 0x06
MCU_SET_ANTI_DEADZONES = 0x18
RUMBLE_REPORT_ID = 0x0D

# The kernel's sysfs attributes reject values above 64 (it means 0x64), so
# larger values are only sent to the MCU directly.
SYSFS_PERCENT_MAX = 64
ANTI_DEADZONE_MAX = 32

# Value ranges (inclusive) for every setting the frontend may change
RANGES = {
    "vibration_left": (0, 100),
    "vibration_right": (0, 100),
    "stick_inner_left": (0, 100),
    "stick_inner_right": (0, 100),
    "stick_outer_left": (0, 100),
    "stick_outer_right": (0, 100),
    "stick_anti_left": (0, ANTI_DEADZONE_MAX),
    "stick_anti_right": (0, ANTI_DEADZONE_MAX),
    "trigger_inner_left": (0, 100),
    "trigger_inner_right": (0, 100),
    "trigger_outer_left": (0, 100),
    "trigger_outer_right": (0, 100),
}
FLAGS = ("link_motors", "link_sticks", "link_triggers", "fan_link")

# Fan curves: speed in percent per temperature point, one curve per fan
# (pwm1 is the CPU fan, pwm2 the GPU fan). pwm values in sysfs are 0-255.
# The presets are the BIOS curves of the ASUS thermal modes (Silent is
# throttle_thermal_policy 2, Performance 0, Turbo 1), read from an Ally X.
FAN_PRESETS = {
    "asus_silent": {
        "temps": [33, 39, 43, 43, 43, 43, 43, 43],
        "cpu": [1, 5, 9, 9, 9, 9, 9, 9],
        "gpu": [1, 12, 23, 30, 30, 30, 30, 30],
    },
    "asus_performance": {
        "temps": [33, 41, 44, 46, 51, 51, 51, 51],
        "cpu": [1, 5, 9, 17, 17, 17, 17, 17],
        "gpu": [1, 8, 15, 26, 37, 37, 37, 37],
    },
    "asus_turbo": {
        "temps": [33, 42, 50, 56, 62, 69, 69, 69],
        "cpu": [5, 17, 29, 42, 50, 62, 62, 62],
        "gpu": [8, 15, 23, 41, 59, 78, 78, 78],
    },
}
FAN_MODES = ("firmware", "auto_tdp", "asus_silent", "asus_performance", "asus_turbo", "custom")
# Match TDP mode: the ASUS curve for the mode closest to the sustained power
# limit. The Ally X modes run at about 13 W (Silent), 17 W (Performance) and
# 25-30 W (Turbo), so these are the midpoints: (below this many W, preset).
FAN_TDP_PRESETS = [(15, "asus_silent"), (21, "asus_performance")]
FAN_TDP_FALLBACK = "asus_turbo"
# Custom curves use the Turbo points, extended so they can keep rising past 69 °C
FAN_TEMPS = [33, 42, 50, 56, 62, 69, 75, 80]
FAN_CUSTOM_DEFAULT = {
    "cpu": [5, 17, 29, 42, 50, 62, 75, 90],
    "gpu": [8, 15, 23, 41, 59, 78, 85, 95],
}
FAN_NAMES = {1: "cpu", 2: "gpu"}
# Firmware fan curve enable values
FAN_ENABLE_CUSTOM = 1
FAN_ENABLE_FIRMWARE_RESET = 3

DEFAULT_SETTINGS = {
    "vibration_left": 100,
    "vibration_right": 100,
    "stick_inner_left": 0,
    "stick_inner_right": 0,
    "stick_outer_left": 100,
    "stick_outer_right": 100,
    "stick_anti_left": 0,
    "stick_anti_right": 0,
    "trigger_inner_left": 0,
    "trigger_inner_right": 0,
    "trigger_outer_left": 100,
    "trigger_outer_right": 100,
    "link_motors": True,
    "link_sticks": True,
    "link_triggers": True,
    "fan_mode": "firmware",
    "fan_link": True,
    "fan_custom_cpu": list(FAN_CUSTOM_DEFAULT["cpu"]),
    "fan_custom_gpu": list(FAN_CUSTOM_DEFAULT["gpu"]),
}
CONTROLLER_DEFAULT_KEYS = [k for k in RANGES if k.startswith(("stick_", "trigger_"))]

WATCH_INTERVAL = 10.0
APPLY_RETRIES = 5
# InputPlumber reapplies the kernel's cached MCU config shortly after resume
RESUME_REAPPLY_DELAYS = (1.0, 4.0, 5.0)


def hid_set_feature(node: str, report: bytes) -> None:
    request = 0xC0000000 | (len(report) << 16) | (ord("H") << 8) | 0x06
    fd = os.open(node, os.O_RDWR)
    try:
        fcntl.ioctl(fd, request, bytearray(report))
    finally:
        os.close(fd)


def mcu_report(command: int, *values: int) -> bytes:
    report = bytearray(MCU_REPORT_SIZE)
    report[0:4] = bytes([MCU_REPORT_ID, MCU_CODE_PAGE, command, len(values)])
    report[4 : 4 + len(values)] = bytes(values)
    return bytes(report)


def find_config_device():
    paths = sorted(glob.glob(CONFIG_ATTR_GLOB))
    if not paths:
        return None
    hid_dir = os.path.dirname(paths[0])
    try:
        hidraw = os.listdir(os.path.join(hid_dir, "hidraw"))[0]
    except (OSError, IndexError):
        return None
    return {"dir": hid_dir, "node": "/dev/" + hidraw}


def find_gamepad_node():
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        parts = os.path.realpath(path).split("/")
        if len(parts) < 4 or not parts[-4].endswith(GAMEPAD_INTERFACE):
            continue
        if "0003:0B05:" not in parts[-3]:
            continue
        return "/dev/" + os.path.basename(path)
    return None


def suspend_count() -> int:
    try:
        with open("/sys/power/suspend_stats/success") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return -1


def write_sysfs(path: str, value: str) -> None:
    try:
        with open(path, "w") as f:
            f.write(value)
    except OSError as e:
        decky.logger.warning(f"Writing {path} failed: {e}")


_hwmon_cache = {}


def _hwmon_name(path: str):
    try:
        with open(os.path.join(path, "name")) as f:
            return f.read().strip()
    except OSError:
        return None


def find_hwmon(name: str):
    cached = _hwmon_cache.get(name)
    if cached is not None and _hwmon_name(cached) == name:
        return cached
    for path in glob.glob("/sys/class/hwmon/hwmon*"):
        if _hwmon_name(path) == name:
            _hwmon_cache[name] = path
            return path
    return None


def read_int(path: str):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def safe_fan_curve(percents) -> list:
    """Clamp a curve to 0-100%, never decreasing."""
    padded = list(percents)[: len(FAN_TEMPS)] + [100] * (len(FAN_TEMPS) - len(percents))
    curve = []
    for value in padded:
        value = max(0, min(100, int(value)))
        curve.append(max(value, curve[-1]) if curve else value)
    return curve


def percent_to_pwm(percent: int) -> int:
    # The kernel converts back with a floor, so round up to keep the percent
    return min(255, math.ceil(percent * 255 / 100))


def read_boot_sound():
    try:
        with open(BOOT_SOUND_ATTR) as f:
            return f.read().strip() == "1"
    except OSError:
        return None


class Plugin:
    def _settings_path(self) -> str:
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")

    def _load_settings(self) -> None:
        self.settings = dict(DEFAULT_SETTINGS)
        try:
            with open(self._settings_path()) as f:
                saved = json.load(f)
            for key in DEFAULT_SETTINGS:
                if key in saved:
                    self.settings[key] = saved[key]
            if self.settings["fan_mode"] not in FAN_MODES:
                self.settings["fan_mode"] = "firmware"
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            decky.logger.warning(f"Could not read settings, using defaults: {e}")

    def _save_settings(self) -> None:
        os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
        with open(self._settings_path(), "w") as f:
            json.dump(self.settings, f, indent=2)

    def _value(self, key: str) -> int:
        low, high = RANGES[key]
        return max(low, min(high, int(self.settings[key])))

    def _deadzone(self, kind: str, side: str):
        inner = self._value(f"{kind}_inner_{side}")
        outer = self._value(f"{kind}_outer_{side}")
        return min(inner, outer), outer

    def _apply_controller(self) -> bool:
        device = find_config_device()
        if device is None:
            return False
        s = self._value
        ls = self._deadzone("stick", "left")
        rs = self._deadzone("stick", "right")
        lt = self._deadzone("trigger", "left")
        rt = self._deadzone("trigger", "right")
        reports = [
            mcu_report(MCU_SET_VIBRATION_INTENSITY, s("vibration_left"), s("vibration_right")),
            mcu_report(MCU_SET_STICK_DEADZONES, *ls, *rs),
            mcu_report(MCU_SET_TRIGGER_DEADZONES, *lt, *rt),
            mcu_report(MCU_SET_ANTI_DEADZONES, s("stick_anti_left"), s("stick_anti_right")),
        ]
        for report in reports:
            hid_set_feature(device["node"], report)

        # Keep the kernel's cached values in sync where it accepts them, so it
        # restores ours rather than its defaults when it reconfigures the MCU.
        hid_dir = device["dir"]
        if max(s("vibration_left"), s("vibration_right")) <= SYSFS_PERCENT_MAX:
            write_sysfs(os.path.join(hid_dir, "vibration_intensity"), f"{s('vibration_left')} {s('vibration_right')}")
        for attr, (inner, outer) in (
            ("axis_xy_left", ls),
            ("axis_xy_right", rs),
            ("axis_z_left", lt),
            ("axis_z_right", rt),
        ):
            if outer <= SYSFS_PERCENT_MAX:
                write_sysfs(os.path.join(hid_dir, attr, "deadzone"), f"{inner} {outer}")
        write_sysfs(os.path.join(hid_dir, "axis_xy_left", "anti_deadzone"), str(s("stick_anti_left")))
        write_sysfs(os.path.join(hid_dir, "axis_xy_right", "anti_deadzone"), str(s("stick_anti_right")))
        return True

    async def _apply_with_retry(self, reason: str) -> None:
        for attempt in range(APPLY_RETRIES):
            try:
                if self._apply_controller():
                    decky.logger.info(f"Applied controller settings ({reason})")
                return
            except OSError as e:
                # The MCU rejects writes for a moment after resume or reconnect
                decky.logger.debug(f"Apply attempt {attempt + 1} failed: {e}")
                await asyncio.sleep(0.5 * (attempt + 1))
        decky.logger.warning(f"Giving up applying controller settings ({reason})")

    def _tdp_preset(self) -> str:
        tdp = read_int(TDP_ATTR)
        if tdp is not None:
            for limit, preset in FAN_TDP_PRESETS:
                if tdp < limit:
                    return preset
        return FAN_TDP_FALLBACK

    def _fan_curve(self, fan: int):
        """Temperatures and speeds in percent of the selected curve for a fan."""
        mode = self.settings["fan_mode"]
        if mode == "auto_tdp":
            mode = self._tdp_preset()
        if mode in FAN_PRESETS:
            preset = FAN_PRESETS[mode]
            return preset["temps"], preset[FAN_NAMES[fan]]
        name = "cpu" if self.settings["fan_link"] else FAN_NAMES[fan]
        return FAN_TEMPS, safe_fan_curve(self.settings[f"fan_custom_{name}"])

    def _ensure_fans(self, force: bool = False) -> None:
        """Make the firmware use the selected fan curves. Without force this
        only checks the enable flags, which the kernel clears when it resets a
        curve (e.g. on a thermal profile change)."""
        hwmon = find_hwmon(FAN_CURVE_HWMON)
        if hwmon is None:
            return
        label = self.settings["fan_mode"]
        if label == "auto_tdp":
            preset = self._tdp_preset()
            if preset != getattr(self, "auto_preset", None):
                force = True
            self.auto_preset = preset
            label = f"auto_tdp ({preset}, {read_int(TDP_ATTR)} W)"
        for fan in FAN_NAMES:
            enable_path = os.path.join(hwmon, f"pwm{fan}_enable")
            enabled = read_int(enable_path)
            if enabled is None:
                continue
            if self.settings["fan_mode"] == "firmware":
                if enabled == FAN_ENABLE_CUSTOM:
                    write_sysfs(enable_path, str(FAN_ENABLE_FIRMWARE_RESET))
                    decky.logger.info(f"Restored the firmware curve for the {FAN_NAMES[fan]} fan")
                continue

            if not force and enabled == FAN_ENABLE_CUSTOM:
                continue
            temps, percents = self._fan_curve(fan)
            pwms = [percent_to_pwm(p) for p in percents]
            # Writing any point disables the custom curve, so enable it last
            for i, (temp, pwm) in enumerate(zip(temps, pwms), start=1):
                write_sysfs(os.path.join(hwmon, f"pwm{fan}_auto_point{i}_temp"), str(temp))
                write_sysfs(os.path.join(hwmon, f"pwm{fan}_auto_point{i}_pwm"), str(pwm))
            write_sysfs(enable_path, str(FAN_ENABLE_CUSTOM))
            decky.logger.info(f"Applied {label} curve to the {FAN_NAMES[fan]} fan")

    def _ensure_fans_safely(self, force: bool = False) -> None:
        try:
            self._ensure_fans(force)
        except Exception as e:
            decky.logger.warning(f"Fan curve update failed: {e}")

    async def _watch(self) -> None:
        device = find_config_device()
        last_device = device["node"] if device else None
        last_suspends = suspend_count()
        while True:
            await asyncio.sleep(WATCH_INTERVAL)
            self._ensure_fans_safely()
            device = find_config_device()
            node = device["node"] if device else None
            suspends = suspend_count()
            if node != last_device and node is not None:
                await self._apply_with_retry("controller connected")
            elif suspends != last_suspends:
                for delay in RESUME_REAPPLY_DELAYS:
                    await asyncio.sleep(delay)
                    await self._apply_with_retry("resumed")
                # The firmware may drop the curve in sleep while the kernel
                # still reports it as enabled
                self._ensure_fans_safely(force=True)
            last_device = node
            last_suspends = suspends

    async def get_state(self) -> dict:
        state = dict(self.settings)
        state["available"] = find_config_device() is not None
        state["boot_sound"] = read_boot_sound()
        state["ranges"] = RANGES
        state["fans_available"] = find_hwmon(FAN_CURVE_HWMON) is not None
        state["fan_temps"] = FAN_TEMPS
        state["fan_presets"] = FAN_PRESETS
        state["fan_custom_cpu"] = safe_fan_curve(self.settings["fan_custom_cpu"])
        state["fan_custom_gpu"] = safe_fan_curve(self.settings["fan_custom_gpu"])
        return state

    async def get_fans(self) -> dict:
        rpm_hwmon = find_hwmon(FAN_RPM_HWMON)
        temp_hwmon = find_hwmon(CPU_TEMP_HWMON)
        fans = {}
        if rpm_hwmon is not None:
            for fan, name in FAN_NAMES.items():
                fans[name] = read_int(os.path.join(rpm_hwmon, f"fan{fan}_input"))
        temp = read_int(os.path.join(temp_hwmon, "temp1_input")) if temp_hwmon else None
        return {
            "rpm": fans,
            "temp": None if temp is None else round(temp / 1000),
            "tdp": read_int(TDP_ATTR),
            "tdp_preset": self._tdp_preset(),
        }

    async def update(self, changes: dict) -> dict:
        for key, value in changes.items():
            if key in RANGES:
                low, high = RANGES[key]
                self.settings[key] = max(low, min(high, int(value)))
            elif key in FLAGS:
                self.settings[key] = bool(value)
            elif key == "fan_mode" and value in FAN_MODES:
                self.settings[key] = value
            elif key in ("fan_custom_cpu", "fan_custom_gpu"):
                self.settings[key] = safe_fan_curve(value)
            else:
                decky.logger.warning(f"Ignoring unknown setting {key}")
        self._save_settings()
        if any(key.startswith("fan_") for key in changes):
            self._ensure_fans_safely(force=True)
        if any(not key.startswith("fan_") for key in changes):
            await self._apply_with_retry("changed")
        return await self.get_state()

    async def reset_controller(self) -> dict:
        return await self.update({key: DEFAULT_SETTINGS[key] for key in CONTROLLER_DEFAULT_KEYS})

    async def set_boot_sound(self, enabled: bool) -> dict:
        write_sysfs(BOOT_SOUND_ATTR, "1" if enabled else "0")
        return await self.get_state()

    async def test_rumble(self) -> bool:
        node = find_gamepad_node()
        if node is None:
            return False
        on = bytes([RUMBLE_REPORT_ID, 0x0F, 0x00, 0x00, 70, 70, 0xFF, 0x00, 0xEB])
        off = bytes([RUMBLE_REPORT_ID, 0x0F, 0x00, 0x00, 0, 0, 0xFF, 0x00, 0xEB])
        try:
            hid_set_feature(node, on)
            await asyncio.sleep(0.6)
        finally:
            hid_set_feature(node, off)
        return True

    async def _main(self):
        self._load_settings()
        await self._apply_with_retry("startup")
        self._ensure_fans_safely(force=True)
        self.watch_task = asyncio.get_event_loop().create_task(self._watch())

    async def _unload(self):
        task = getattr(self, "watch_task", None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _uninstall(self):
        self.settings = dict(DEFAULT_SETTINGS)
        try:
            self._apply_controller()
        except OSError as e:
            decky.logger.warning(f"Could not restore default controller settings: {e}")
        self._ensure_fans_safely()
