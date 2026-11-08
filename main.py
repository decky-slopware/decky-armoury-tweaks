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

MCU_REPORT_ID = 0x5A
MCU_CODE_PAGE = 0xD1
MCU_SET_VIBRATION_INTENSITY = 0x06
MCU_REPORT_SIZE = 64
RUMBLE_REPORT_ID = 0x0D

# The kernel's sysfs attribute rejects values above 64 (it means 0x64), so
# larger values are only sent to the MCU directly.
SYSFS_INTENSITY_MAX = 64
INTENSITY_MAX = 100

DEFAULT_SETTINGS = {"vibration_left": 100, "vibration_right": 100, "link_motors": True}

REAPPLY_INTERVAL = 30.0
WATCH_INTERVAL = 2.0
APPLY_RETRIES = 5


def hid_set_feature(node: str, report: bytes) -> None:
    request = 0xC0000000 | (len(report) << 16) | (ord("H") << 8) | 0x06
    fd = os.open(node, os.O_RDWR)
    try:
        fcntl.ioctl(fd, request, bytearray(report))
    finally:
        os.close(fd)


def find_config_device():
    paths = sorted(glob.glob(CONFIG_ATTR_GLOB))
    if not paths:
        return None
    hid_dir = os.path.dirname(paths[0])
    try:
        hidraw = os.listdir(os.path.join(hid_dir, "hidraw"))[0]
    except (OSError, IndexError):
        return None
    return {"attr": paths[0], "node": "/dev/" + hidraw}


def find_gamepad_node():
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        real = os.path.realpath(path)
        parts = real.split("/")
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


def clamp_intensity(value) -> int:
    return max(0, min(INTENSITY_MAX, int(value)))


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

    def _apply_vibration(self) -> bool:
        device = find_config_device()
        if device is None:
            return False
        left = clamp_intensity(self.settings["vibration_left"])
        right = clamp_intensity(self.settings["vibration_right"])

        # Keep the kernel's cached value in sync where it allows it, so it
        # restores ours rather than its default when it reconfigures the MCU.
        if left <= SYSFS_INTENSITY_MAX and right <= SYSFS_INTENSITY_MAX:
            try:
                with open(device["attr"], "w") as f:
                    f.write(f"{left} {right}")
            except OSError as e:
                decky.logger.warning(f"sysfs vibration_intensity write failed: {e}")

        report = bytearray(MCU_REPORT_SIZE)
        report[0:6] = bytes([MCU_REPORT_ID, MCU_CODE_PAGE, MCU_SET_VIBRATION_INTENSITY, 0x02, left, right])
        hid_set_feature(device["node"], bytes(report))
        return True

    async def _apply_with_retry(self, reason: str) -> None:
        for attempt in range(APPLY_RETRIES):
            try:
                if self._apply_vibration():
                    decky.logger.info(
                        f"Applied vibration intensity {self.settings['vibration_left']}/"
                        f"{self.settings['vibration_right']} ({reason})"
                    )
                return
            except OSError as e:
                # The MCU rejects writes for a moment after resume or reconnect
                decky.logger.debug(f"Vibration apply attempt {attempt + 1} failed: {e}")
                await asyncio.sleep(0.5 * (attempt + 1))
        decky.logger.warning(f"Giving up applying vibration intensity ({reason})")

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
                await asyncio.sleep(1.0)
                await self._apply_with_retry("resumed")
                since_apply = 0.0
            elif node is not None and since_apply >= REAPPLY_INTERVAL:
                await self._apply_with_retry("periodic")
                since_apply = 0.0
            last_device = node
            last_suspends = suspends

    async def get_state(self) -> dict:
        return {
            "available": find_config_device() is not None,
            "vibration_left": self.settings["vibration_left"],
            "vibration_right": self.settings["vibration_right"],
            "link_motors": self.settings["link_motors"],
        }

    async def set_vibration(self, left: int, right: int) -> dict:
        self.settings["vibration_left"] = clamp_intensity(left)
        self.settings["vibration_right"] = clamp_intensity(right)
        self._save_settings()
        await self._apply_with_retry("changed")
        return await self.get_state()

    async def set_link_motors(self, linked: bool) -> dict:
        self.settings["link_motors"] = bool(linked)
        self._save_settings()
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

    async def _uninstall(self):
        self.settings = dict(DEFAULT_SETTINGS)
        try:
            self._apply_vibration()
        except OSError as e:
            decky.logger.warning(f"Could not restore default vibration intensity: {e}")
