import asyncio
import fcntl
import glob
import json
import os

import decky

# The Ally MCU configuration interface is the HID device that the kernel's
# hid-asus-ally driver adds its gamepad attributes to.
CONFIG_ATTR_GLOB = "/sys/bus/hid/devices/0003:0B05:*/vibration_intensity"
# Gamepad interface that accepts rumble output reports
GAMEPAD_INTERFACE = ":1.5"
BOOT_SOUND_ATTR = "/sys/class/firmware-attributes/asus-armoury/attributes/boot_sound/current_value"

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
FLAGS = ("link_motors", "link_sticks", "link_triggers")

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
}
CONTROLLER_DEFAULT_KEYS = [k for k in RANGES if k.startswith(("stick_", "trigger_"))]

REAPPLY_INTERVAL = 30.0
WATCH_INTERVAL = 2.0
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

    async def _watch(self) -> None:
        device = find_config_device()
        last_device = device["node"] if device else None
        last_suspends = suspend_count()
        since_apply = 0.0
        while True:
            await asyncio.sleep(WATCH_INTERVAL)
            since_apply += WATCH_INTERVAL
            device = find_config_device()
            node = device["node"] if device else None
            suspends = suspend_count()
            if node != last_device and node is not None:
                await self._apply_with_retry("controller connected")
                since_apply = 0.0
            elif suspends != last_suspends:
                for delay in RESUME_REAPPLY_DELAYS:
                    await asyncio.sleep(delay)
                    await self._apply_with_retry("resumed")
                since_apply = 0.0
            elif node is not None and since_apply >= REAPPLY_INTERVAL:
                await self._apply_with_retry("periodic")
                since_apply = 0.0
            last_device = node
            last_suspends = suspends

    async def get_state(self) -> dict:
        state = dict(self.settings)
        state["available"] = find_config_device() is not None
        state["boot_sound"] = read_boot_sound()
        state["ranges"] = RANGES
        return state

    async def update(self, changes: dict) -> dict:
        for key, value in changes.items():
            if key in RANGES:
                low, high = RANGES[key]
                self.settings[key] = max(low, min(high, int(value)))
            elif key in FLAGS:
                self.settings[key] = bool(value)
            else:
                decky.logger.warning(f"Ignoring unknown setting {key}")
        self._save_settings()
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
