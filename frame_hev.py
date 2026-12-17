#!/usr/bin/env python3
"""Read the Frame battery in the HEV voice; intercept power gestures safely."""
from __future__ import annotations

import argparse
import array
import ctypes
import fcntl
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import queue
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave

LOG = logging.getLogger("frame-hev")
EV_SYN, EV_KEY, SYN_REPORT, SYN_DROPPED = 0, 1, 0, 3
KEY_POWER, KEY_AUX = 116, 353
EVENT = struct.Struct("llHHi")
GESTURES = ("single", "double", "long")
ACTIONS = ("announce", "sleep", "power-menu", "none")
DEFAULT_BINDINGS = {"single": "announce", "double": "sleep", "long": "power-menu"}
STEAM_ACTIONS = {"sleep": "short", "power-menu": "long"}
DEFAULT_ASSETS = Path(__file__).resolve().parent / "assets" / "fvox"
DEFAULT_CHARGE_SOUND = "on"
DEFAULT_CHARGE_UNPLUG_SOUND = "on"
DEFAULT_CHARGE_FULL_SOUND = "on"
DEFAULT_CHARGE_LOOP_MS = 5000
DEFAULT_CHARGE_FADE_MS = 5000
CHARGE_FADE_IN_MS = 250
CHARGE_CHUNK_FRAMES = 512
CHARGE_UNPLUG_GAIN = 1.8
CHARGE_WRITE_LEAD = 0.03
CHARGE_PIPE_BYTES = 4096
CHARGE_START_DELAY = 0.30
CHARGE_FORMATS = {1: "u8", 2: "s16"}
CHARGE_POLL_SECONDS = 5.0
DEFAULT_THRESHOLDS = "20,10,5"
DEFAULT_THRESHOLD_POLL = 120.0
DEFAULT_BEEPS = "on"
DEFAULT_BEEP_THRESHOLD = "20"
# HEV warning beeps: fvox/(p140) beep, ... — commas play _comma pauses.
BEEP_ASSETS = ("beep", "_comma")
BEEP_PITCH = 1.4
# Which gauge every announcement follows. The kernel/UPower percentage is the
# one the headset shuts down on; SteamVR's runs a few points higher (50 vs 46
# observed), which made low-battery warnings late.
DEFAULT_BATTERY_SOURCE = "kernel"
# A level re-arms this many points above itself, so a reading that drifts up
# and back down does not announce the same level twice.
THRESHOLD_HYSTERESIS = 2
STEAM = Path.home() / ".steam/steam/steamrtarm64/steam"
OPENVR_LIBRARY = "/opt/steamvr/bin/linuxarm64/libopenvr_api.so"
WORDS = ("zero one two three four five six seven eight nine ten eleven twelve "
         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
TENS = {20: "twenty", 30: "thirty", 40: "fourty", 50: "fifty", 60: "sixty",
        70: "seventy", 80: "eighty", 90: "ninety"}


class GestureController:
    """Resolve single, double, and long gestures without losing the first tap.

    The intertap window begins on release. Repeats and very short bounce pulses
    are ignored. A second press reserves the first until its outcome is known.
    """
    def __init__(self, double_tap=0.350, long_hold=1.0, debounce=0.025):
        self.double_tap, self.long_hold, self.debounce = double_tap, long_hold, debounce
        self.reset()

    def reset(self):
        self.down = None
        self.pending = None
        self.second = False
        self.held_action = False
        self.last_release = None

    def tick(self, now):
        actions = []
        if self.down is not None and not self.held_action and now >= self.down + self.long_hold:
            # A held second press takes precedence: dispatching the reserved
            # single first could suspend Steam before its long-press menu opens.
            self.pending = None
            self.second = False
            self.held_action = True
            actions.append("long")
        if self.down is None and self.pending is not None and now >= self.pending + self.double_tap:
            self.pending = None
            actions.append("single")
        return actions

    def event(self, value, now):
        if value == 2:  # Linux key repeat is never another tap.
            return self.tick(now)
        actions = self.tick(now)
        if value == 1 and self.down is None:
            if self.last_release is not None and now - self.last_release < self.debounce:
                return actions
            self.down = now
            self.second = self.pending is not None
            self.held_action = False
        elif value == 0 and self.down is not None:
            duration = now - self.down
            self.down = None
            self.last_release = now
            if self.held_action:
                self.held_action = False
            elif duration >= self.debounce:
                if self.second:
                    self.pending = None
                    actions.append("double")
                else:
                    self.pending = now
            self.second = False
        return actions

    def deadline(self):
        """Next gesture decision, or None when input can wait indefinitely."""
        if self.down is not None:
            return None if self.held_action else self.down + self.long_hold
        return None if self.pending is None else self.pending + self.double_tap


def phrase(percent):
    if not 0 <= percent <= 100:
        raise ValueError("battery percentage must be between 0 and 100")
    if percent == 0:
        return ["armor_gone"]
    if percent == 100:
        number = ["onehundred"]
    elif percent == 25:
        number = ["twentyfive"]
    elif percent < 20:
        number = [WORDS[percent]]
    else:
        tens, units = divmod(percent, 10)
        number = [TENS[tens * 10]] + ([WORDS[units]] if units else [])
    return ["power_level_is", *number, "percent"]


def parse_thresholds(text):
    """Turn ``FRAME_HEV_THRESHOLDS`` into descending levels; blank disables."""
    cleaned = (text or "").strip().lower()
    if cleaned in ("", "off", "none", "disabled"):
        return ()
    levels = []
    for piece in cleaned.replace(",", " ").split():
        try:
            level = int(piece)
        except ValueError:
            raise ValueError(f"threshold {piece!r} is not a whole percentage") from None
        if not 1 <= level <= 99:
            raise ValueError(f"threshold {level} is outside 1-99")
        levels.append(level)
    return tuple(sorted(set(levels), reverse=True))


def parse_beep_threshold(value):
    """Turn ``FRAME_HEV_BEEP_THRESHOLD`` into a percentage limit; off disables."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"beep threshold {value!r} is not a whole percentage")
    if isinstance(value, int):
        level = value
    else:
        cleaned = str(value).strip().lower()
        if cleaned in ("", "off", "none", "disabled"):
            return None
        try:
            level = int(cleaned)
        except ValueError:
            raise ValueError(f"beep threshold {value!r} is not a whole percentage") from None
    if not 1 <= level <= 99:
        raise ValueError(f"beep threshold {level} is outside 1-99")
    return level


def announcement_beeps(percent, threshold, enabled=True, charging=False):
    """Return the warning beep count: 3 low, 2 full, 1 normal, 0 disabled.

    The three-beep low-battery warning is reserved for discharging. While the
    battery reports Charging, a low reading still gets the normal one beep.
    """
    if not enabled or threshold is None:
        return 0
    if not 0 <= percent <= 100:
        raise ValueError("battery percentage must be between 0 and 100")
    if percent <= threshold and not charging:
        return 3
    if percent == 100:
        return 2
    return 1


def parse_switch(value, name, default="on"):
    """Parse an on/off setting, accepting the aliases used by the service."""
    if isinstance(value, bool):
        return value
    text = (value if value is not None else os.environ.get(name, default)).strip().lower()
    if text in ("on", "1", "true", "yes"):
        return True
    if text in ("off", "0", "false", "no", "none", "disabled"):
        return False
    raise ValueError(f"{name} must be on or off")


def parse_beeps(value=None):
    """Return whether warning beeps are enabled."""
    return parse_switch(value, "FRAME_HEV_BEEPS", DEFAULT_BEEPS)


def parse_charge_sound(value=None):
    """Return whether plug-in charger audio is enabled."""
    return parse_switch(value, "FRAME_HEV_CHARGE_SOUND", DEFAULT_CHARGE_SOUND)


def switch_argument(name, default):
    """Build an argparse type for a named on/off setting."""
    def parse(value):
        try:
            return parse_switch(value, name, default)
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from None
    return parse


def charge_sound_argument(value):
    """argparse type for the same aliases accepted in the environment file."""
    return switch_argument("FRAME_HEV_CHARGE_SOUND", DEFAULT_CHARGE_SOUND)(value)


def beep_threshold_argument(value):
    """argparse type for the low-battery beep cutoff."""
    try:
        return parse_beep_threshold(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def beeps_argument(value):
    """argparse type for the warning beep master switch."""
    try:
        return parse_beeps(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def parse_duration_ms(value, name, default, minimum):
    """Validate a millisecond setting and return a whole number of milliseconds."""
    text = default if value is None else value
    try:
        milliseconds = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number of milliseconds") from None
    if not math.isfinite(milliseconds) or not minimum <= milliseconds <= 600_000:
        raise ValueError(f"{name} must be between {minimum} and 600000 milliseconds")
    return int(round(milliseconds))


def charge_asset(assets):
    """Locate the charger loop beside the installed or source fvox directory."""
    return Path(assets).parent / "items" / "suitcharge1.wav"


def charge_start_asset(assets):
    """Locate the charger start cue beside the installed or source fvox directory."""
    return Path(assets).parent / "items" / "suitchargeok1.wav"


def charge_unplug_asset(assets):
    """Locate the charger-off cue beside the installed or source fvox directory."""
    return Path(assets).parent / "items" / "suitchargeno1.wav"


def parse_settings(text):
    """Read a KEY=value environment file into a dict, ignoring comments."""
    values = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        values[name.strip()] = value.strip().strip("\"'")
    return values


def render_settings(original, values):
    """Rewrite the given keys in place, keeping comments and unrelated settings."""
    lines = []
    seen = set()
    for line in original.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in values:
                lines.append(f"{key}={values[key]}")
                seen.add(key)
                continue
        lines.append(line)
    for key, value in values.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    return "\n".join(lines).rstrip("\n") + "\n"


def settings_problem(text):
    """Return why a settings file would stop the service, or None when it is usable.

    Used by the control panel before it saves, so a typo cannot leave a service
    that fails every restart.
    """
    values = parse_settings(text)
    try:
        if "FRAME_HEV_THRESHOLDS" in values:
            parse_thresholds(values["FRAME_HEV_THRESHOLDS"])
        if "FRAME_HEV_VOLUME" in values:
            volume = float(values["FRAME_HEV_VOLUME"])
            if not 0 <= volume <= 1:
                return "FRAME_HEV_VOLUME must be between 0.0 and 1.0."
        if "FRAME_HEV_THRESHOLD_POLL" in values:
            if float(values["FRAME_HEV_THRESHOLD_POLL"]) < 5:
                return "FRAME_HEV_THRESHOLD_POLL must be at least 5 seconds."
        if "FRAME_HEV_BEEPS" in values:
            parse_beeps(values["FRAME_HEV_BEEPS"])
        if "FRAME_HEV_BEEP_THRESHOLD" in values:
            parse_beep_threshold(values["FRAME_HEV_BEEP_THRESHOLD"])
        if "FRAME_HEV_BUTTON" in values and values["FRAME_HEV_BUTTON"] not in ("power", "aux"):
            return "FRAME_HEV_BUTTON must be power or aux."
        source = values.get("FRAME_HEV_BATTERY_SOURCE")
        if source is not None and source not in ("kernel", "steamvr", "auto", "lowest"):
            return "FRAME_HEV_BATTERY_SOURCE must be kernel, steamvr, auto, or lowest."
        if "FRAME_HEV_CHARGE_SOUND" in values:
            parse_charge_sound(values["FRAME_HEV_CHARGE_SOUND"])
        for name in ("FRAME_HEV_CHARGE_UNPLUG_SOUND", "FRAME_HEV_CHARGE_FULL_SOUND"):
            if name in values:
                parse_switch(values[name], name)
        if "FRAME_HEV_CHARGE_LOOP_MS" in values:
            parse_duration_ms(values["FRAME_HEV_CHARGE_LOOP_MS"], "FRAME_HEV_CHARGE_LOOP_MS",
                              DEFAULT_CHARGE_LOOP_MS, 100)
        if "FRAME_HEV_CHARGE_FADE_MS" in values:
            parse_duration_ms(values["FRAME_HEV_CHARGE_FADE_MS"], "FRAME_HEV_CHARGE_FADE_MS",
                              DEFAULT_CHARGE_FADE_MS, 0)
    except ValueError as error:
        message = str(error)
        return message[:1].upper() + message[1:] + "."
    return None


def openvr_battery_percent():
    """Read SteamVR's HMD battery property in the isolated probe subprocess.

    ABI: Valve openvr_capi.h at 0924064316de3effbcd1acf1e309182a2deb1c05,
    IVRSystem_026. Its GetFloatTrackedDeviceProperty is function-table slot 23.
    Request this exact interface version; never reuse the offset with another.
    """
    library = ctypes.CDLL(OPENVR_LIBRARY)
    error_pointer = ctypes.POINTER(ctypes.c_int)
    library.VR_InitInternal.argtypes = [error_pointer, ctypes.c_int]
    library.VR_InitInternal.restype = ctypes.c_size_t
    library.VR_GetGenericInterface.argtypes = [ctypes.c_char_p, error_pointer]
    library.VR_GetGenericInterface.restype = ctypes.c_void_p
    library.VR_ShutdownInternal.argtypes = []
    library.VR_ShutdownInternal.restype = None
    error = ctypes.c_int()
    library.VR_InitInternal(ctypes.byref(error), 3)  # VRApplication_Background
    if error.value:
        raise RuntimeError(f"OpenVR background connection failed ({error.value})")
    try:
        address = library.VR_GetGenericInterface(b"FnTable:IVRSystem_026", ctypes.byref(error))
        if error.value or not address:
            raise RuntimeError(f"OpenVR IVRSystem_026 is unavailable ({error.value})")
        table = ctypes.cast(address, ctypes.POINTER(ctypes.c_void_p))
        if not table[23]:
            raise RuntimeError("OpenVR battery query is unavailable")
        get_float = ctypes.CFUNCTYPE(ctypes.c_float, ctypes.c_uint32, ctypes.c_int, error_pointer)(table[23])
        fraction = get_float(0, 1012, ctypes.byref(error))  # HMD, Prop_DeviceBatteryPercentage_Float
        if error.value or not math.isfinite(fraction) or not 0 <= fraction <= 1:
            raise RuntimeError(f"OpenVR returned an invalid HMD battery value ({error.value}, {fraction})")
        # 45% arrives as a float such as 0.449999988, so truncation is wrong.
        return int(fraction * 100 + 0.5)
    finally:
        library.VR_ShutdownInternal()


def battery_source(source=None):
    """Return a validated gauge name from an argument or the environment."""
    chosen = (source or os.environ.get("FRAME_HEV_BATTERY_SOURCE", DEFAULT_BATTERY_SOURCE)).lower()
    if chosen not in ("kernel", "steamvr", "auto", "lowest"):
        raise ValueError(f"unknown battery source {chosen!r}")
    return chosen


def read_kernel_battery():
    return read_sysfs_battery(Path("/sys/class/power_supply"))


def read_steamvr_battery():
    """Read SteamVR's HMD percentage in an isolated, short-lived process.

    Native API failures and hangs stay away from the process holding the
    power-device grab. No cached percentage or calibration offset.
    """
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "_openvr-battery"],
                            capture_output=True, text=True, check=True, timeout=2)
    report = json.loads(result.stdout)
    percent = report.get("percent") if isinstance(report, dict) else None
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError("invalid OpenVR battery probe result")
    return "openvr:hmd", percent


def choose_battery(kernel, steamvr, source=None):
    """Pick a reading from already-read gauges, without reading anything."""
    source = battery_source(source)
    if source == "kernel":
        if kernel is None:
            raise RuntimeError("kernel battery unavailable")
        return kernel
    if source == "steamvr":
        if steamvr is None:
            raise RuntimeError("SteamVR battery unavailable")
        return steamvr
    if source == "auto":
        chosen = steamvr or kernel
        if chosen is None:
            raise RuntimeError("no battery gauge available")
        return chosen
    if kernel is None and steamvr is None:
        raise RuntimeError("no battery gauge available")
    if kernel is None:
        return steamvr
    if steamvr is None:
        return kernel
    return steamvr if steamvr[1] < kernel[1] else kernel


def read_gauges():
    """Read both gauges once; either may be None. Returns (kernel, steamvr)."""
    kernel = steamvr = None
    errors = []
    try:
        kernel = read_kernel_battery()
    except (OSError, RuntimeError) as error:
        errors.append(str(error))
    try:
        steamvr = read_steamvr_battery()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        errors.append(str(error))
    if kernel is None and steamvr is None:
        raise RuntimeError("; ".join(errors) or "no battery gauge available")
    return kernel, steamvr


def read_battery(root=None, source=None):
    """Read the chosen battery gauge; an explicit root reads sysfs only.

    ``source`` (or FRAME_HEV_BATTERY_SOURCE) is ``kernel`` to follow the OS
    gauge that governs shutdown, ``steamvr`` to require SteamVR's displayed
    level, ``auto`` to prefer SteamVR and fall back to the kernel, or
    ``lowest`` to read both and take the lower one so warnings are never late.
    SteamVR reads several points high, so ``kernel`` or ``lowest`` is the
    honest choice for low-battery warnings.
    """
    if root is not None:
        return read_sysfs_battery(root)
    source = battery_source(source)
    if source == "kernel":
        return read_kernel_battery()
    if source == "steamvr":
        return read_steamvr_battery()
    if source == "auto":
        try:
            return read_steamvr_battery()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            LOG.warning("SteamVR battery unavailable (%s); using raw kernel level", error)
            return read_kernel_battery()
    kernel = None
    try:
        kernel = read_kernel_battery()
    except (OSError, RuntimeError) as error:
        LOG.warning("kernel battery unavailable (%s); using SteamVR alone", error)
    try:
        steamvr = read_steamvr_battery()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        LOG.warning("SteamVR battery unavailable (%s); using raw kernel level", error)
        if kernel is None:
            raise
        return kernel
    return choose_battery(kernel, steamvr, "lowest")


def read_sysfs_battery(root):
    candidates = []
    for path in sorted(Path(root).iterdir()):
        try:
            if (path / "type").read_text().strip() != "Battery":
                continue
            if (path / "scope").exists() and (path / "scope").read_text().strip() == "Device":
                continue
            percent = int((path / "capacity").read_text().strip())
            if not 0 <= percent <= 100:
                continue
            candidates.append((path, percent))
        except (OSError, ValueError):
            continue
    if not candidates:
        raise RuntimeError("no system battery with a valid capacity found")
    preferred = [item for item in candidates if item[0].name.startswith("max1720x_bat")]
    if len(preferred or candidates) != 1:
        raise RuntimeError("multiple system batteries found; cannot choose safely")
    return (preferred or candidates)[0]


def read_charging(root=None):
    """True while the battery reports Charging; None when sysfs is unreadable.

    Threshold announcements only make sense on discharge, where the level falls
    on its own; while plugged in the same number would move both ways.
    """
    root = Path("/sys/class/power_supply") if root is None else Path(root)
    try:
        path, _ = read_sysfs_battery(root)
        status = (path / "status").read_text().strip()
    except (OSError, RuntimeError):
        return None
    if status == "Charging":
        return True
    if status in ("Discharging", "Not charging", "Full"):
        return False
    return None


def read_external_power(root=None):
    """Return whether a line/USB supply is online, or None when unreadable.

    Battery ``status=Charging`` becomes false at 100% and when a charge limit
    pauses charging. The ``online`` flag describes the connection itself, so it
    also catches a charger plugged into a full headset.
    """
    root = Path("/sys/class/power_supply") if root is None else Path(root)
    try:
        paths = sorted(root.iterdir())
    except OSError:
        return None
    saw_online = readable = False
    for path in paths:
        try:
            if (path / "type").read_text().strip() == "Battery":
                continue
            online = path / "online"
            if not online.is_file():
                continue
            saw_online = True
            value = int(online.read_text().strip())
            readable = True
            if value == 1:
                return True
        except (OSError, ValueError):
            continue
    # Some kernels omit ``online`` on the charger; battery status is a weaker
    # fallback, but it keeps the feature useful on those devices. A positive
    # Charging status wins over an unrelated offline supply in a multi-supply
    # system.
    charging = read_charging(root)
    if charging is True:
        return True
    if saw_online and readable:
        return False
    return charging


def apply_external_power(previous, current, submit, unplug=None):
    """Update plug state and submit only on real transitions.

    A missing reading leaves the previous state alone. Starting while already
    plugged in is silent because ``previous`` is initialized from sysfs.
    """
    if current is None:
        return previous
    if current is True and previous is False:
        submit()
    elif current is False and previous is True and unplug is not None:
        unplug()
    return current


def battery_full(root=None):
    """Return whether the kernel gauge reports 100%, or None when unreadable."""
    try:
        _, percent = read_sysfs_battery(Path("/sys/class/power_supply") if root is None else root)
    except (OSError, RuntimeError, ValueError):
        return None
    return percent >= 100


def full_charge_transition(plugged, full, state):
    """Track one full-charge confirmation per connected charging session.

    ``state`` is ``"idle"``, ``"armed"``, or ``"notified"``. A connected
    session arms only if it is first seen below full (or at service startup
    while already charging below full). Reaching 100% while armed notifies once
    and latches in ``"notified"``; brief 99/100 gauge fluctuations cannot
    re-arm it. Disconnecting resets to ``"idle"``. A session first seen at 100%
    is latched silently as already complete, so starting the service or
    plugging in an already-full headset stays quiet. Returns ``(state, notify)``.
    """
    if plugged is False:
        return "idle", False
    if plugged is not True or full is None:
        return state, False
    if state == "notified":
        return state, False
    if state == "idle":
        return ("armed", False) if full is False else ("notified", False)
    if state != "armed":
        raise ValueError(f"unknown full-charge state: {state!r}")
    if full:
        return "notified", True
    return state, False


class ThresholdWatcher:
    """Decide when a battery level deserves an announcement, without repeats.

    The first reading only arms the levels, so restarting the service on a low
    battery stays quiet; after that a level fires at most once per discharge and
    re-arms once the battery climbs :data:`THRESHOLD_HYSTERESIS` points above it.
    Readings taken while charging never announce.
    """

    def __init__(self, thresholds, hysteresis=THRESHOLD_HYSTERESIS):
        if hysteresis < 1:
            raise ValueError("hysteresis must be at least one point")
        self.thresholds = tuple(thresholds)
        self.hysteresis = hysteresis
        self.primed = False
        self.armed = set()

    def update(self, percent, charging=False):
        """Return the lowest level just crossed, or None; mutate arming state."""
        if not 0 <= percent <= 100:
            raise ValueError("battery percentage must be between 0 and 100")
        if not self.primed:
            self.primed = True
            # Arm levels at or below this reading: a level the battery is
            # exactly on has not been crossed yet, so a further drop should
            # announce it. Levels already below the reading stay quiet.
            self.armed = {level for level in self.thresholds if percent >= level}
            return None
        crossed = [level for level in self.thresholds if level in self.armed and percent <= level]
        if charging:
            # A level crossed while plugged in is not news, but it must stay
            # armed so the first reading after unplugging still announces it.
            crossed = []
        self.armed.difference_update(crossed)
        for level in self.thresholds:
            if percent >= min(100, level + self.hysteresis):
                self.armed.add(level)
        if not crossed:
            return None
        # A poll can miss several levels at once; the deepest one is the truth.
        return min(crossed)


def read_pcm(path):
    with wave.open(str(path), "rb") as source:
        if source.getcomptype() != "NONE":
            raise ValueError(f"{path}: only uncompressed PCM WAV is supported")
        fmt = source.getnchannels(), source.getsampwidth(), source.getframerate()
        frames = source.readframes(source.getnframes())
        if not frames or len(frames) != source.getnframes() * fmt[0] * fmt[1]:
            raise ValueError(f"{path}: empty or truncated WAV")
        return fmt, frames


def s16_pcm(fmt, frames):
    """Return signed 16-bit PCM for playback while leaving 16-bit input alone.

    PipeWire 1.6.8's pw-play u8 decoder treats its zero-filled EOF padding as
    full-scale negative DC, which makes a loud pop at the end of every 8-bit
    stream.  Signed 16-bit padding is silence, so HEV playback normalizes 8-bit
    FVox assets at runtime while their original files stay untouched.
    """
    channels, width, rate = fmt
    if width == 2:
        return fmt, frames
    if width != 1:
        raise ValueError(f"unsupported PCM sample width: {width}")
    samples = array.array("h", ((sample - 128) << 8 for sample in frames))
    if sys.byteorder != "little":
        samples.byteswap()
    return (channels, 2, rate), samples.tobytes()


def scale_pcm(frames, width, gain):
    """Apply a gain to raw PCM while clamping instead of wrapping."""
    if gain == 1.0:
        return frames
    if width == 1:
        return bytes(max(0, min(255, 128 + int(round((sample - 128) * gain))))
                     for sample in frames)
    if width == 2:
        samples = array.array("h")
        samples.frombytes(frames)
        if sys.byteorder != "little":
            samples.byteswap()
        for index, sample in enumerate(samples):
            samples[index] = max(-32768, min(32767, int(round(sample * gain))))
        if sys.byteorder != "little":
            samples.byteswap()
        return samples.tobytes()
    raise ValueError(f"unsupported PCM sample width: {width}")


def resample_pcm(fmt, frames, step):
    """Resample signed 16-bit PCM at ``step`` input frames per output frame."""
    channels, width, rate = fmt
    if step == 1.0:
        return fmt, frames
    if width != 2:
        raise ValueError(f"unsupported PCM sample width for resampling: {width}")
    if step <= 0:
        raise ValueError("resampling step must be positive")
    samples = array.array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    input_frames = len(samples) // channels
    if input_frames == 0:
        return fmt, b""
    count = max(1, int(round(input_frames / step)))
    output = array.array("h")
    for index in range(count):
        position = index * step
        base = min(int(position), input_frames - 1)
        following = min(base + 1, input_frames - 1)
        fraction = position - int(position)
        for channel in range(channels):
            start = samples[base * channels + channel]
            end = samples[following * channels + channel]
            value = start + (end - start) * fraction
            output.append(max(-32768, min(32767, int(round(value)))))
    if sys.byteorder != "little":
        output.byteswap()
    return fmt, output.tobytes()


def validate_assets(assets):
    names = sorted({name for n in range(101) for name in phrase(n)} | set(BEEP_ASSETS))
    common = None
    for name in names:
        fmt, _ = read_pcm(Path(assets) / (name + ".wav"))
        if common is not None and fmt != common:
            raise ValueError(f"{name}.wav: PCM format {fmt} differs from {common}")
        common = fmt
    return {"count": len(names), "channels": common[0], "sample_width": common[1], "sample_rate": common[2]}


def compose_wave(assets, percent, cache=None, *, beeps=0):
    if beeps not in (0, 1, 2, 3):
        raise ValueError("beep count must be between 0 and 3")
    assets = Path(assets)
    parts, source_common, output_fmt, digest = [], None, None, hashlib.sha256()
    words = phrase(percent)
    names = list(BEEP_ASSETS * beeps) + words
    prefix_count = len(names) - len(words)
    chunks = []
    for name in names:
        path = assets / (name + ".wav")
        fmt, frames = read_pcm(path)
        if source_common is not None and fmt != source_common:
            raise ValueError(f"{path}: incompatible PCM format")
        source_common = fmt
        fmt, frames = s16_pcm(fmt, frames)
        output_fmt = fmt
        chunks.append(frames)
    if beeps:
        fmt, frames = resample_pcm(output_fmt, b"".join(chunks[:prefix_count]),
                                   BEEP_PITCH)
        output_fmt = fmt
        parts.append(frames)
        digest.update(b"hev-hlth5-beeps" + str(beeps).encode()
                      + repr(BEEP_PITCH).encode() + repr(fmt).encode() + frames)
    for name, frames in zip(words, chunks[prefix_count:]):
        parts.append(frames)
        digest.update(name.encode() + repr(output_fmt).encode() + frames)
    cache = Path(cache) if cache else Path.home() / ".cache/frame-hev"
    cache.mkdir(parents=True, exist_ok=True)
    output = cache / f"{percent}-{digest.hexdigest()[:24]}.wav"
    if output.exists():
        return output
    fd, temporary = tempfile.mkstemp(prefix=".phrase-", suffix=".wav", dir=cache)
    os.close(fd)
    try:
        with wave.open(temporary, "wb") as target:
            target.setnchannels(output_fmt[0])
            target.setsampwidth(output_fmt[1])
            target.setframerate(output_fmt[2])
            target.writeframes(b"".join(parts))
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return output


def s16_wave(source, cache=None):
    """Return a cached signed 16-bit WAV copy of a standalone clip for pw-play."""
    source = Path(source)
    fmt, frames = read_pcm(source)
    fmt, frames = s16_pcm(fmt, frames)
    cache = Path(cache) if cache else Path.home() / ".cache/frame-hev"
    cache.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(repr(fmt).encode() + frames).hexdigest()[:24]
    output = cache / f"clip-{source.stem}-{digest}.wav"
    if output.exists():
        return output
    fd, temporary = tempfile.mkstemp(prefix=".clip-", suffix=".wav", dir=cache)
    os.close(fd)
    try:
        with wave.open(temporary, "wb") as target:
            target.setnchannels(fmt[0])
            target.setsampwidth(fmt[1])
            target.setframerate(fmt[2])
            target.writeframes(frames)
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return output


def charge_audio(source, loop_ms=DEFAULT_CHARGE_LOOP_MS,
                 fade_ms=DEFAULT_CHARGE_FADE_MS, start_source=None,
                 chunk_frames=CHARGE_CHUNK_FRAMES):
    """Return the PCM format and a generator for the charger sequence.

    The start cue plays at full volume while the hum begins underneath its tail
    and fades in. ``loop_ms`` is the total hum duration. If the configured fade
    covers the remaining loop, it begins as soon as the fade-in finishes;
    otherwise it begins in time to finish at the end of the loop. No audio is
    written to disk.
    """
    source = Path(source)
    fmt, hum = read_pcm(source)
    channels, width, rate = fmt
    frame_bytes = channels * width
    if width not in CHARGE_FORMATS:
        raise ValueError(f"{source}: charger sound must use 8-bit or 16-bit PCM")
    if not hum:
        raise ValueError(f"{source}: charger sound is empty")
    if chunk_frames < 1:
        raise ValueError("charger chunk size must be positive")
    if start_source is not None:
        start_source = Path(start_source)
        start_fmt, start_frames = read_pcm(start_source)
        if start_fmt != fmt:
            raise ValueError(f"{start_source}: charger start cue must match the loop PCM format")
        start_frame_count = len(start_frames) // frame_bytes
    else:
        start_frame_count = 0
        start_frames = b""
    source_fmt = fmt
    fmt, hum = s16_pcm(source_fmt, hum)
    if start_source is not None:
        _, start_frames = s16_pcm(source_fmt, start_frames)
    channels, width, rate = fmt
    frame_bytes = channels * width
    loop_frames = max(1, int(round(rate * loop_ms / 1000)))
    fade_frames = max(0, int(round(rate * fade_ms / 1000)))
    fade_in_frames = (min(int(round(rate * CHARGE_FADE_IN_MS / 1000)),
                          loop_frames, start_frame_count)
                      if start_source is not None else 0)
    hum_start = start_frame_count - fade_in_frames
    total_frames = hum_start + loop_frames
    hum_frame_count = len(hum) // frame_bytes
    fade_start = (min(loop_frames, max(fade_in_frames, loop_frames - fade_frames))
                  if fade_frames else loop_frames)
    fade_out_frames = loop_frames - fade_start if fade_frames else 0

    def gain_at(frame):
        if fade_in_frames and frame < fade_in_frames:
            if fade_in_frames == 1:
                return 0.0
            return 0.5 * (1 - math.cos(math.pi * frame / (fade_in_frames - 1)))
        if fade_out_frames and frame >= fade_start:
            if fade_out_frames == 1:
                return 0.0
            return 0.5 * (1 + math.cos(math.pi * (frame - fade_start) /
                                       (fade_out_frames - 1)))
        return 1.0

    def chunks():
        hum_samples = array.array("h")
        hum_samples.frombytes(hum)
        if sys.byteorder != "little":
            hum_samples.byteswap()
        start_samples = array.array("h")
        if start_frames:
            start_samples.frombytes(start_frames)
            if sys.byteorder != "little":
                start_samples.byteswap()
        output = array.array("h")
        for frame in range(total_frames):
            hum_frame = frame - hum_start
            gain = gain_at(hum_frame) if 0 <= hum_frame < loop_frames else 0.0
            hum_base = (hum_frame % hum_frame_count) * channels
            start_base = frame * channels
            for channel in range(channels):
                sample = start_samples[start_base + channel] if start_base < len(start_samples) else 0
                if 0 <= hum_frame < loop_frames:
                    sample += int(round(hum_samples[hum_base + channel] * gain))
                output.append(max(-32768, min(32767, sample)))
            if len(output) >= chunk_frames * channels:
                data = output.tobytes()
                if sys.byteorder != "little":
                    swapped = array.array("h")
                    swapped.frombytes(data)
                    swapped.byteswap()
                    data = swapped.tobytes()
                yield data
                output = array.array("h")
        if output:
            data = output.tobytes()
            if sys.byteorder != "little":
                swapped = array.array("h")
                swapped.frombytes(data)
                swapped.byteswap()
                data = swapped.tobytes()
            yield data

    return fmt, chunks()


def ioctl_code(direction, number, size):
    return (direction << 30) | (size << 16) | (ord("E") << 8) | number


def get_bits(fd, number, length=96):
    data = bytearray(length)
    fcntl.ioctl(fd, ioctl_code(2, number, length), data, True)
    return {n for n in range(length * 8) if data[n // 8] & (1 << (n % 8))}


def device_info(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        name = bytearray(256)
        fcntl.ioctl(fd, ioctl_code(2, 0x06, len(name)), name, True)
        return {"path": str(path), "name": name.split(b"\0")[0].decode(errors="replace"),
                "keys": sorted(get_bits(fd, 0x20 + EV_KEY))}
    finally:
        os.close(fd)


def input_inventory():
    result = []
    for path in sorted(Path("/dev/input").glob("event*")):
        try:
            result.append(device_info(path))
        except OSError as error:
            result.append({"path": str(path), "error": str(error)})
    return result


def resolve_device(button, override=None, name=None):
    name = name or ("pmic_pwrkey" if button == "power" else "gpio-keys")
    devices = [device_info(override)] if override else input_inventory()
    matches = [d for d in devices if d.get("name") == name]
    if len(matches) != 1:
        raise RuntimeError(f"expected exactly one readable input device named {name!r}; found {len(matches)}")
    device = matches[0]
    key = KEY_POWER if button == "power" else KEY_AUX
    if key not in device["keys"]:
        raise RuntimeError(f"{name}: required key {key} missing")
    if button == "power" and device["keys"] != [KEY_POWER]:
        raise RuntimeError(f"{name}: refusing to grab a device with other keys: {device['keys']}")
    return device


def session_environment(fallback=None):
    """Point this process at the signed-in user's session bus when it is missing.

    A menu entry, an SSH login, or a child of a desktop shell can inherit an
    ``XDG_RUNTIME_DIR`` that has no ``bus`` socket; every ``systemctl --user``
    call then fails with "failed to connect to user scope". Returns True when a
    usable bus was found.
    """
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not os.environ.get("XDG_RUNTIME_DIR") or not (runtime / "bus").is_socket():
        runtime = Path(fallback) if fallback else Path(f"/run/user/{os.getuid()}")
    if not (runtime / "bus").is_socket():
        return False
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    socket_path = address[len("unix:path="):] if address.startswith("unix:path=") else ""
    if not socket_path or not Path(socket_path).is_socket():
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime / 'bus'}"
    return True


def preparing_for_sleep():
    result = subprocess.run(["busctl", "--system", "get-property", "org.freedesktop.login1",
                             "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                             "PreparingForSleep"], capture_output=True, text=True, timeout=2, check=True)
    value = result.stdout.strip()
    if value not in ("b true", "b false"):
        raise RuntimeError("could not read logind PreparingForSleep")
    return value == "b true"


def suspend_offset():
    """CLOCK_BOOTTIME advances during suspend; CLOCK_MONOTONIC does not."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


def stale_action(marker):
    return suspend_offset() - marker > 0.2


class SleepMonitor:
    """Subscribe to logind without another process, polling, or Python packages.

    The stable libsystemd sd-bus API supplies an fd and its own event deadline.
    All bus access and callbacks stay on the input thread. When charger audio is
    enabled, the same bus also watches UPower properties so a plug event wakes
    the loop immediately; a slow sysfs fallback still covers missing signals.
    """
    MATCH = (b"type='signal',sender='org.freedesktop.login1',"
             b"path='/org/freedesktop/login1',interface='org.freedesktop.login1.Manager',"
             b"member='PrepareForSleep'")
    POWER_MATCH = (b"type='signal',sender='org.freedesktop.UPower',"
                   b"interface='org.freedesktop.DBus.Properties',"
                   b"member='PropertiesChanged'")
    CALLBACK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    def __init__(self, watch_power=False):
        self.bus = ctypes.c_void_p()
        self.slot = ctypes.c_void_p()
        self.power_slot = ctypes.c_void_p()
        self.transitions = []
        self.power_changed = False
        self.power_watching = False
        self.error = None
        self.library = ctypes.CDLL("libsystemd.so.0")
        signatures = {
            "sd_bus_open_system": ([ctypes.POINTER(ctypes.c_void_p)], ctypes.c_int),
            "sd_bus_set_method_call_timeout": ([ctypes.c_void_p, ctypes.c_uint64], ctypes.c_int),
            "sd_bus_add_match": ([ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                  ctypes.c_char_p, self.CALLBACK, ctypes.c_void_p], ctypes.c_int),
            "sd_bus_message_read_basic": ([ctypes.c_void_p, ctypes.c_char, ctypes.c_void_p], ctypes.c_int),
            "sd_bus_process": ([ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int),
            "sd_bus_get_fd": ([ctypes.c_void_p], ctypes.c_int),
            "sd_bus_get_events": ([ctypes.c_void_p], ctypes.c_int),
            "sd_bus_get_timeout": ([ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64)], ctypes.c_int),
            "sd_bus_slot_unref": ([ctypes.c_void_p], ctypes.c_void_p),
            "sd_bus_close_unref": ([ctypes.c_void_p], ctypes.c_void_p),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.library, name)
            function.argtypes, function.restype = arguments, result
        # Keep the ctypes callbacks alive for as long as the registered slots.
        self.callback = self.CALLBACK(self.signal)
        self.power_callback = self.CALLBACK(self.power_signal)
        try:
            self.check(self.library.sd_bus_open_system(ctypes.byref(self.bus)))
            self.check(self.library.sd_bus_set_method_call_timeout(self.bus, 2_000_000))
            self.check(self.library.sd_bus_add_match(self.bus, ctypes.byref(self.slot),
                                                     self.MATCH, self.callback, None))
            if watch_power:
                result = self.library.sd_bus_add_match(self.bus, ctypes.byref(self.power_slot),
                                                       self.POWER_MATCH, self.power_callback, None)
                if result < 0:
                    # The five-second sysfs fallback still makes charger audio
                    # work; do not take the power button down for an optional
                    # UPower subscription.
                    LOG.warning("UPower plug watch unavailable: %s; using sysfs polling",
                                os.strerror(-result))
                    if self.power_slot.value:
                        self.library.sd_bus_slot_unref(self.power_slot)
                        self.power_slot = ctypes.c_void_p()
                else:
                    self.power_watching = True
        except BaseException:
            self.close()
            raise

    @staticmethod
    def check(result):
        if result < 0:
            raise RuntimeError(f"logind sleep subscription failed: {os.strerror(-result)}")
        return result

    def signal(self, message, _userdata, _error):
        # Exceptions cannot cross a ctypes callback; surface them in process().
        try:
            start = ctypes.c_int()
            result = self.check(self.library.sd_bus_message_read_basic(message, b"b", ctypes.byref(start)))
            if result != 1:
                raise RuntimeError("logind sleep signal has no boolean")
            self.transitions.append((bool(start.value), time.monotonic()))
        except Exception as error:
            self.error = error
        return 0

    def power_signal(self, _message, _userdata, _error):
        # Any UPower property change may mean line power appeared/disappeared.
        # The input loop re-reads sysfs rather than parsing the signal payload.
        self.power_changed = True
        return 0

    def take_power_changed(self):
        changed, self.power_changed = self.power_changed, False
        return changed

    def process(self):
        while self.check(self.library.sd_bus_process(self.bus, None)):
            pass
        if self.error:
            raise self.error
        transitions, self.transitions = self.transitions, []
        return transitions

    def wait_state(self):
        fd = self.check(self.library.sd_bus_get_fd(self.bus))
        events = self.check(self.library.sd_bus_get_events(self.bus))
        deadline = ctypes.c_uint64()
        self.check(self.library.sd_bus_get_timeout(self.bus, ctypes.byref(deadline)))
        return fd, events, None if deadline.value == 2**64 - 1 else deadline.value / 1_000_000

    def close(self):
        if self.slot.value:
            self.library.sd_bus_slot_unref(self.slot)
            self.slot = ctypes.c_void_p()
        if self.power_slot.value:
            self.library.sd_bus_slot_unref(self.power_slot)
            self.power_slot = ctypes.c_void_p()
        if self.bus.value:
            self.library.sd_bus_close_unref(self.bus)
            self.bus = ctypes.c_void_p()


class ActionRunner:
    """Bounded queues keep input processing independent of subprocesses."""
    def __init__(self, args, wake=None, bindings=None):
        self.args = args
        self.wake = wake
        self.beeps_enabled = parse_beeps(getattr(args, "beeps", DEFAULT_BEEPS))
        self.beep_threshold = parse_beep_threshold(
            getattr(args, "beep_threshold", DEFAULT_BEEP_THRESHOLD))
        self.bindings = dict(DEFAULT_BINDINGS)
        if bindings is not None:
            unknown = set(bindings.values()) - set(ACTIONS)
            if unknown:
                raise ValueError(f"unknown gesture action: {', '.join(sorted(unknown))}")
            self.bindings.update(bindings)
        self.audio = queue.Queue(maxsize=1)
        self.steam = queue.Queue(maxsize=8)
        self.charge = queue.Queue(maxsize=1)
        self.effects = queue.Queue(maxsize=4)
        self.errors = queue.Queue()
        self.stop = threading.Event()
        self.charge_cancel = threading.Event()
        self.charge_unplug = threading.Event()
        self.charge_connected = False
        self.charge_process = None
        self.charge_active = False
        self.processes = set()
        self.lock = threading.Lock()
        self.threads = [threading.Thread(target=self.work, args=(q,), daemon=True)
                        for q in (self.audio, self.steam)]
        dry_run = getattr(args, "dry_run", False)
        if getattr(args, "charge_sound", False) and not dry_run:
            self.threads.append(threading.Thread(target=self.charge_work, daemon=True))
        if (getattr(args, "charge_unplug_sound", False)
                or getattr(args, "charge_full_sound", False)) and not dry_run:
            self.threads.append(threading.Thread(target=self.effect_work, daemon=True))
        for thread in self.threads:
            thread.start()

    def submit(self, gesture):
        self.submit_action(self.bindings.get(gesture, "none"), gesture)

    def submit_action(self, action, gesture="threshold"):
        """Dispatch an action directly, bypassing gesture bindings.

        Automatic threshold announcements are not power gestures, so they use
        this entry point instead of pretending to be a button press.
        """
        if action not in ACTIONS:
            raise ValueError(f"unknown gesture action: {action}")
        if self.args.button == "aux" and action not in ("announce", "none"):
            LOG.info("gesture=%s action=%s skipped: aux is observe-only", gesture, action)
            return
        LOG.info("gesture=%s action=%s", gesture, action)
        if action == "none" or self.args.dry_run:
            return
        target = self.audio if action == "announce" else self.steam
        try:
            target.put_nowait((gesture, action, suspend_offset()))
        except queue.Full:
            if action == "announce":
                LOG.warning("audio queue full; announcement skipped")
            else:
                raise RuntimeError("Steam action queue full; releasing power device")

    def submit_charge(self):
        """Queue the plug-in charger effect without blocking input handling."""
        if not getattr(self.args, "charge_sound", False):
            return
        if getattr(self.args, "dry_run", False):
            LOG.info("charger: external power connected; sound skipped (dry run)")
            return
        self.charge_cancel.clear()
        with self.lock:
            self.charge_connected = True
            if not self.charge_active:
                # A fresh plug starts clean. While a session is active, a
                # previous unplug event must survive so its off cue still plays
                # before this queued plug starts its own session.
                self.charge_unplug.clear()
        try:
            self.charge.put_nowait(("plug", suspend_offset()))
        except queue.Full:
            LOG.info("charger: sound already queued or playing")

    def submit_prime(self):
        """Open the charger stream while plugged so the off cue is immediate."""
        if not getattr(self.args, "charge_sound", False):
            return
        if not getattr(self.args, "charge_unplug_sound", False):
            return
        if getattr(self.args, "dry_run", False):
            return
        self.charge_cancel.clear()
        with self.lock:
            self.charge_connected = True
            self.charge_unplug.clear()
        try:
            self.charge.put_nowait(("prime", suspend_offset()))
        except queue.Full:
            LOG.info("charger: stream already queued or playing")

    def discard_charge(self):
        """Drop plug events that have not started yet."""
        while True:
            try:
                self.charge.get_nowait()
            except queue.Empty:
                break
            else:
                self.charge.task_done()

    def stop_charge(self):
        """Cancel a running hum and discard any plug event waiting behind it."""
        self.charge_cancel.set()
        with self.lock:
            process = self.charge_process
            if process is not None and process.poll() is None:
                process.terminate()
        self.discard_charge()

    def submit_unplug(self):
        """Send the charger-off cue through the already-open charger stream."""
        with self.lock:
            self.charge_connected = False
            self.charge_unplug.set()
            active = self.charge_active
        self.discard_charge()
        if active:
            # The stream switches to the off cue at the next chunk boundary.
            return
        if not getattr(self.args, "charge_unplug_sound", False):
            return
        if getattr(self.args, "dry_run", False):
            LOG.info("charger: external power disconnected; unplug sound skipped (dry run)")
            return
        try:
            self.effects.put_nowait(("unplug", suspend_offset()))
        except queue.Full:
            LOG.info("charger: unplug sound already queued")

    def submit_full(self):
        """Queue the HEV 100% confirmation once after a charge completes."""
        if not getattr(self.args, "charge_full_sound", False):
            return
        if getattr(self.args, "dry_run", False):
            LOG.info("charger: full charge reached; sound skipped (dry run)")
            return
        # Keep the charger stream open while plugged so a later unplug cue
        # still starts without a new player's connection latency.
        try:
            self.effects.put_nowait(("full", suspend_offset()))
        except queue.Full:
            LOG.info("charger: full-charge sound already queued")

    def execute(self, command, timeout, marker):
        with self.lock:
            if self.stop.is_set():
                return
            if stale_action(marker):
                LOG.info("queued action skipped: system resumed before execution")
                return
            process = subprocess.Popen(command)
            self.processes.add(process)
        try:
            process.wait(timeout=timeout)
            if process.returncode:
                raise RuntimeError(f"command exited with status {process.returncode}: {command[0]}")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            with self.lock:
                self.processes.discard(process)

    def play_stream(self, command, chunks, timeout, marker, cancel=None, charge=False,
                    bytes_per_second=None, start_delay=0.0):
        """Feed generated PCM chunks to a player without a prebaked WAV."""
        with self.lock:
            if self.stop.is_set():
                return
            if cancel is not None and cancel.is_set():
                LOG.info("streamed audio skipped: cancelled")
                return
            if stale_action(marker):
                LOG.info("queued action skipped: system resumed before execution")
                return
            process = subprocess.Popen(command, stdin=subprocess.PIPE, bufsize=0)
            self.processes.add(process)
            if charge:
                self.charge_process = process
        if charge and bytes_per_second:
            # Keep the player close to real time instead of filling the pipe
            # with the whole effect. A small buffer bounds unplug latency.
            try:
                fcntl.fcntl(process.stdin.fileno(), fcntl.F_SETPIPE_SZ,
                            CHARGE_PIPE_BYTES)
            except (AttributeError, OSError):
                pass
        try:
            if start_delay:
                # Give pw-play time to reach its streaming state. Writing
                # during connection setup just fills the pipe ahead of playback
                # and delays a later unplug cue.
                if charge:
                    self.charge_unplug.wait(start_delay)
                else:
                    time.sleep(start_delay)
            started = time.monotonic()
            written = 0
            try:
                for chunk in chunks:
                    if (self.stop.is_set() or stale_action(marker)
                            or (cancel is not None and cancel.is_set())):
                        LOG.info("streamed audio interrupted")
                        break
                    process.stdin.write(chunk)
                    if bytes_per_second:
                        written += len(chunk)
                        delay = (started + written / bytes_per_second
                                 - CHARGE_WRITE_LEAD - time.monotonic())
                        if delay > 0:
                            time.sleep(delay)
            except BrokenPipeError:
                pass  # The player exited; the wait below reports its status.
            finally:
                try:
                    process.stdin.close()
                except (BrokenPipeError, OSError, ValueError):
                    pass
            process.wait(timeout=timeout)
            if process.returncode and not (self.stop.is_set()
                                           or (cancel is not None and cancel.is_set())):
                raise RuntimeError(f"command exited with status {process.returncode}: {command[0]}")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            with self.lock:
                self.processes.discard(process)
                if charge and self.charge_process is process:
                    self.charge_process = None

    def work(self, tasks):
        while not self.stop.is_set():
            item = tasks.get()
            if item is None:
                tasks.task_done()
                return
            gesture, action, marker = item
            try:
                if stale_action(marker):
                    LOG.info("gesture=%s action=%s skipped: queued before resume", gesture, action)
                    continue
                sleeping = preparing_for_sleep()
                # The bus query can block across a suspend/resume cycle.
                if stale_action(marker):
                    LOG.info("gesture=%s action=%s skipped: resumed during sleep query", gesture, action)
                    continue
                if sleeping:
                    LOG.info("gesture=%s action=%s skipped: preparing for sleep", gesture, action)
                    continue
                if action == "announce":
                    source, percent = read_battery()
                    label = source if isinstance(source, str) else "kernel"
                    charging = read_charging() is True
                    beeps = announcement_beeps(percent, self.beep_threshold, self.beeps_enabled,
                                               charging=charging)
                    LOG.info("gesture=%s action=announce percent=%s source=%s charging=%s phrase=%s beeps=%s",
                             gesture, percent, label, charging, " ".join(phrase(percent)), beeps)
                    path = compose_wave(self.args.assets, percent, beeps=beeps)
                    self.execute(["pw-play", f"--volume={self.args.volume}", str(path)], 30, marker)
                else:
                    steam_action = STEAM_ACTIONS[action]
                    self.execute([str(self.args.steam), "-ifrunning",
                                  f"steam://{steam_action}powerpress"], 5, marker)
            except Exception as error:
                LOG.error("gesture=%s action=%s failed: %s", gesture, action, error)
                if action != "announce":
                    self.errors.put(error)
                    if self.wake:
                        self.wake()
            finally:
                tasks.task_done()

    def play_charge_session(self, kind, marker):
        """Play plug audio, then keep the same stream primed for the off cue."""
        with self.lock:
            if (not self.charge_connected or self.stop.is_set()
                    or self.charge_cancel.is_set() or self.charge_unplug.is_set()):
                return
            self.charge_active = True
        try:
            source = getattr(self.args, "charge_file",
                             charge_asset(getattr(self.args, "assets", DEFAULT_ASSETS)))
            start_source = getattr(self.args, "charge_start_file",
                                   charge_start_asset(getattr(self.args, "assets",
                                                               DEFAULT_ASSETS)))
            loop_ms = getattr(self.args, "charge_loop_ms", DEFAULT_CHARGE_LOOP_MS)
            fade_ms = getattr(self.args, "charge_fade_ms", DEFAULT_CHARGE_FADE_MS)
            fmt, hum_chunks = charge_audio(source, loop_ms, fade_ms,
                                           start_source=start_source)
            channels, width, rate = fmt
            unplug_enabled = bool(getattr(self.args, "charge_unplug_sound", False))
            cue = b""
            if unplug_enabled:
                cue_path = getattr(self.args, "charge_unplug_file",
                                   charge_unplug_asset(getattr(self.args, "assets",
                                                               DEFAULT_ASSETS)))
                cue_fmt, cue_frames = read_pcm(cue_path)
                cue_fmt, cue_frames = s16_pcm(cue_fmt, cue_frames)
                if cue_fmt != fmt:
                    raise ValueError(f"{cue_path}: unplug cue must match the charger PCM format")
                cue = scale_pcm(cue_frames, width, CHARGE_UNPLUG_GAIN)
            command = ["pw-play", "--raw", f"--format={CHARGE_FORMATS[width]}",
                       f"--rate={rate}", f"--channels={channels}",
                       f"--volume={getattr(self.args, 'volume', 0.65)}",
                       "--latency=50ms", "-"]
            timeout = max(30.0, (loop_ms + fade_ms + CHARGE_FADE_IN_MS) / 1000 + 10)
            if kind == "plug":
                LOG.info("charger: playing start cue, then %.1f s hum and %.1f s fade",
                         loop_ms / 1000, fade_ms / 1000)
            else:
                LOG.info("charger: stream primed for unplug cue")

            def session_chunks():
                if kind == "plug":
                    for chunk in hum_chunks:
                        if (self.charge_unplug.is_set() or self.charge_cancel.is_set()
                                or self.stop.is_set()):
                            break
                        yield chunk
                if unplug_enabled:
                    # Keep stdin open but write nothing while idle. The player
                    # stays connected, so the off cue starts without a new
                    # process's latency and without buffering minutes of silence.
                    while not (self.charge_unplug.is_set() or self.charge_cancel.is_set()
                               or self.stop.is_set()):
                        self.charge_unplug.wait(0.1)
                    if (self.charge_unplug.is_set() and not self.charge_cancel.is_set()
                            and not self.stop.is_set()):
                        LOG.info("charger: playing unplug sound")
                        yield cue

            self.play_stream(command, session_chunks(), timeout, marker,
                             cancel=self.charge_cancel, charge=True,
                             bytes_per_second=channels * width * rate,
                             start_delay=CHARGE_START_DELAY if kind == "plug" else 0.0)
        finally:
            with self.lock:
                self.charge_active = False

    def charge_work(self):
        while not self.stop.is_set():
            item = self.charge.get()
            if item is None:
                self.charge.task_done()
                return
            kind, marker = item
            try:
                with self.lock:
                    connected = self.charge_connected
                    if connected:
                        # This item is the latest plug/prime after any unplug
                        # cue has finished, so start its session clean.
                        self.charge_unplug.clear()
                if not connected:
                    LOG.info("charger sound skipped: external power disconnected")
                    continue
                if self.charge_cancel.is_set():
                    LOG.info("charger sound skipped: cancelled")
                    continue
                if stale_action(marker):
                    LOG.info("charger sound skipped: queued before resume")
                    continue
                self.play_charge_session(kind, marker)
            except Exception as error:
                # Charger audio is decorative; never take the power button down
                # just because an asset or playback command is unavailable.
                LOG.warning("charger sound failed: %s", error)
            finally:
                self.charge.task_done()

    def effect_work(self):
        """Play short charger events without blocking the plug/hum worker."""
        while not self.stop.is_set():
            item = self.effects.get()
            if item is None:
                self.effects.task_done()
                return
            kind, marker = item
            try:
                if stale_action(marker):
                    LOG.info("charger: %s sound skipped: queued before resume", kind)
                    continue
                if kind == "unplug":
                    source = getattr(self.args, "charge_unplug_file",
                                     charge_unplug_asset(getattr(self.args, "assets",
                                                                 DEFAULT_ASSETS)))
                    path = s16_wave(source)
                elif kind == "full":
                    beeps = announcement_beeps(100, self.beep_threshold, self.beeps_enabled)
                    path = compose_wave(getattr(self.args, "assets", DEFAULT_ASSETS), 100,
                                        beeps=beeps)
                else:
                    raise ValueError(f"unknown charger event: {kind}")
                LOG.info("charger: playing %s sound", kind)
                self.execute(["pw-play", f"--volume={getattr(self.args, 'volume', 0.65)}",
                              str(path)], 30, marker)
            except Exception as error:
                LOG.warning("charger: %s sound failed: %s", kind, error)
            finally:
                self.effects.task_done()

    def close(self):
        self.stop.set()
        with self.lock:
            for process in self.processes:
                if process.poll() is None:
                    process.terminate()
        for tasks in (self.audio, self.steam, self.charge, self.effects):
            try:
                tasks.put_nowait(None)
            except queue.Full:
                pass  # A busy worker sees stop before waiting again.
        for thread in self.threads:
            thread.join(timeout=2.5)


class ThresholdMonitor(threading.Thread):
    """Poll the battery off the input thread and queue threshold announcements.

    Reading through :func:`read_battery` keeps the spoken level identical to a
    manual double tap. The OpenVR probe runs in a short-lived child process, so a
    slow or hung SteamVR can never stall the thread that owns the power button.
    """

    def __init__(self, watcher, submit, interval, *, reader=read_battery, charging=read_charging):
        super().__init__(name="frame-hev-thresholds", daemon=True)
        self.watcher, self.submit, self.interval = watcher, submit, interval
        self.reader, self.charging = reader, charging
        self.stop_event = threading.Event()

    def run(self):
        while not self.stop_event.is_set():
            try:
                first = not self.watcher.primed
                source, percent = self.reader()
                label = source if isinstance(source, str) else "kernel"
                charging = bool(self.charging())
                level = self.watcher.update(percent, charging)
                if LOG.isEnabledFor(logging.DEBUG):
                    LOG.debug("threshold poll percent=%s source=%s charging=%s armed=%s",
                              percent, label, charging,
                              ",".join(map(str, sorted(self.watcher.armed, reverse=True))) or "none")
                if first:
                    LOG.info("thresholds armed at percent=%s levels=%s source=%s", percent,
                             ",".join(map(str, sorted(self.watcher.armed, reverse=True))) or "none",
                             label)
                if level is not None:
                    LOG.info("threshold=%s percent=%s source=%s action=announce", level, percent, label)
                    self.submit("announce")
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                LOG.warning("threshold poll failed: %s", error)
            if self.stop_event.wait(self.interval):
                return

    def close(self):
        self.stop_event.set()
        if self.is_alive():
            # A poll in flight is a short-lived child process (2 s timeout).
            self.join(timeout=2.5)


def notify_ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.sendall(b"READY=1")


def bindings_from_args(args):
    return {gesture: getattr(args, f"{gesture}_action", DEFAULT_BINDINGS[gesture])
            for gesture in GESTURES}


def run(args):
    # The lock is held until the grab is released, including during cleanup.
    cache = Path.home() / ".cache/frame-hev"
    cache.mkdir(parents=True, exist_ok=True)
    lock_path = args.lock_file or cache / "runtime.lock"
    with Path(lock_path).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("frame-hev is already running") from None
        device = resolve_device(args.button, args.device, args.device_name)
        if not args.dry_run:
            validate_assets(args.assets)
            read_battery()
            if not shutil.which("pw-play") or not Path(args.steam).is_file():
                raise RuntimeError("pw-play and the Steam executable are required")
            preparing_for_sleep()  # Verify logind before taking ownership of power.
        charge_enabled = bool(getattr(args, "charge_sound", False))
        args.charge_unplug_sound = charge_enabled and bool(getattr(args, "charge_unplug_sound", False))
        args.charge_full_sound = charge_enabled and bool(getattr(args, "charge_full_sound", False))
        if charge_enabled:
            args.charge_file = charge_asset(args.assets)
            args.charge_start_file = charge_start_asset(args.assets)
            args.charge_unplug_file = charge_unplug_asset(args.assets)
            if not args.dry_run:
                try:
                    loop_format = read_pcm(args.charge_file)[0]
                    start_format = read_pcm(args.charge_start_file)[0]
                    if loop_format != start_format:
                        raise ValueError("charger loop and start cue PCM formats differ")
                except (OSError, ValueError, wave.Error) as error:
                    LOG.warning("charger sound unavailable (%s); continuing without it", error)
                    charge_enabled = False
                    args.charge_unplug_sound = args.charge_full_sound = False
                if args.charge_unplug_sound:
                    try:
                        unplug_format = read_pcm(args.charge_unplug_file)[0]
                        if unplug_format != loop_format:
                            raise ValueError("charger loop and unplug cue PCM formats differ")
                    except (OSError, ValueError, wave.Error) as error:
                        LOG.warning("charger unplug sound unavailable (%s); continuing without it", error)
                        args.charge_unplug_sound = False
        args.charge_sound = charge_enabled
        key = KEY_POWER if args.button == "power" else KEY_AUX
        fd = wake_r = wake_w = None
        runner = monitor = thresholds = None
        quit_event = threading.Event()
        previous_handlers = {}

        def wake():
            try:
                os.write(wake_w, b"\0")
            except (BlockingIOError, OSError):
                pass  # A notification is pending, or cleanup has closed the pipe.

        def request_quit(*_):
            quit_event.set()
            wake()

        try:
            wake_r, wake_w = os.pipe()  # Python creates non-inheritable descriptors.
            os.set_blocking(wake_r, False)
            os.set_blocking(wake_w, False)
            monitor = SleepMonitor(watch_power=charge_enabled)  # Confirm subscription before grabbing power.
            fd = os.open(device["path"], os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            if key in get_bits(fd, 0x18):
                raise RuntimeError("button is held; release it before starting")
            # Event timestamps must use the same clock as gesture deadlines.
            fcntl.ioctl(fd, ioctl_code(1, 0xA0, 4), struct.pack("i", time.CLOCK_MONOTONIC))
            if args.button == "power":
                fcntl.ioctl(fd, ioctl_code(1, 0x90, 4), 1)
                if key in get_bits(fd, 0x18):
                    raise RuntimeError("button became held during startup; releasing grab")
            else:
                LOG.warning("aux is observe-only; its native action also fires")
            controller = GestureController(args.double_tap_ms / 1000, args.long_hold_ms / 1000,
                                           args.debounce_ms / 1000)
            runner = ActionRunner(args, wake, bindings_from_args(args))
            if args.thresholds:
                thresholds = ThresholdMonitor(ThresholdWatcher(args.thresholds),
                                              runner.submit_action, args.threshold_poll)
                thresholds.start()
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[sig] = signal.signal(sig, request_quit)
            offset = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
            guard_until, dropping, buffer = 0.0, False, b""
            sleeping = False
            plugged = read_external_power() if charge_enabled else None
            if charge_enabled and args.charge_unplug_sound and plugged is True:
                runner.submit_prime()
            full_state = ("armed" if charge_enabled and args.charge_full_sound
                          and plugged is True and battery_full() is False else "idle")
            next_charge_poll = time.monotonic() + CHARGE_POLL_SECONDS if charge_enabled else None

            def check_charge():
                nonlocal plugged, full_state, next_charge_poll
                current = read_external_power()
                previous = plugged
                if LOG.isEnabledFor(logging.DEBUG):
                    LOG.debug("charger poll external_power=%s previous=%s", current, previous)
                plugged = apply_external_power(previous, current, runner.submit_charge,
                                               runner.submit_unplug)
                if plugged is not None and plugged != previous:
                    LOG.info("charger: external power %s", "connected" if plugged else "disconnected")
                if charge_enabled and args.charge_full_sound:
                    full = battery_full() if plugged is True else None
                    full_state, notify = full_charge_transition(plugged, full, full_state)
                    if notify:
                        LOG.info("charger: battery reached full while connected")
                        runner.submit_full()
                next_charge_poll = time.monotonic() + CHARGE_POLL_SECONDS

            def update_resume():
                nonlocal offset, guard_until, buffer, sleeping
                transitions = monitor.process()
                now = time.monotonic()
                new_offset = time.clock_gettime(time.CLOCK_BOOTTIME) - now
                for sleeping, timestamp in transitions:
                    controller.reset()
                    buffer = b""
                    if not sleeping:
                        guard_until = timestamp + args.resume_guard_ms / 1000
                    LOG.info("logind: %s; gesture reset", "preparing for sleep" if sleeping else "resumed")
                # Keep the independent clock check: suspend can race delivery
                # of the bus signal, or occur while select is blocked.
                if new_offset - offset > 0.2:
                    controller.reset()
                    guard_until = max(guard_until, now + args.resume_guard_ms / 1000)
                    buffer = b""
                    LOG.info("resume: gesture reset; discarding wake presses")
                offset = new_offset
                if charge_enabled and monitor.take_power_changed():
                    check_charge()
                return now

            LOG.info("Ready device=%s name=%s button=%s thresholds=%s charge=%s", device["path"],
                     device["name"], args.button, ",".join(map(str, args.thresholds)) or "off",
                     "on" if charge_enabled else "off")
            notify_ready()
            while not quit_event.is_set():
                now = update_resume()
                if charge_enabled and now >= next_charge_poll:
                    check_charge()
                    now = time.monotonic()
                if not runner.errors.empty():
                    raise RuntimeError(f"power dispatch failed: {runner.errors.get()}")
                bus_fd, bus_events, bus_deadline = monitor.wait_state()
                deadlines = [d for d in (controller.deadline(), bus_deadline,
                                         next_charge_poll if charge_enabled else None)
                             if d is not None]
                timeout = max(0.0, min(deadlines) - now) if deadlines else None
                readers = [fd, wake_r] + ([bus_fd] if bus_events & select.POLLIN else [])
                writers = [bus_fd] if bus_events & select.POLLOUT else []
                readable, _, _ = select.select(readers, writers, [], timeout)
                now = update_resume()
                # A failed command or quit request must release the grab before
                # any simultaneously queued button events can dispatch actions.
                if quit_event.is_set():
                    break
                if not runner.errors.empty():
                    raise RuntimeError(f"power dispatch failed: {runner.errors.get()}")
                if wake_r in readable:
                    os.read(wake_r, 4096)
                if fd in readable:
                    chunk = os.read(fd, EVENT.size * 64)
                    if not chunk:
                        raise RuntimeError("input device disconnected")
                    buffer += chunk
                    while len(buffer) >= EVENT.size:
                        seconds, micros, event_type, code, value = EVENT.unpack(buffer[:EVENT.size])
                        buffer = buffer[EVENT.size:]
                        timestamp = seconds + micros / 1_000_000
                        if event_type == EV_SYN and code == SYN_DROPPED:
                            controller.reset()
                            dropping = True
                            continue
                        if dropping:
                            if event_type == EV_SYN and code == SYN_REPORT:
                                dropping = False
                            continue
                        if sleeping or now < guard_until or timestamp < guard_until:
                            continue
                        if event_type == EV_KEY and code == key:
                            for action in controller.event(value, timestamp):
                                runner.submit(action)
                if not sleeping and now >= guard_until and not dropping:
                    for action in controller.tick(time.monotonic()):
                        runner.submit(action)
        finally:
            # Closing the file descriptor always releases EVIOCGRAB, even on error.
            if fd is not None:
                os.close(fd)
            if thresholds:
                thresholds.close()
            if runner:
                runner.close()
            if monitor:
                monitor.close()
            for sig, handler in previous_handlers.items():
                signal.signal(sig, handler)
            for pipe_fd in (wake_r, wake_w):
                if pipe_fd is not None:
                    os.close(pipe_fd)
            LOG.info("Stopped; native power handling restored")


def doctor(args):
    report = {"inputs": input_inventory(), "commands": {
        "pw-play": shutil.which("pw-play"), "busctl": shutil.which("busctl"),
        "steam": str(args.steam), "steam_exists": Path(args.steam).is_file()}}
    try:
        source, percent = read_battery()
        report["battery"] = {"source": str(source), "percent": percent}
        if isinstance(source, Path):
            report["battery"]["path"] = str(source)
        try:
            raw_path, raw_percent = read_sysfs_battery(Path("/sys/class/power_supply"))
            report["battery"]["kernel"] = {"path": str(raw_path), "percent": raw_percent}
        except (OSError, RuntimeError) as error:
            report["battery"]["kernel"] = {"error": str(error)}
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        report["battery"] = {"error": str(error)}
    try:
        report["assets"] = {"path": str(args.assets), **validate_assets(args.assets)}
    except (OSError, ValueError, wave.Error) as error:
        report["assets"] = {"path": str(args.assets), "error": str(error)}
    try:
        report["power_device"] = resolve_device("power")
    except (OSError, RuntimeError) as error:
        report["power_device"] = {"error": str(error)}
    try:
        report["thresholds"] = {
            "levels": list(parse_thresholds(os.environ.get("FRAME_HEV_THRESHOLDS", DEFAULT_THRESHOLDS))),
            "poll_seconds": float(os.environ.get("FRAME_HEV_THRESHOLD_POLL", DEFAULT_THRESHOLD_POLL)),
            "beeps": parse_beeps(os.environ.get("FRAME_HEV_BEEPS", DEFAULT_BEEPS)),
            "beep_at_or_below": parse_beep_threshold(
                os.environ.get("FRAME_HEV_BEEP_THRESHOLD", DEFAULT_BEEP_THRESHOLD)),
        }
    except ValueError as error:
        report["thresholds"] = {"error": str(error)}
    try:
        enabled = parse_charge_sound(os.environ.get("FRAME_HEV_CHARGE_SOUND", DEFAULT_CHARGE_SOUND))
        unplug_enabled = enabled and parse_switch(
            os.environ.get("FRAME_HEV_CHARGE_UNPLUG_SOUND"), "FRAME_HEV_CHARGE_UNPLUG_SOUND",
            DEFAULT_CHARGE_UNPLUG_SOUND)
        full_enabled = enabled and parse_switch(
            os.environ.get("FRAME_HEV_CHARGE_FULL_SOUND"), "FRAME_HEV_CHARGE_FULL_SOUND",
            DEFAULT_CHARGE_FULL_SOUND)
        source = charge_asset(args.assets)
        start_source = charge_start_asset(args.assets)
        unplug_source = charge_unplug_asset(args.assets)
        charge = {
            "enabled": enabled,
            "path": str(source),
            "start_path": str(start_source),
            "unplug_enabled": unplug_enabled,
            "unplug_path": str(unplug_source),
            "full_enabled": full_enabled,
            "full_phrase": " ".join(phrase(100)),
            "loop_ms": parse_duration_ms(os.environ.get("FRAME_HEV_CHARGE_LOOP_MS"),
                                         "FRAME_HEV_CHARGE_LOOP_MS",
                                         DEFAULT_CHARGE_LOOP_MS, 100),
            "fade_ms": parse_duration_ms(os.environ.get("FRAME_HEV_CHARGE_FADE_MS"),
                                         "FRAME_HEV_CHARGE_FADE_MS",
                                         DEFAULT_CHARGE_FADE_MS, 0),
            "fade_in_ms": CHARGE_FADE_IN_MS,
            "streamed": True,
        }
        if enabled:
            fmt, _ = read_pcm(source)
            start_fmt, _ = read_pcm(start_source)
            if start_fmt != fmt:
                raise ValueError("charger loop and start cue PCM formats differ")
            charge["channels"], charge["sample_width"], charge["sample_rate"] = fmt
            if unplug_enabled:
                unplug_fmt, _ = read_pcm(unplug_source)
                if unplug_fmt != fmt:
                    raise ValueError("charger loop and unplug cue PCM formats differ")
        report["charge_sound"] = charge
    except (OSError, ValueError, wave.Error) as error:
        report["charge_sound"] = {"error": str(error)}
    try:
        report["preparing_for_sleep"] = preparing_for_sleep()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        report["logind"] = {"error": str(error)}
    report["ok"] = (not any("error" in report[key] for key in
                             ("battery", "assets", "power_device", "thresholds", "charge_sound"))
                    and "logind" not in report and bool(report["commands"]["pw-play"])
                    and report["commands"]["steam_exists"])
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    for command in ("doctor", "announce", "run"):
        child = commands.add_parser(command)
        child.add_argument("--assets", type=Path, default=Path(os.environ.get("FRAME_HEV_ASSETS", DEFAULT_ASSETS)))
        child.add_argument("--steam", type=Path, default=Path(os.environ.get("FRAME_HEV_STEAM", STEAM)))
        child.add_argument("--volume", type=float, default=float(os.environ.get("FRAME_HEV_VOLUME", "0.65")))
        if command != "doctor":
            child.add_argument("--dry-run", action="store_true")
        if command == "announce":
            child.add_argument("--percent", type=int)
        if command in ("announce", "run"):
            child.add_argument("--beeps", type=beeps_argument,
                               default=os.environ.get("FRAME_HEV_BEEPS", DEFAULT_BEEPS),
                               help="enable or disable HEV warning beeps; on or off")
            child.add_argument("--beep-threshold", type=beep_threshold_argument,
                               default=os.environ.get("FRAME_HEV_BEEP_THRESHOLD",
                                                      DEFAULT_BEEP_THRESHOLD),
                               help="use three warning beeps at or below this percentage; 'off' disables")
        if command == "run":
            child.add_argument("--button", choices=("power", "aux"), default=os.environ.get("FRAME_HEV_BUTTON", "power"))
            child.add_argument("--single-action", choices=ACTIONS,
                               default=os.environ.get("FRAME_HEV_SINGLE_ACTION", DEFAULT_BINDINGS["single"]))
            child.add_argument("--double-action", choices=ACTIONS,
                               default=os.environ.get("FRAME_HEV_DOUBLE_ACTION", DEFAULT_BINDINGS["double"]))
            child.add_argument("--long-action", choices=ACTIONS,
                               default=os.environ.get("FRAME_HEV_LONG_ACTION", DEFAULT_BINDINGS["long"]))
            child.add_argument("--device", type=Path)
            child.add_argument("--device-name")
            child.add_argument("--lock-file", type=Path, help="override singleton lock (for isolated input tests)")
            child.add_argument("--double-tap-ms", type=float, default=float(os.environ.get("FRAME_HEV_DOUBLE_TAP_MS", "350")))
            child.add_argument("--long-hold-ms", type=float, default=float(os.environ.get("FRAME_HEV_LONG_HOLD_MS", "1000")))
            child.add_argument("--debounce-ms", type=float, default=25)
            child.add_argument("--resume-guard-ms", type=float, default=1000)
            child.add_argument("--charge-sound", type=charge_sound_argument,
                               default=os.environ.get("FRAME_HEV_CHARGE_SOUND", DEFAULT_CHARGE_SOUND),
                               help="master switch for charger audio; on or off")
            child.add_argument("--charge-unplug-sound",
                               type=switch_argument("FRAME_HEV_CHARGE_UNPLUG_SOUND",
                                                    DEFAULT_CHARGE_UNPLUG_SOUND),
                               default=os.environ.get("FRAME_HEV_CHARGE_UNPLUG_SOUND",
                                                      DEFAULT_CHARGE_UNPLUG_SOUND),
                               help="play the charger-off cue when external power disconnects")
            child.add_argument("--charge-full-sound",
                               type=switch_argument("FRAME_HEV_CHARGE_FULL_SOUND",
                                                    DEFAULT_CHARGE_FULL_SOUND),
                               default=os.environ.get("FRAME_HEV_CHARGE_FULL_SOUND",
                                                      DEFAULT_CHARGE_FULL_SOUND),
                               help="announce HEV power level 100 when a charge completes")
            child.add_argument("--charge-loop-ms", type=float,
                               default=os.environ.get("FRAME_HEV_CHARGE_LOOP_MS", DEFAULT_CHARGE_LOOP_MS),
                               help="total charger hum length in milliseconds")
            child.add_argument("--charge-fade-ms", type=float,
                               default=os.environ.get("FRAME_HEV_CHARGE_FADE_MS", DEFAULT_CHARGE_FADE_MS),
                               help="charger sound fade-out length in milliseconds; 0 disables the fade")
            child.add_argument("--thresholds", default=os.environ.get("FRAME_HEV_THRESHOLDS", DEFAULT_THRESHOLDS),
                               help="comma-separated percentages to announce automatically; 'off' disables")
            child.add_argument("--threshold-poll", type=float,
                               default=float(os.environ.get("FRAME_HEV_THRESHOLD_POLL", DEFAULT_THRESHOLD_POLL)),
                               help="seconds between battery polls for thresholds")
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["_openvr-battery"]:
        try:
            print(json.dumps({"percent": openvr_battery_percent()}))
            return 0
        except (OSError, RuntimeError, AttributeError) as error:
            print(str(error), file=sys.stderr)
            return 1
    arg_parser = parser()
    args = arg_parser.parse_args(argv)
    if not 0 <= args.volume <= 1:
        arg_parser.error("--volume must be between 0 and 1")
    if args.command == "run":
        if args.button not in ("power", "aux"):
            arg_parser.error("FRAME_HEV_BUTTON must be power or aux")
        unknown = set(bindings_from_args(args).values()) - set(ACTIONS)
        if unknown:
            arg_parser.error(f"gesture actions must be one of: {', '.join(ACTIONS)}")
        if not 0 < args.debounce_ms < args.double_tap_ms < args.long_hold_ms or args.resume_guard_ms < 0:
            arg_parser.error("timings require 0 < debounce < double-tap < long-hold and nonnegative resume guard")
        try:
            args.charge_sound = parse_charge_sound(args.charge_sound)
            args.charge_unplug_sound = parse_switch(args.charge_unplug_sound,
                                                    "FRAME_HEV_CHARGE_UNPLUG_SOUND",
                                                    DEFAULT_CHARGE_UNPLUG_SOUND)
            args.charge_full_sound = parse_switch(args.charge_full_sound,
                                                  "FRAME_HEV_CHARGE_FULL_SOUND",
                                                  DEFAULT_CHARGE_FULL_SOUND)
            args.charge_loop_ms = parse_duration_ms(args.charge_loop_ms, "FRAME_HEV_CHARGE_LOOP_MS",
                                                    DEFAULT_CHARGE_LOOP_MS, 100)
            args.charge_fade_ms = parse_duration_ms(args.charge_fade_ms, "FRAME_HEV_CHARGE_FADE_MS",
                                                    DEFAULT_CHARGE_FADE_MS, 0)
            args.thresholds = parse_thresholds(args.thresholds)
        except ValueError as error:
            arg_parser.error(str(error))
        if args.threshold_poll < 5:
            arg_parser.error("--threshold-poll must be at least 5 seconds")
    logging.basicConfig(level=(logging.DEBUG if os.environ.get("FRAME_HEV_DEBUG", "").lower()
                               in ("1", "true", "yes") else logging.INFO),
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.command == "doctor":
            return doctor(args)
        elif args.command == "run":
            run(args)
        else:
            percent = args.percent if args.percent is not None else read_battery()[1]
            words = phrase(percent)
            charging = read_charging() is True
            beeps = announcement_beeps(percent, args.beep_threshold, args.beeps,
                                       charging=charging)
            LOG.info("action=announce percent=%s charging=%s phrase=%s beeps=%s",
                     percent, charging, " ".join(words), beeps)
            if args.dry_run:
                print(json.dumps({"percent": percent, "phrase": words, "beeps": beeps}))
            else:
                path = compose_wave(args.assets, percent, beeps=beeps)
                subprocess.run(["pw-play", f"--volume={args.volume}", str(path)], check=True, timeout=30)
        return 0
    except (OSError, ValueError, RuntimeError, wave.Error, subprocess.SubprocessError) as error:
        LOG.error("%s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
