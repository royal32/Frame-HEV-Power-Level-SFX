import importlib.util
import ctypes
import io
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import subprocess
from types import SimpleNamespace
import time
import unittest
from unittest import mock
import wave

SPEC = importlib.util.spec_from_file_location("frame_hev", Path(__file__).resolve().parents[1] / "frame_hev.py")
hev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hev)


class GestureTests(unittest.TestCase):
    def setUp(self):
        self.g = hev.GestureController()

    def tap(self, start):
        return self.g.event(1, start) + self.g.event(0, start + .06)

    def test_single_delayed_until_window_expires(self):
        self.assertEqual(self.tap(1), [])
        self.assertEqual(self.g.tick(1.4), [])
        self.assertEqual(self.g.tick(1.411), ["single"])
        self.assertEqual(self.g.tick(2), [])

    def test_double_tap_emits_once(self):
        self.assertEqual(self.tap(1), [])
        self.assertEqual(self.tap(1.3), ["double"])
        self.assertEqual(self.g.tick(3), [])

    def test_second_press_can_finish_after_window(self):
        self.tap(1)
        self.g.event(1, 1.4)
        self.assertEqual(self.g.tick(1.5), [])
        self.assertEqual(self.g.event(0, 1.6), ["double"])

    def test_late_second_is_two_singles(self):
        self.tap(1)
        self.assertEqual(self.tap(1.5), ["single"])
        self.assertEqual(self.g.tick(2), ["single"])

    def test_triple_is_double_then_single(self):
        self.tap(1)
        self.assertEqual(self.tap(1.2), ["double"])
        self.assertEqual(self.tap(1.4), [])
        self.assertEqual(self.g.tick(2), ["single"])

    def test_long_hold_and_repeats(self):
        self.g.event(1, 1)
        self.assertEqual(self.g.event(2, 1.5), [])
        self.assertEqual(self.g.tick(2), ["long"])
        self.assertEqual(self.g.event(2, 2.5), [])
        self.assertEqual(self.g.event(0, 3), [])
        self.assertEqual(self.g.tick(4), [])

    def test_tap_then_hold_prefers_long_without_suspending_first(self):
        self.tap(1)
        self.g.event(1, 1.2)
        self.assertEqual(self.g.tick(2.21), ["long"])
        self.assertEqual(self.g.event(0, 2.3), [])

    def test_bounce_pulses_and_duplicate_down(self):
        self.g.event(1, 1)
        self.g.event(1, 1.005)
        self.assertEqual(self.g.event(0, 1.01), [])
        self.assertEqual(self.g.tick(2), [])
        self.tap(3)
        self.g.event(1, 3.065)
        self.g.event(0, 3.07)
        self.assertEqual(self.g.tick(4), ["single"])

    def test_resume_or_dropped_event_reset_does_not_synthesize(self):
        self.tap(1)
        self.g.event(1, 1.2)
        self.g.reset()
        self.assertEqual(self.g.event(0, 3), [])
        self.assertEqual(self.g.tick(4), [])
        self.assertEqual(self.tap(5), [])
        self.assertEqual(self.g.tick(6), ["single"])


    def test_deadline_tracks_second_hold_and_returns_to_idle(self):
        self.assertIsNone(self.g.deadline())
        self.g.event(1, 1.003)
        self.assertEqual(self.g.tick(self.g.deadline()), ["long"])
        self.assertIsNone(self.g.deadline())
        self.g.event(0, 2.1)
        self.tap(3)
        self.assertAlmostEqual(self.g.deadline(), 3.41)
        self.g.event(1, 3.2)
        self.assertEqual(self.g.deadline(), 4.2)
        self.assertEqual(self.g.tick(4.2), ["long"])
        self.assertIsNone(self.g.deadline())

    def test_single_deadline_fires_once_and_double_tap_cancels_it(self):
        self.tap(1)
        self.assertEqual(self.g.tick(self.g.deadline()), ["single"])
        self.assertIsNone(self.g.deadline())
        self.tap(3)
        self.assertEqual(self.tap(3.2), ["double"])
        self.assertIsNone(self.g.deadline())


class SleepMonitorTests(unittest.TestCase):
    def library(self):
        library = mock.Mock()
        def open_bus(pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0] = 41
            return 0
        def add_match(bus, slot, match, callback, userdata):
            ctypes.cast(slot, ctypes.POINTER(ctypes.c_void_p))[0] = 42
            self.assertEqual(match, hev.SleepMonitor.MATCH)
            library.callback = callback
            return 0
        def timeout(bus, pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint64))[0] = library.deadline
            return 0
        library.sd_bus_open_system.side_effect = open_bus
        library.sd_bus_add_match.side_effect = add_match
        library.sd_bus_set_method_call_timeout.return_value = 0
        library.sd_bus_get_fd.return_value = 96
        library.sd_bus_get_events.return_value = hev.select.POLLIN
        library.sd_bus_get_timeout.side_effect = timeout
        library.deadline = 2**64 - 1
        return library

    def test_resume_signal_and_bus_deadline(self):
        library = self.library()
        with mock.patch.object(hev.ctypes, "CDLL", return_value=library):
            monitor = hev.SleepMonitor()
        self.assertEqual(monitor.wait_state(), (96, hev.select.POLLIN, None))
        library.deadline = 12_500_000
        self.assertEqual(monitor.wait_state()[2], 12.5)
        def read(message, kind, pointer):
            self.assertEqual(kind, b"b")
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_int))[0] = 0
            return 1
        library.sd_bus_message_read_basic.side_effect = read
        with mock.patch.object(hev.time, "monotonic", return_value=20):
            library.callback(99, None, None)
        library.sd_bus_process.side_effect = [1, 0, 0]
        self.assertEqual(monitor.process(), [(False, 20)])
        self.assertEqual(monitor.process(), [])
        monitor.close()
        monitor.close()
        library.sd_bus_slot_unref.assert_called_once()
        library.sd_bus_close_unref.assert_called_once()

    def test_subscription_failure_closes_bus(self):
        library = self.library()
        library.sd_bus_add_match.side_effect = None
        library.sd_bus_add_match.return_value = -13
        with mock.patch.object(hev.ctypes, "CDLL", return_value=library):
            with self.assertRaisesRegex(RuntimeError, "sleep subscription failed"):
                hev.SleepMonitor()
        library.sd_bus_close_unref.assert_called_once()

    def test_malformed_signal_or_disconnect_fails_closed(self):
        library = self.library()
        with mock.patch.object(hev.ctypes, "CDLL", return_value=library):
            monitor = hev.SleepMonitor()
        library.sd_bus_message_read_basic.return_value = 0
        library.callback(99, None, None)
        library.sd_bus_process.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "no boolean"):
            monitor.process()
        library.sd_bus_process.return_value = -107
        with self.assertRaisesRegex(RuntimeError, "sleep subscription failed"):
            monitor.process()
        monitor.close()

    def test_power_watch_uses_a_second_match_and_coalesces_changes(self):
        library = self.library()
        matches, callbacks = [], []
        def add_match(bus, slot, match, callback, userdata):
            ctypes.cast(slot, ctypes.POINTER(ctypes.c_void_p))[0] = 42
            matches.append(match)
            callbacks.append(callback)
            return 0
        library.sd_bus_add_match.side_effect = add_match
        with mock.patch.object(hev.ctypes, "CDLL", return_value=library):
            monitor = hev.SleepMonitor(watch_power=True)
        self.assertEqual(matches, [hev.SleepMonitor.MATCH, hev.SleepMonitor.POWER_MATCH])
        callbacks[1](99, None, None)
        callbacks[1](99, None, None)
        self.assertTrue(monitor.take_power_changed())
        self.assertFalse(monitor.take_power_changed())
        monitor.close()
        self.assertEqual(library.sd_bus_slot_unref.call_count, 2)

    def test_power_watch_failure_falls_back_to_polling(self):
        library = self.library()
        calls = []
        def add_match(bus, slot, match, callback, userdata):
            calls.append(match)
            if len(calls) == 1:
                ctypes.cast(slot, ctypes.POINTER(ctypes.c_void_p))[0] = 42
                return 0
            return -13
        library.sd_bus_add_match.side_effect = add_match
        with (mock.patch.object(hev.ctypes, "CDLL", return_value=library),
              self.assertLogs("frame-hev", level="WARNING")):
            monitor = hev.SleepMonitor(watch_power=True)
        self.assertFalse(monitor.power_watching)
        self.assertEqual(calls, [hev.SleepMonitor.MATCH, hev.SleepMonitor.POWER_MATCH])
        monitor.close()
        library.sd_bus_slot_unref.assert_called_once()


class BatteryTests(unittest.TestCase):
    def battery(self, root, name, percent, scope=None, kind="Battery"):
        path = root / name
        path.mkdir()
        (path / "type").write_text(kind)
        (path / "capacity").write_text(str(percent))
        if scope:
            (path / "scope").write_text(scope)
        return path

    def test_controller_excluded_and_system_selected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.battery(root, "controller", 100, "Device")
            system = self.battery(root, "max1720x_bat_7-36", 63, "System")
            self.assertEqual(hev.read_battery(root), (system, 63))

    def test_invalid_and_ambiguous_batteries_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.battery(root, "bad", 101)
            self.battery(root, "adapter", 10, kind="Mains")
            with self.assertRaises(RuntimeError):
                hev.read_battery(root)
            self.battery(root, "system1", 44)
            self.battery(root, "system2", 55)
            with self.assertRaises(RuntimeError):
                hev.read_battery(root)


class SteamVRBatteryTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise SteamVR's gauge; the default is the kernel gauge.
        patcher = mock.patch.dict(os.environ, {"FRAME_HEV_BATTERY_SOURCE": "steamvr"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def library(self, fraction=0.45, *, init_error=0, property_error=0, interface_error=0):
        error_pointer = ctypes.POINTER(ctypes.c_int)
        def initialize(error, application):
            self.assertEqual(application, 3)
            ctypes.cast(error, error_pointer)[0] = init_error
            return 1

        def get_float(device, prop, error):
            self.assertEqual((device, prop), (0, 1012))
            error[0] = property_error
            return fraction

        callback = ctypes.CFUNCTYPE(ctypes.c_float, ctypes.c_uint32, ctypes.c_int, error_pointer)(get_float)
        table = (ctypes.c_void_p * 24)()
        table[23] = ctypes.cast(callback, ctypes.c_void_p).value

        def get_interface(name, error):
            self.assertEqual(name, b"FnTable:IVRSystem_026")
            ctypes.cast(error, error_pointer)[0] = interface_error
            return ctypes.addressof(table) if not interface_error else None

        library = mock.Mock()
        library.VR_InitInternal.side_effect = initialize
        library.VR_GetGenericInterface.side_effect = get_interface
        # Keep ctypes objects alive for the native callback during the test.
        library.fixture_table, library.fixture_callback = table, callback
        return library

    def test_hmd_percent_uses_nearest_integer_including_float_representation(self):
        for fraction, expected in ((0.45, 45), (0.46, 46), (0.51, 51), (0, 0), (1, 100)):
            library = self.library(fraction)
            with self.subTest(fraction=fraction), mock.patch.object(hev.ctypes, "CDLL", return_value=library):
                self.assertEqual(hev.openvr_battery_percent(), expected)
                library.VR_ShutdownInternal.assert_called_once()

    def test_invalid_properties_are_rejected_and_connection_closed(self):
        for fraction, error in ((float("nan"), 0), (float("inf"), 0), (-0.1, 0), (1.1, 0), (0.45, 4)):
            library = self.library(fraction, property_error=error)
            with self.subTest(fraction=fraction, error=error), mock.patch.object(hev.ctypes, "CDLL", return_value=library):
                with self.assertRaisesRegex(RuntimeError, "invalid HMD battery"):
                    hev.openvr_battery_percent()
                library.VR_ShutdownInternal.assert_called_once()

    def test_init_failure_does_not_use_function_table(self):
        library = self.library(init_error=121)
        with mock.patch.object(hev.ctypes, "CDLL", return_value=library):
            with self.assertRaisesRegex(RuntimeError, "connection failed"):
                hev.openvr_battery_percent()
        library.VR_GetGenericInterface.assert_not_called()
        library.VR_ShutdownInternal.assert_not_called()

    def test_interface_mismatch_is_rejected_and_connection_closed(self):
        library = self.library(interface_error=105)
        with mock.patch.object(hev.ctypes, "CDLL", return_value=library):
            with self.assertRaisesRegex(RuntimeError, "IVRSystem_026 is unavailable"):
                hev.openvr_battery_percent()
        library.VR_ShutdownInternal.assert_called_once()

    def test_prefers_fresh_steamvr_level_over_raw_kernel_capacity(self):
        with (mock.patch.object(hev.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, stdout=json.dumps({"percent": 51})),
                subprocess.CompletedProcess([], 0, stdout=json.dumps({"percent": 50})),
              ]) as query,
              mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46)) as kernel):
            self.assertEqual(hev.read_battery(), ("openvr:hmd", 51))
            self.assertEqual(hev.read_battery(), ("openvr:hmd", 50))
            self.assertEqual(query.call_args.kwargs["timeout"], 2)
            self.assertTrue(query.call_args.kwargs["check"])
            kernel.assert_not_called()

    def test_default_source_follows_the_kernel_gauge(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRAME_HEV_BATTERY_SOURCE", None)
            with (mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46)) as kernel,
                  mock.patch.object(hev.subprocess, "run") as query):
                self.assertEqual(hev.read_battery(), (Path("/battery"), 46))
                kernel.assert_called_once()
                query.assert_not_called()

    def test_explicit_source_overrides_the_setting(self):
        with mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46)) as kernel:
            self.assertEqual(hev.read_battery(source="kernel"), (Path("/battery"), 46))
            kernel.assert_called_once()
        with (mock.patch.object(hev.subprocess, "run",
                                return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps({"percent": 50}))),
              mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46))):
            self.assertEqual(hev.read_battery(source="steamvr"), ("openvr:hmd", 50))

    def test_unknown_source_is_rejected(self):
        with self.assertRaises(ValueError):
            hev.read_battery(source="upower")

    def test_lowest_source_takes_the_lesser_gauge(self):
        with (mock.patch.object(hev.subprocess, "run",
                                return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps({"percent": 50}))),
              mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46))):
            self.assertEqual(hev.read_battery(source="lowest"), (Path("/battery"), 46))
        with (mock.patch.object(hev.subprocess, "run",
                                return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps({"percent": 40}))),
              mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46))):
            self.assertEqual(hev.read_battery(source="lowest"), ("openvr:hmd", 40))
        with (mock.patch.object(hev.subprocess, "run", side_effect=OSError("missing")),
              mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46)),
              self.assertLogs("frame-hev", level="WARNING")):
            self.assertEqual(hev.read_battery(source="lowest"), (Path("/battery"), 46))

    def test_probe_timeout_or_crash_falls_back_without_interrupting_button_handling(self):
        for error in (subprocess.TimeoutExpired("probe", 2), subprocess.CalledProcessError(-11, "probe"), OSError("missing")):
            with (self.subTest(error=type(error)), mock.patch.object(hev.subprocess, "run", side_effect=error),
                  mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46)),
                  self.assertLogs("frame-hev", level="WARNING")):
                self.assertEqual(hev.read_battery(source="auto"), (Path("/battery"), 46))

    def test_bad_probe_output_falls_back(self):
        for output in ("not json", "[]", '{"percent":null}', '{"percent":true}', '{"percent":101}', '{"percent":-1}'):
            with (self.subTest(output=output), mock.patch.object(hev.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=output)),
                  mock.patch.object(hev, "read_sysfs_battery", return_value=(Path("/battery"), 46)),
                  self.assertLogs("frame-hev", level="WARNING")):
                self.assertEqual(hev.read_battery(source="auto"), (Path("/battery"), 46))

    def test_steamvr_source_does_not_fall_back_to_the_kernel(self):
        with (mock.patch.object(hev.subprocess, "run", side_effect=OSError("missing")),
              mock.patch.object(hev, "read_sysfs_battery") as kernel):
            with self.assertRaises(OSError):
                hev.read_battery(source="steamvr")
            kernel.assert_not_called()

    def test_read_gauges_reads_each_once(self):
        with (mock.patch.object(hev.subprocess, "run",
                                return_value=subprocess.CompletedProcess(
                                    [], 0, stdout=json.dumps({"percent": 50}))) as probe,
              mock.patch.object(hev, "read_sysfs_battery",
                                return_value=(Path("/battery"), 46)) as kernel):
            self.assertEqual(hev.read_gauges(),
                             ((Path("/battery"), 46), ("openvr:hmd", 50)))
            probe.assert_called_once()
            kernel.assert_called_once()

    def test_choose_battery_uses_already_read_gauges(self):
        kernel, steamvr = (Path("/battery"), 46), ("openvr:hmd", 50)
        self.assertEqual(hev.choose_battery(kernel, steamvr, "kernel"), kernel)
        self.assertEqual(hev.choose_battery(kernel, steamvr, "steamvr"), steamvr)
        self.assertEqual(hev.choose_battery(kernel, steamvr, "auto"), steamvr)
        self.assertEqual(hev.choose_battery(kernel, steamvr, "lowest"), kernel)


class AudioTests(unittest.TestCase):
    def assets(self, root):
        names = sorted({name for n in range(101) for name in hev.phrase(n)}
                       | set(hev.BEEP_ASSETS))
        samples = {}
        for i, name in enumerate(names, 1):
            samples[name] = bytes([i, 0]) * 10
            with wave.open(str(root / (name + ".wav")), "wb") as target:
                target.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
                target.writeframes(samples[name])
        return samples

    def test_exact_phrases(self):
        self.assertEqual(hev.phrase(0), ["armor_gone"])
        self.assertEqual(hev.phrase(25), ["power_level_is", "twentyfive", "percent"])
        self.assertEqual(hev.phrase(41), ["power_level_is", "fourty", "one", "percent"])
        self.assertEqual(hev.phrase(100), ["power_level_is", "onehundred", "percent"])
        for n in (-1, 101):
            with self.assertRaises(ValueError):
                hev.phrase(n)

    def test_all_percentages_preserve_pcm_in_order_and_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            samples = self.assets(root)
            self.assertEqual(hev.validate_assets(root)["sample_rate"], 22050)
            for percent in range(101):
                output = hev.compose_wave(root, percent, root / "cache")
                fmt, frames = hev.read_pcm(output)
                self.assertEqual(fmt, (1, 2, 22050))
                self.assertEqual(frames, b"".join(samples[n] for n in hev.phrase(percent)))
                self.assertEqual(output, hev.compose_wave(root, percent, root / "cache"))

    def test_s16_pcm_expands_unsigned_eight_bit_to_signed_sixteen_bit(self):
        fmt, frames = hev.s16_pcm((1, 1, 8000), b"\x00\x80\xff")
        self.assertEqual(fmt, (1, 2, 8000))
        self.assertEqual(struct.unpack("<hhh", frames), (-32768, 0, 32512))
        original = struct.pack("<hh", 1234, -1234)
        self.assertEqual(hev.s16_pcm((1, 2, 8000), original),
                         ((1, 2, 8000), original))

    def test_resample_pcm_interpolates_at_pitch_step(self):
        fmt = (1, 2, 8000)
        _, frames = hev.resample_pcm(fmt, struct.pack("<4h", 0, 100, 200, 300), 1.5)
        self.assertEqual(struct.unpack("<3h", frames), (0, 150, 300))
        _, frames = hev.resample_pcm(fmt, struct.pack("<6h", 0, 100, 200, 300, 400, 500), 2.0)
        self.assertEqual(struct.unpack("<3h", frames), (0, 200, 400))

    def test_warning_beep_patterns_are_prepended_and_validated(self):
        self.assertEqual(hev.BEEP_ASSETS, ("beep", "_comma"))
        self.assertEqual(hev.BEEP_PITCH, 1.4)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            samples = self.assets(root)
            plain = hev.compose_wave(root, 20, root / "cache")
            outputs = set()
            for beeps in (1, 2, 3):
                with_beeps = hev.compose_wave(root, 20, root / "cache", beeps=beeps)
                self.assertNotIn(with_beeps, outputs)
                outputs.add(with_beeps)
                fmt, frames = hev.read_pcm(with_beeps)
                self.assertEqual(fmt, (1, 2, 22050))
                expected_beeps = hev.resample_pcm(
                    fmt, b"".join(samples[name] for name in hev.BEEP_ASSETS * beeps),
                    hev.BEEP_PITCH)[1]
                self.assertEqual(frames, expected_beeps
                                 + b"".join(samples[name] for name in hev.phrase(20)))
            self.assertNotIn(plain, outputs)
            with self.assertRaises(ValueError):
                hev.compose_wave(root, 20, root / "cache", beeps=4)
            (root / "_comma.wav").unlink()
            with self.assertRaises(OSError):
                hev.validate_assets(root)

    def test_eight_bit_assets_are_played_as_signed_sixteen_bit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            names = sorted({name for n in range(101) for name in hev.phrase(n)}
                           | set(hev.BEEP_ASSETS))
            raw = {}
            for i, name in enumerate(names, 1):
                raw[name] = bytes([0, 128, 255, i]) * 4
                with wave.open(str(root / (name + ".wav")), "wb") as target:
                    target.setparams((1, 1, 11025, 0, "NONE", "not compressed"))
                    target.writeframes(raw[name])
            self.assertEqual(hev.validate_assets(root)["sample_width"], 1)
            output = hev.compose_wave(root, 25, root / "cache")
            fmt, frames = hev.read_pcm(output)
            self.assertEqual(fmt, (1, 2, 11025))
            expected = b"".join(hev.s16_pcm((1, 1, 11025), raw[name])[1]
                                for name in hev.phrase(25))
            self.assertEqual(frames, expected)

    def test_s16_wave_converts_standalone_clip_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "off.wav"
            with wave.open(str(source), "wb") as target:
                target.setparams((1, 1, 11025, 0, "NONE", "not compressed"))
                target.writeframes(b"\x00\x80\xff")
            first = hev.s16_wave(source, root / "cache")
            fmt, frames = hev.read_pcm(first)
            self.assertEqual(fmt, (1, 2, 11025))
            self.assertEqual(struct.unpack("<hhh", frames), (-32768, 0, 32512))
            self.assertEqual(first, hev.s16_wave(source, root / "cache"))

    def test_mismatched_assets_rejected_and_content_changes_invalidate_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assets(root)
            first = hev.compose_wave(root, 1, root / "cache")
            with wave.open(str(root / "one.wav"), "wb") as target:
                target.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
                target.writeframes(b"\x7f\x00" * 10)
            self.assertNotEqual(first, hev.compose_wave(root, 1, root / "cache"))
            with wave.open(str(root / "percent.wav"), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                target.writeframes(b"\0" * 40)
            with self.assertRaises(ValueError):
                hev.compose_wave(root, 1, root / "cache")
            with self.assertRaises(ValueError):
                hev.validate_assets(root)


class ChargerTests(unittest.TestCase):
    def source(self, root, *, width=1, channels=1, rate=8000, frames=800, value=None,
               name="suitcharge1.wav"):
        path = root / name
        if width == 1:
            sample = bytes([255 if value is None else value]) * channels
        else:
            sample = struct.pack("<h", 10_000 if value is None else value) * channels
        with wave.open(str(path), "wb") as target:
            target.setnchannels(channels)
            target.setsampwidth(width)
            target.setframerate(rate)
            target.writeframes(sample * frames)
        return path

    def test_external_power_prefers_online_at_full_charge(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            battery = root / "max1720x_bat_7-36"
            battery.mkdir()
            (battery / "type").write_text("Battery\n")
            (battery / "capacity").write_text("100\n")
            (battery / "status").write_text("Full\n")
            line = root / "pm8550b-charger"
            line.mkdir()
            (line / "type").write_text("Mains\n")
            (line / "online").write_text("1\n")
            self.assertIs(hev.read_external_power(root), True)
            (line / "online").write_text("0\n")
            self.assertIs(hev.read_external_power(root), False)
            (battery / "status").write_text("Charging\n")
            self.assertIs(hev.read_external_power(root), True)
        self.assertIsNone(hev.read_external_power(Path("/nonexistent/power_supply")))

    def test_external_power_falls_back_to_charging_status(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            battery = root / "battery"
            battery.mkdir()
            (battery / "type").write_text("Battery\n")
            (battery / "capacity").write_text("55\n")
            (battery / "status").write_text("Charging\n")
            self.assertIs(hev.read_external_power(root), True)
            (battery / "status").write_text("Discharging\n")
            self.assertIs(hev.read_external_power(root), False)

    def test_plug_and_unplug_transitions_are_what_trigger_audio(self):
        submitted = []
        plug = lambda: submitted.append("plug")
        unplug = lambda: submitted.append("unplug")
        state = hev.apply_external_power(False, True, plug, unplug)
        self.assertEqual(submitted, ["plug"])
        state = hev.apply_external_power(state, True, plug, unplug)
        state = hev.apply_external_power(state, None, plug, unplug)
        self.assertEqual(submitted, ["plug"])
        self.assertIs(state, True)
        state = hev.apply_external_power(state, False, plug, unplug)
        self.assertEqual(submitted, ["plug", "unplug"])
        self.assertIs(state, False)
        self.assertIs(hev.apply_external_power(None, True, plug, unplug), True)
        self.assertEqual(submitted, ["plug", "unplug"])

    def test_battery_full_and_arming(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            battery = root / "max1720x_bat_7-36"
            battery.mkdir()
            (battery / "type").write_text("Battery\n")
            (battery / "capacity").write_text("99\n")
            self.assertIs(hev.battery_full(root), False)
            (battery / "capacity").write_text("100\n")
            self.assertIs(hev.battery_full(root), True)
        self.assertIsNone(hev.battery_full(Path("/nonexistent/power_supply")))
        self.assertEqual(hev.full_charge_transition(True, False, "idle"), ("armed", False))
        self.assertEqual(hev.full_charge_transition(True, False, "armed"), ("armed", False))
        self.assertEqual(hev.full_charge_transition(True, True, "armed"), ("notified", True))
        self.assertEqual(hev.full_charge_transition(True, False, "notified"), ("notified", False))
        self.assertEqual(hev.full_charge_transition(True, True, "notified"), ("notified", False))
        self.assertEqual(hev.full_charge_transition(False, None, "notified"), ("idle", False))
        self.assertEqual(hev.full_charge_transition(None, True, "armed"), ("armed", False))
        self.assertEqual(hev.full_charge_transition(True, None, "armed"), ("armed", False))
        self.assertEqual(hev.full_charge_transition(True, True, "idle"), ("notified", False))
        with self.assertRaises(ValueError):
            hev.full_charge_transition(True, False, "unknown")

    def test_streamed_charge_sequence_uses_configured_loop_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            loop = self.source(root, frames=3000, value=100)
            start = self.source(root, name="suitchargeok1.wav", frames=3000, value=200)
            before = set(root.iterdir())
            fmt, chunks = hev.charge_audio(loop, 1000, 1000, start_source=start)
            output = b"".join(chunks)
            self.assertEqual(fmt, (1, 2, 8000))
            self.assertEqual(len(output), 18000)
            samples = struct.unpack("<9000h", output)
            self.assertEqual(samples[0], 18432)
            self.assertEqual(samples[999], 18432)
            self.assertEqual(samples[1000], 18432)
            self.assertEqual(samples[2999], 11264)
            self.assertEqual(samples[3000], -7168)
            self.assertEqual(samples[8999], 0)
            self.assertEqual(set(root.iterdir()), before)

    def test_zero_fade_keeps_the_hum_until_the_loop_ends(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            loop = self.source(root, frames=3000, value=100)
            start = self.source(root, name="suitchargeok1.wav", frames=3000, value=200)
            fmt, chunks = hev.charge_audio(loop, 500, 0, start_source=start)
            output = b"".join(chunks)
            self.assertEqual(fmt, (1, 2, 8000))
            samples = struct.unpack("<5000h", output)
            self.assertEqual(samples[3000], -7168)
            self.assertEqual(samples[-1], -7168)

    def test_start_cue_requires_matching_pcm_format(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            loop = self.source(root, value=100)
            start = self.source(root, width=2, name="suitchargeok1.wav", value=200)
            with self.assertRaises(ValueError):
                hev.charge_audio(loop, 1000, 0, start_source=start)

    def test_sixteen_bit_start_cue_is_mixed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            loop = self.source(root, width=2, value=1000)
            start = self.source(root, width=2, name="suitchargeok1.wav", value=2000)
            _, chunks = hev.charge_audio(loop, 500, 500, start_source=start)
            samples = struct.unpack("<4000h", b"".join(chunks))
            self.assertEqual(samples[0], 2000)
            self.assertEqual(samples[799], 3000)
            self.assertEqual(samples[800], 1000)
            self.assertEqual(samples[-1], 0)

    def test_sixteen_bit_fade_reaches_silence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root, width=2, frames=800)
            _, chunks = hev.charge_audio(source, 500, 500)
            samples = struct.unpack("<4000h", b"".join(chunks))
            self.assertEqual(samples[0], 10_000)
            self.assertEqual(samples[-1], 0)

    def test_settings_and_parsers(self):
        self.assertTrue(hev.parse_charge_sound("yes"))
        self.assertFalse(hev.parse_charge_sound("off"))
        with self.assertRaises(ValueError):
            hev.parse_charge_sound("sometimes")
        self.assertTrue(hev.parse_switch("yes", "X"))
        self.assertFalse(hev.parse_switch("off", "X"))
        with self.assertRaisesRegex(ValueError, "X must be on or off"):
            hev.parse_switch("sometimes", "X")
        self.assertEqual(hev.parse_duration_ms("2500.4", "X", 5000, 0), 2500)
        self.assertIsNone(hev.settings_problem(
            "FRAME_HEV_CHARGE_SOUND=off\nFRAME_HEV_CHARGE_LOOP_MS=10000\n"
            "FRAME_HEV_CHARGE_FADE_MS=0\nFRAME_HEV_CHARGE_UNPLUG_SOUND=off\n"
            "FRAME_HEV_CHARGE_FULL_SOUND=off\n"))
        for bad, expected in (("FRAME_HEV_CHARGE_SOUND=sometimes\n", "on or off"),
                              ("FRAME_HEV_CHARGE_UNPLUG_SOUND=sometimes\n", "on or off"),
                              ("FRAME_HEV_CHARGE_FULL_SOUND=sometimes\n", "on or off"),
                              ("FRAME_HEV_CHARGE_LOOP_MS=99\n", "between 100 and 600000"),
                              ("FRAME_HEV_CHARGE_FADE_MS=-1\n", "between 0 and 600000")):
            with self.subTest(bad=bad):
                self.assertIn(expected, hev.settings_problem(bad))
        with mock.patch.dict(os.environ, {
                "FRAME_HEV_CHARGE_SOUND": "true",
                "FRAME_HEV_CHARGE_UNPLUG_SOUND": "false",
                "FRAME_HEV_CHARGE_FULL_SOUND": "true",
                "FRAME_HEV_CHARGE_LOOP_MS": "2500",
                "FRAME_HEV_CHARGE_FADE_MS": "0"}, clear=True):
            args = hev.parser().parse_args(["run"])
        self.assertIs(args.charge_sound, True)
        self.assertIs(args.charge_unplug_sound, False)
        self.assertIs(args.charge_full_sound, True)
        self.assertEqual((args.charge_loop_ms, args.charge_fade_ms), (2500.0, 0.0))

    def test_submit_charge_is_bounded_and_playback_is_queued(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True,
                               charge_file=Path("/charge.wav"),
                               charge_start_file=Path("/start.wav"),
                               charge_loop_ms=1000, charge_fade_ms=500, volume=0.65)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        with mock.patch.object(hev, "suspend_offset", return_value=4):
            runner.submit_charge()
            runner.submit_charge()
        self.assertEqual(runner.charge.qsize(), 1)
        self.assertEqual(runner.charge.get_nowait(), ("plug", 4))
        runner.charge.task_done()

        runner.charge.put(("plug", 7))
        chunks = iter([b"\x80\x00"])
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, False, True]),
              mock.patch.object(hev, "stale_action", return_value=False),
              mock.patch.object(hev, "charge_audio", return_value=((1, 2, 8000), chunks)),
              mock.patch.object(runner, "play_stream") as play):
            runner.charge_work()
        command, streamed, timeout, marker = play.call_args.args
        self.assertEqual(command[:2], ["pw-play", "--raw"])
        self.assertIn("--format=s16", command)
        self.assertEqual(list(streamed), [b"\x80\x00"])
        self.assertGreaterEqual(timeout, 30)
        self.assertEqual(marker, 7)
        self.assertIs(play.call_args.kwargs["cancel"], runner.charge_cancel)
        self.assertTrue(play.call_args.kwargs["charge"])
        self.assertEqual(runner.charge.unfinished_tasks, 0)

    def test_streamed_playback_writes_chunks_and_cleans_up(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=False,
                               volume=0.65)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        process = mock.Mock()
        process.stdin = mock.Mock()
        process.poll.return_value = 0
        process.returncode = 0
        with (mock.patch.object(hev.subprocess, "Popen", return_value=process) as popen,
              mock.patch.object(hev, "stale_action", return_value=False)):
            runner.play_stream(["pw-play", "--raw", "-"],
                               iter([b"abc", b"def"]), 10, 3)
        popen.assert_called_once_with(["pw-play", "--raw", "-"],
                                     stdin=hev.subprocess.PIPE, bufsize=0)
        self.assertEqual(process.stdin.write.call_args_list,
                         [mock.call(b"abc"), mock.call(b"def")])
        process.stdin.close.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=10)
        self.assertNotIn(process, runner.processes)

    def test_streamed_playback_stops_when_cancelled(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=False,
                               volume=0.65)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        process = mock.Mock()
        process.stdin = mock.Mock()
        process.poll.return_value = 0
        process.returncode = -15
        cancel = hev.threading.Event()
        process.stdin.write.side_effect = lambda _chunk: cancel.set()
        with (mock.patch.object(hev.subprocess, "Popen", return_value=process),
              mock.patch.object(hev, "stale_action", return_value=False)):
            runner.play_stream(["pw-play", "--raw", "-"],
                               iter([b"abc", b"def"]), 10, 3, cancel=cancel)
        process.stdin.write.assert_called_once_with(b"abc")
        process.stdin.close.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=10)

    def test_stop_charge_cancels_hum_and_clears_queue(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        process = mock.Mock()
        process.poll.return_value = None
        runner.charge_process = process
        runner.charge.put(7)
        runner.stop_charge()
        self.assertTrue(runner.charge_cancel.is_set())
        process.terminate.assert_called_once_with()
        self.assertTrue(runner.charge.empty())
        self.assertEqual(runner.charge.unfinished_tasks, 0)

    def test_submit_unplug_uses_open_stream_or_falls_back(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True,
                               charge_unplug_sound=True)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.charge_active = True
        with mock.patch.object(hev, "suspend_offset", return_value=5):
            runner.submit_unplug()
        self.assertTrue(runner.charge_unplug.is_set())
        self.assertTrue(runner.effects.empty())

        runner.charge_active = False
        runner.charge_unplug.clear()
        with mock.patch.object(hev, "suspend_offset", return_value=6):
            runner.submit_unplug()
        self.assertEqual(runner.effects.get_nowait(), ("unplug", 6))
        runner.effects.task_done()

    def test_rapid_replug_keeps_the_off_cue_then_starts_a_fresh_plug(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True,
                               charge_unplug_sound=True)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.charge_connected = True
        runner.charge_active = True
        with mock.patch.object(hev, "suspend_offset", return_value=8):
            runner.submit_unplug()
            runner.submit_charge()
        self.assertTrue(runner.charge_unplug.is_set())
        self.assertEqual(runner.charge.qsize(), 1)
        self.assertTrue(runner.effects.empty())

        runner.charge_active = False
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, True]),
              mock.patch.object(hev, "stale_action", return_value=False),
              mock.patch.object(runner, "play_charge_session") as play):
            runner.charge_work()
        self.assertFalse(runner.charge_unplug.is_set())
        play.assert_called_once_with("plug", 8)
        self.assertEqual(runner.charge.unfinished_tasks, 0)

    def test_queued_plug_is_skipped_if_power_is_still_disconnected(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True,
                               charge_unplug_sound=True)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.charge_connected = False
        runner.charge.put(("plug", 9))
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, True]),
              mock.patch.object(runner, "play_charge_session") as play):
            runner.charge_work()
        play.assert_not_called()
        self.assertEqual(runner.charge.unfinished_tasks, 0)

    def test_unplug_cue_reuses_the_open_stream_and_is_boosted(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True,
                               charge_unplug_sound=True,
                               charge_file=Path("/charge.wav"),
                               charge_start_file=Path("/start.wav"),
                               charge_unplug_file=Path("/off.wav"),
                               charge_loop_ms=1000, charge_fade_ms=0, volume=0.65)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.charge_connected = True
        hum_chunks = iter([b"hum1", b"hum2"])

        def play(command, streamed, timeout, marker, **kwargs):
            self.assertTrue(runner.charge_active)
            self.assertEqual(next(streamed), b"hum1")
            runner.charge_unplug.set()
            self.assertEqual(list(streamed), [struct.pack("<hh", -29491, -22118)])

        with (mock.patch.object(hev, "charge_audio",
                                return_value=((1, 2, 8000), hum_chunks)),
              mock.patch.object(hev, "read_pcm",
                                return_value=((1, 1, 8000), b"\x40\x50")),
              mock.patch.object(runner, "play_stream", side_effect=play) as playback):
            runner.play_charge_session("plug", 7)
        self.assertFalse(runner.charge_active)
        command = playback.call_args.args[0]
        self.assertEqual(command[:2], ["pw-play", "--raw"])
        self.assertIn("--format=s16", command)
        self.assertEqual(playback.call_args.kwargs["start_delay"], hev.CHARGE_START_DELAY)

    def test_prime_session_stays_idle_until_the_off_cue(self):
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=True,
                               charge_unplug_sound=True,
                               charge_file=Path("/charge.wav"),
                               charge_start_file=Path("/start.wav"),
                               charge_unplug_file=Path("/off.wav"),
                               charge_loop_ms=1000, charge_fade_ms=0, volume=0.65)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.charge_connected = True

        def unplug():
            time.sleep(0.05)
            runner.charge_unplug.set()

        def play(command, streamed, timeout, marker, **kwargs):
            self.assertTrue(runner.charge_active)
            timer = hev.threading.Thread(target=unplug)
            timer.start()
            self.assertEqual(list(streamed), [struct.pack("<hh", -29491, -22118)])
            timer.join()

        with (mock.patch.object(hev, "charge_audio",
                                return_value=((1, 2, 8000), iter([]))),
              mock.patch.object(hev, "read_pcm",
                                return_value=((1, 1, 8000), b"\x40\x50")),
              mock.patch.object(runner, "play_stream", side_effect=play) as playback):
            runner.play_charge_session("prime", 7)
        self.assertFalse(runner.charge_active)
        self.assertEqual(playback.call_args.kwargs["start_delay"], 0.0)

    def test_scale_pcm_clamps_instead_of_wrapping(self):
        self.assertEqual(hev.scale_pcm(b"\x00\x80\xff", 1, 2.0),
                         b"\x00\x80\xff")
        samples = struct.pack("<hh", 20000, -20000)
        self.assertEqual(hev.scale_pcm(samples, 2, 2.0),
                         struct.pack("<hh", 32767, -32768))

    def test_effect_worker_plays_unplug_and_full_charge(self):
        assets = Path("/assets/fvox")
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=False,
                               charge_unplug_sound=True, charge_full_sound=True,
                               volume=0.65, assets=assets,
                               charge_unplug_file=Path("/off.wav"))
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.effects.put(("unplug", 1))
        runner.effects.put(("full", 2))
        runner.effects.put(None)
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, False, False]),
              mock.patch.object(hev, "stale_action", return_value=False),
              mock.patch.object(hev, "s16_wave", return_value=Path("/off16.wav")) as convert,
              mock.patch.object(hev, "compose_wave", return_value=Path("/full.wav")) as compose,
              mock.patch.object(runner, "execute") as execute):
            runner.effect_work()
        self.assertEqual(execute.call_args_list, [
            mock.call(["pw-play", "--volume=0.65", "/off16.wav"], 30, 1),
            mock.call(["pw-play", "--volume=0.65", "/full.wav"], 30, 2),
        ])
        convert.assert_called_once_with(Path("/off.wav"))
        compose.assert_called_once_with(assets, 100, beeps=2)
        self.assertEqual(runner.effects.unfinished_tasks, 0)

    def test_full_charge_sound_respects_warning_beep_switch(self):
        assets = Path("/assets/fvox")
        args = SimpleNamespace(button="power", dry_run=False, charge_sound=False,
                               charge_unplug_sound=False, charge_full_sound=True,
                               volume=0.65, assets=assets, beeps=False)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.effects.put(("full", 4))
        runner.effects.put(None)
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, False]),
              mock.patch.object(hev, "stale_action", return_value=False),
              mock.patch.object(hev, "compose_wave", return_value=Path("/full.wav")) as compose,
              mock.patch.object(runner, "execute")):
            runner.effect_work()
        compose.assert_called_once_with(assets, 100, beeps=0)

    def test_dry_run_charger_does_not_play(self):
        args = SimpleNamespace(button="power", dry_run=True, charge_sound=True,
                               charge_unplug_sound=True, charge_full_sound=True)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        with self.assertLogs("frame-hev", level="INFO"):
            runner.submit_charge()
            runner.submit_unplug()
            runner.submit_full()
        self.assertTrue(runner.charge.empty())
        self.assertTrue(runner.effects.empty())


class DeviceTests(unittest.TestCase):
    def test_resolves_by_name_and_refuses_other_keys(self):
        inventory = [{"path": "/dev/input/event8", "name": "pmic_pwrkey", "keys": [116]}]
        with mock.patch.object(hev, "input_inventory", return_value=inventory):
            self.assertEqual(hev.resolve_device("power")["path"], "/dev/input/event8")
            inventory[0]["keys"].append(115)
            with self.assertRaises(RuntimeError):
                hev.resolve_device("power")

    def test_aux_can_share_volume_key(self):
        with mock.patch.object(hev, "input_inventory", return_value=[
                {"path": "/dev/input/event2", "name": "gpio-keys", "keys": [115, 353]}]):
            self.assertEqual(hev.resolve_device("aux")["name"], "gpio-keys")


class RuntimeSafetyTests(unittest.TestCase):
    def exercise_runtime(self, steps, *, button="power", expected_error=KeyboardInterrupt,
                         charge_sound=False, charge_unplug_sound=False,
                         charge_full_sound=False):
        """Drive actual run() with independently readable bus/input/quit fds."""
        state = {"now": 1.0, "offset": 0.0, "data": b"", "transitions": []}
        handlers, waits = {}, []
        monitor, runner = mock.Mock(), mock.Mock()
        monitor.process.side_effect = lambda: state.pop("transitions", [])
        monitor.wait_state.return_value = (96, hev.select.POLLIN, None)
        monitor.take_power_changed.return_value = False
        runner.errors = hev.queue.Queue()

        def wait(readers, writers, errors, timeout):
            waits.append((readers, writers, timeout))
            if not steps:
                raise KeyboardInterrupt
            now, offset, readable, data, transitions, action = steps.pop(0)
            state.update(now=now, offset=offset, data=data, transitions=transitions)
            if action == "quit":
                handlers[hev.signal.SIGTERM]()
            elif action == "error":
                runner.errors.put(RuntimeError("Steam failed"))
            return readable, [], []

        def register(sig, handler):
            handlers[sig] = handler
            return mock.Mock()

        with tempfile.TemporaryDirectory() as temporary:
            args = SimpleNamespace(button=button, dry_run=True, device=None, device_name=None,
                                   lock_file=Path(temporary)/"runtime.lock", double_tap_ms=350,
                                   long_hold_ms=1000, debounce_ms=25, resume_guard_ms=1000,
                                   thresholds=(), threshold_poll=120, charge_sound=charge_sound,
                                   charge_unplug_sound=charge_unplug_sound,
                                   charge_full_sound=charge_full_sound,
                                   charge_loop_ms=5000, charge_fade_ms=5000, volume=0.65,
                                   assets=Path(temporary)/"assets"/"fvox")
            with (mock.patch.object(hev.Path, "home", return_value=Path(temporary)),
                  mock.patch.object(hev, "resolve_device", return_value={"path":"fake", "name":"test"}),
                  mock.patch.object(hev, "get_bits", return_value=set()),
                  mock.patch.object(hev.os, "pipe", return_value=(97, 98)),
                  mock.patch.object(hev.os, "set_blocking"),
                  mock.patch.object(hev.os, "open", return_value=99),
                  mock.patch.object(hev.os, "close") as close,
                  mock.patch.object(hev.os, "write") as write,
                  mock.patch.object(hev.os, "read", side_effect=lambda fd, size:state["data"] if fd==99 else b"\0"),
                  mock.patch.object(hev.fcntl, "ioctl"),
                  mock.patch.object(hev.time, "CLOCK_BOOTTIME", 7, create=True),
                  mock.patch.object(hev.time, "monotonic", side_effect=lambda:state["now"]),
                  mock.patch.object(hev.time, "clock_gettime", side_effect=lambda _:state["now"]+state["offset"]),
                  mock.patch.object(hev.select, "select", side_effect=wait),
                  mock.patch.object(hev.signal, "signal", side_effect=register),
                  mock.patch.object(hev, "notify_ready"),
                  mock.patch.object(hev, "SleepMonitor", return_value=monitor),
                  mock.patch.object(hev, "ActionRunner", return_value=runner)):
                if expected_error:
                    with self.assertRaises(expected_error):
                        hev.run(args)
                else:
                    hev.run(args)
                self.assertEqual(close.call_args_list, [mock.call(99), mock.call(97), mock.call(98)])
                runner.close.assert_called_once()
                monitor.close.assert_called_once()
                return runner, waits, write

    def events(self, key, pairs):
        return b"".join(hev.EVENT.pack(int(timestamp), round((timestamp-int(timestamp))*1_000_000),
                                       hev.EV_KEY, key, value) for timestamp, value in pairs)

    def test_aux_resume_notification_preserves_later_fresh_double_tap(self):
        wake = self.events(hev.KEY_AUX, [(20.2,1), (20.26,0)])
        fresh = self.events(hev.KEY_AUX, [(30,1),(30.06,0),(30.2,1),(30.26,0)])
        steps = [(20,30,[96],b"",[(False,20)],None),
                 (20.3,30,[99],wake,[],None),
                 (30.3,30,[99],fresh,[],None)]
        with self.assertLogs("frame-hev", level="INFO"):
            runner, waits, _ = self.exercise_runtime(steps, button="aux")
        runner.submit.assert_called_once_with("double")
        self.assertTrue(all(timeout is None for _, _, timeout in waits))

    def test_gesture_deadlines_wake_without_input(self):
        tap = self.events(hev.KEY_POWER, [(2,1),(2.06,0)])
        hold = self.events(hev.KEY_POWER, [(3,1)])
        release = self.events(hev.KEY_POWER, [(4.1,0)])
        steps = [(2.1,0,[99],tap,[],None),(2.41,0,[],b"",[],None),
                 (3,0,[99],hold,[],None),(4,0,[],b"",[],None),
                 (4.1,0,[99],release,[],None)]
        runner, waits, _ = self.exercise_runtime(steps)
        self.assertEqual(runner.submit.call_args_list, [mock.call("single"), mock.call("long")])
        self.assertAlmostEqual(waits[1][2], 0.31)
        self.assertEqual(waits[3][2], 1)
        self.assertIsNone(waits[4][2])

    def test_charger_sound_fires_only_when_power_transitions_to_connected(self):
        for initial, later, calls in ((False, True, 1), (True, True, 0), (None, True, 0)):
            with (self.subTest(initial=initial),
                  mock.patch.object(hev, "read_external_power", side_effect=[initial, later])):
                runner, _, _ = self.exercise_runtime([(6.1, 0, [], b"", [], None)],
                                                     charge_sound=True)
            self.assertEqual(runner.submit_charge.call_count, calls)

    def test_unplug_event_stops_hum_and_queues_the_cue(self):
        with mock.patch.object(hev, "read_external_power", side_effect=[True, False]):
            runner, _, _ = self.exercise_runtime(
                [(6.1, 0, [], b"", [], None)], charge_sound=True,
                charge_unplug_sound=True)
        runner.submit_prime.assert_called_once_with()
        runner.submit_unplug.assert_called_once_with()
        runner.submit_charge.assert_not_called()

    def test_full_sound_requires_a_connected_charge_below_full(self):
        for readings, calls in (([False, True], 1), ([True, True], 0), ([None, True], 0)):
            with (self.subTest(readings=readings),
                  mock.patch.object(hev, "read_external_power", side_effect=[True, True]),
                  mock.patch.object(hev, "battery_full", side_effect=readings)):
                runner, _, _ = self.exercise_runtime(
                    [(6.1, 0, [], b"", [], None)], charge_sound=True,
                    charge_full_sound=True)
            self.assertEqual(runner.submit_full.call_count, calls)

    def test_full_sound_latches_across_gauge_fluctuations_until_disconnect(self):
        steps = [(6.1, 0, [], b"", [], None), (11.2, 0, [], b"", [], None),
                 (16.3, 0, [], b"", [], None), (21.4, 0, [], b"", [], None),
                 (26.5, 0, [], b"", [], None), (31.6, 0, [], b"", [], None)]
        with (mock.patch.object(hev, "read_external_power",
                                side_effect=[True, True, True, True, False, True, True]),
              mock.patch.object(hev, "battery_full",
                                side_effect=[False, True, False, True, False, True])):
            runner, _, _ = self.exercise_runtime(
                steps, charge_sound=True, charge_unplug_sound=True,
                charge_full_sound=True)
        self.assertEqual(runner.submit_full.call_count, 2)
        self.assertEqual(runner.submit_unplug.call_count, 1)
        self.assertEqual(runner.submit_charge.call_count, 1)

    def test_signal_quit_precedes_simultaneous_input(self):
        data = self.events(hev.KEY_POWER, [(2,1),(2.06,0),(2.2,1),(2.26,0)])
        runner, _, write = self.exercise_runtime([(2.3,0,[97,99],data,[],"quit")], expected_error=None)
        runner.submit.assert_not_called()
        write.assert_called_once_with(98, b"\0")

    def test_worker_error_precedes_simultaneous_input(self):
        data = self.events(hev.KEY_POWER, [(2,1),(2.06,0),(2.2,1),(2.26,0)])
        runner, _, _ = self.exercise_runtime([(2.3,0,[97,99],data,[],"error")], expected_error=RuntimeError)
        runner.submit.assert_not_called()

    def test_aux_never_dispatches_steam_and_audio_queue_is_bounded(self):
        args = SimpleNamespace(button="aux", dry_run=False)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args)
        runner.submit("double")
        runner.submit("long")
        self.assertTrue(runner.steam.empty())
        self.assertTrue(runner.audio.empty())
        with mock.patch.object(hev, "suspend_offset", return_value=0):
            runner.submit("single")
            with self.assertLogs("frame-hev", level="WARNING"):
                runner.submit("single")
        self.assertEqual(runner.audio.qsize(), 1)
        self.assertEqual(runner.audio.get_nowait(), ("single", "announce", 0))

    def test_custom_bindings_map_single_announce_and_double_sleep(self):
        args = SimpleNamespace(button="power", dry_run=False)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args, bindings={
                "single": "announce", "double": "sleep", "long": "none"})
        with mock.patch.object(hev, "suspend_offset", return_value=7):
            runner.submit("single")
            runner.submit("double")
            runner.submit("long")
        self.assertEqual(runner.audio.get_nowait(), ("single", "announce", 7))
        self.assertEqual(runner.steam.get_nowait(), ("double", "sleep", 7))
        self.assertTrue(runner.audio.empty())
        self.assertTrue(runner.steam.empty())

    def test_invalid_binding_action_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown gesture action: bogus"):
            hev.ActionRunner(SimpleNamespace(button="power", dry_run=True),
                             bindings={"single": "bogus"})

    def test_threshold_announcement_bypasses_gesture_bindings(self):
        args = SimpleNamespace(button="power", dry_run=False)
        with mock.patch.object(hev.threading, "Thread"):
            runner = hev.ActionRunner(args, bindings={
                "single": "sleep", "double": "announce", "long": "none"})
        with mock.patch.object(hev, "suspend_offset", return_value=13):
            runner.submit_action("announce")
        self.assertEqual(runner.audio.get_nowait(), ("threshold", "announce", 13))
        self.assertTrue(runner.steam.empty())

    def test_announcements_get_warning_beeps_by_battery_state(self):
        cases = ((20, 21, 1, True, False), (20, 20, 3, True, False),
                 (20, 0, 3, True, False), ("off", 10, 0, True, False),
                 (None, 15, 3, True, False), (20, 100, 2, True, False),
                 (15, 16, 1, True, False), (20, 10, 0, False, False),
                 (20, 20, 1, True, True), (20, 0, 1, True, True),
                 (20, 100, 2, True, True))
        for threshold, percent, expected, enabled, charging in cases:
            with self.subTest(threshold=threshold, percent=percent,
                              enabled=enabled, charging=charging):
                args = SimpleNamespace(button="power", dry_run=False,
                                       assets=Path("/assets/fvox"), volume=0.65,
                                       beeps=enabled)
                if threshold is not None:
                    args.beep_threshold = threshold
                with mock.patch.object(hev.threading, "Thread"):
                    runner = hev.ActionRunner(args)
                runner.audio.put(("single", "announce", 0))
                with (mock.patch.object(runner.stop, "is_set", side_effect=[False, True]),
                      mock.patch.object(hev, "stale_action", return_value=False),
                      mock.patch.object(hev, "preparing_for_sleep", return_value=False),
                      mock.patch.object(hev, "read_battery", return_value=("test", percent)),
                      mock.patch.object(hev, "read_charging", return_value=charging),
                      mock.patch.object(hev, "compose_wave",
                                        return_value=Path("/phrase.wav")) as compose,
                      mock.patch.object(runner, "execute") as execute,
                      self.assertLogs("frame-hev", level="INFO")):
                    runner.work(runner.audio)
                compose.assert_called_once_with(args.assets, percent, beeps=expected)
                execute.assert_called_once_with(
                    ["pw-play", "--volume=0.65", "/phrase.wav"], 30, 0)
                self.assertEqual(runner.audio.unfinished_tasks, 0)

    def test_parser_reads_bindings_from_environment_and_uses_defaults(self):
        with mock.patch.dict(hev.os.environ, {}, clear=True):
            defaults = hev.parser().parse_args(["run"])
        self.assertEqual(hev.bindings_from_args(defaults), hev.DEFAULT_BINDINGS)
        with mock.patch.dict(hev.os.environ, {
                "FRAME_HEV_SINGLE_ACTION": "announce",
                "FRAME_HEV_DOUBLE_ACTION": "sleep",
                "FRAME_HEV_LONG_ACTION": "none"}):
            configured = hev.parser().parse_args(["run"])
        self.assertEqual(hev.bindings_from_args(configured), {
            "single": "announce", "double": "sleep", "long": "none"})

    def test_invalid_environment_action_exits_before_starting_runtime(self):
        with (mock.patch.dict(hev.os.environ, {"FRAME_HEV_SINGLE_ACTION": "bogus"}),
              mock.patch.object(hev, "run") as run,
              mock.patch("sys.stderr", new_callable=io.StringIO)):
            with self.assertRaises(SystemExit):
                hev.main(["run"])
        run.assert_not_called()

    def test_startup_failure_closes_pipe_and_subscription_before_grab(self):
        for subscription_fails in (True, False):
            with self.subTest(subscription_fails=subscription_fails), tempfile.TemporaryDirectory() as temporary:
                args = SimpleNamespace(button="power", dry_run=True, device=None, device_name=None,
                                       lock_file=Path(temporary)/"runtime.lock",
                                       thresholds=(), threshold_poll=120)
                monitor = mock.Mock()
                with (mock.patch.object(hev.Path, "home", return_value=Path(temporary)),
                      mock.patch.object(hev, "resolve_device", return_value={"path":"fake", "name":"test"}),
                      mock.patch.object(hev.os, "pipe", return_value=(97,98)),
                      mock.patch.object(hev.os, "set_blocking"),
                      mock.patch.object(hev.os, "close") as close,
                      mock.patch.object(hev.os, "open", side_effect=OSError("device gone")) as open_input,
                      mock.patch.object(hev, "SleepMonitor", return_value=monitor,
                                        side_effect=RuntimeError("bus failed") if subscription_fails else None)):
                    with self.assertRaises((OSError,RuntimeError)):
                        hev.run(args)
                    self.assertEqual(close.call_args_list, [mock.call(97),mock.call(98)])
                    if subscription_fails:
                        open_input.assert_not_called()
                    else:
                        monitor.close.assert_called_once()

    def runner(self):
        with mock.patch.object(hev.threading, "Thread"):
            return hev.ActionRunner(SimpleNamespace(button="power", dry_run=False, steam=Path("/steam")))

    def test_close_unblocks_idle_workers(self):
        runner = hev.ActionRunner(SimpleNamespace(button="power", dry_run=False))
        runner.close()
        self.assertFalse(any(thread.is_alive() for thread in runner.threads))

    def test_steam_failure_wakes_input_loop(self):
        runner = self.runner()
        runner.wake = mock.Mock()
        runner.steam.put(("single", "sleep", 0))
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, True]),
              mock.patch.object(hev, "stale_action", return_value=False),
              mock.patch.object(hev, "preparing_for_sleep", return_value=False),
              mock.patch.object(runner, "execute", side_effect=RuntimeError("Steam failed"))):
            with self.assertLogs("frame-hev", level="ERROR"):
                runner.work(runner.steam)
        self.assertEqual(str(runner.errors.get_nowait()), "Steam failed")
        runner.wake.assert_called_once()

    def test_queued_sleep_before_suspend_is_ignored_and_fresh_power_dispatches(self):
        runner = self.runner()
        with mock.patch.object(hev, "suspend_offset", side_effect=[0, 10]):
            runner.submit("double")
            runner.submit("long")
        # The worker drains two actions after a ten-second suspend.
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, False, True]),
              mock.patch.object(hev, "suspend_offset", return_value=10),
              mock.patch.object(hev, "preparing_for_sleep", return_value=False) as preparing,
              mock.patch.object(runner, "execute") as execute):
            runner.work(runner.steam)
        preparing.assert_called_once()
        execute.assert_called_once_with(["/steam", "-ifrunning", "steam://longpowerpress"], 5, 10)
        self.assertEqual(runner.steam.unfinished_tasks, 0)

    def test_suspend_during_sleep_query_discards_power_action(self):
        runner = self.runner()
        runner.steam.put(("single", "sleep", 0))
        with (mock.patch.object(runner.stop, "is_set", side_effect=[False, True]),
              mock.patch.object(hev, "suspend_offset", side_effect=[0, 10]),
              mock.patch.object(hev, "preparing_for_sleep", return_value=False),
              mock.patch.object(runner, "execute") as execute):
            runner.work(runner.steam)
        execute.assert_not_called()
        self.assertEqual(runner.steam.unfinished_tasks, 0)

    def test_final_pre_spawn_check_discards_action_after_resume(self):
        runner = self.runner()
        with (mock.patch.object(hev, "suspend_offset", return_value=10),
              mock.patch.object(hev.subprocess, "Popen") as popen):
            runner.execute(["/steam", "-ifrunning", "steam://shortpowerpress"], 5, 0)
        popen.assert_not_called()

    def test_suspend_inside_select_discards_wake_events_before_dispatch(self):
        # select begins before suspend, then returns queued wake button events.
        # The second clock check must reset the gesture before consuming them.
        with tempfile.TemporaryDirectory() as temp:
            args = SimpleNamespace(button="power", dry_run=True, device=None,
                                   device_name=None, lock_file=Path(temp) / "runtime.lock",
                                   double_tap_ms=350, long_hold_ms=1000, debounce_ms=25,
                                   resume_guard_ms=1000, thresholds=(), threshold_poll=120)
            wake_events = b"".join(hev.EVENT.pack(seconds, micros, hev.EV_KEY, hev.KEY_POWER, value)
                                   for seconds, micros, value in [(60, 0, 1), (60, 60000, 0),
                                                                  (60, 200000, 1), (60, 260000, 0)])
            with (mock.patch.object(hev.Path, "home", return_value=Path(temp)),
                  mock.patch.object(hev, "resolve_device", return_value={"path": "fake", "name": "pmic_pwrkey"}),
                  mock.patch.object(hev, "get_bits", return_value=set()),
                  mock.patch.object(hev.os, "pipe", return_value=(97, 98)),
                  mock.patch.object(hev.os, "set_blocking"),
                  mock.patch.object(hev, "SleepMonitor") as monitor_class,
                  mock.patch.object(hev.os, "open", return_value=99),
                  mock.patch.object(hev.os, "close") as close,
                  mock.patch.object(hev.os, "read", return_value=wake_events),
                  mock.patch.object(hev.fcntl, "ioctl"),
                  mock.patch.object(hev.fcntl, "flock"),
                  mock.patch.object(hev.time, "CLOCK_BOOTTIME", 7, create=True),
                  mock.patch.object(hev.time, "monotonic", side_effect=[1, 1, 60, 60]),
                  mock.patch.object(hev.time, "clock_gettime", side_effect=[1, 1, 90, 90]),
                  mock.patch.object(hev.select, "select", side_effect=[([99], [], []), KeyboardInterrupt]) as select_wait,
                  mock.patch.object(hev.signal, "signal"),
                  mock.patch.object(hev, "notify_ready"),
                  mock.patch.object(hev, "ActionRunner") as runner_class):
                runner = runner_class.return_value
                runner.errors.empty.return_value = True
                monitor = monitor_class.return_value
                monitor.process.return_value = []
                monitor.wait_state.return_value = (96, hev.select.POLLIN, None)
                with self.assertRaises(KeyboardInterrupt):
                    hev.run(args)
                runner.submit.assert_not_called()
                self.assertEqual(select_wait.call_args_list[0].args, ([99, 97, 96], [], [], None))
                self.assertEqual(close.call_args_list, [mock.call(99), mock.call(97), mock.call(98)])
                runner.close.assert_called_once()
                monitor.close.assert_called_once()


class SessionTests(unittest.TestCase):
    def test_stale_runtime_directory_is_repaired(self):
        """A menu launch can carry XDG_RUNTIME_DIR with no bus socket."""
        with tempfile.TemporaryDirectory() as temporary:
            fallback = Path(temporary) / "runtime"
            fallback.mkdir()
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(str(fallback / "bus"))
                with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": temporary,
                                                  "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent"},
                                     clear=False):
                    self.assertTrue(hev.session_environment(fallback=fallback))
                    self.assertEqual(os.environ["XDG_RUNTIME_DIR"], str(fallback))
                    self.assertEqual(os.environ["DBUS_SESSION_BUS_ADDRESS"],
                                     f"unix:path={fallback / 'bus'}")
            finally:
                server.close()

    def test_missing_bus_is_reported_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": temporary}, clear=False):
                self.assertFalse(hev.session_environment(fallback=Path(temporary) / "absent"))


class ThresholdTests(unittest.TestCase):
    def test_config_parsing_normalises_and_disables(self):
        self.assertEqual(hev.parse_thresholds("20,10,5"), (20, 10, 5))
        self.assertEqual(hev.parse_thresholds(" 5, 20  10 "), (20, 10, 5))
        self.assertEqual(hev.parse_thresholds("20,20"), (20,))
        self.assertEqual(hev.parse_thresholds("off"), ())
        self.assertEqual(hev.parse_thresholds(""), ())
        for bad in ("0", "100", "-5", "twenty", "20,,x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hev.parse_thresholds(bad)

    def test_beep_threshold_parsing_and_announcement_selection(self):
        self.assertEqual(hev.parse_beep_threshold("20"), 20)
        self.assertEqual(hev.parse_beep_threshold(" 5 "), 5)
        self.assertEqual(hev.parse_beep_threshold(35), 35)
        for disabled in ("", "off", "none", "disabled", None):
            self.assertIsNone(hev.parse_beep_threshold(disabled))
        for bad in ("0", "100", "-1", "twenty", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hev.parse_beep_threshold(bad)
        self.assertTrue(hev.parse_beeps("on"))
        self.assertFalse(hev.parse_beeps("off"))
        with self.assertRaises(ValueError):
            hev.parse_beeps("sometimes")
        self.assertEqual(hev.announcement_beeps(20, 20), 3)
        self.assertEqual(hev.announcement_beeps(0, 20), 3)
        self.assertEqual(hev.announcement_beeps(21, 20), 1)
        self.assertEqual(hev.announcement_beeps(100, 20), 2)
        self.assertEqual(hev.announcement_beeps(10, None), 0)
        self.assertEqual(hev.announcement_beeps(20, 20, False), 0)
        self.assertEqual(hev.announcement_beeps(100, 20, False), 0)
        self.assertEqual(hev.announcement_beeps(20, 20, charging=True), 1)
        self.assertEqual(hev.announcement_beeps(0, 20, charging=True), 1)
        self.assertEqual(hev.announcement_beeps(100, 20, charging=True), 2)
        with self.assertRaises(ValueError):
            hev.announcement_beeps(101, 20)

    def test_announce_command_applies_beep_settings_and_reports_them(self):
        with (mock.patch.dict(os.environ, {}, clear=True),
              mock.patch.object(hev, "read_charging", return_value=False)):
            args = hev.parser().parse_args(["announce"])
            self.assertEqual(args.beep_threshold, 20)
            self.assertTrue(args.beeps)
            output = io.StringIO()
            with mock.patch("sys.stdout", output):
                self.assertEqual(hev.main(["announce", "--dry-run", "--percent", "20"]), 0)
            self.assertEqual(json.loads(output.getvalue()),
                             {"percent": 20, "phrase": hev.phrase(20), "beeps": 3})
        with (mock.patch.dict(os.environ, {"FRAME_HEV_BEEP_THRESHOLD": "15"}, clear=True),
              mock.patch.object(hev, "read_charging", return_value=False),
              mock.patch.object(hev, "compose_wave", return_value=Path("/phrase.wav")) as compose,
              mock.patch.object(hev.subprocess, "run") as run):
            self.assertEqual(hev.main(["announce", "--percent", "16"]), 0)
            compose.assert_called_once_with(hev.DEFAULT_ASSETS, 16, beeps=1)
            run.assert_called_once_with(["pw-play", "--volume=0.65", "/phrase.wav"],
                                        check=True, timeout=30)
        with (mock.patch.dict(os.environ, {"FRAME_HEV_BEEP_THRESHOLD": "off"}, clear=True),
              mock.patch.object(hev, "read_charging", return_value=False),
              mock.patch.object(hev, "compose_wave", return_value=Path("/phrase.wav")) as compose,
              mock.patch.object(hev.subprocess, "run")):
            self.assertEqual(hev.main(["announce", "--percent", "5"]), 0)
            compose.assert_called_once_with(hev.DEFAULT_ASSETS, 5, beeps=0)
        with (mock.patch.dict(os.environ, {"FRAME_HEV_BEEPS": "off"}, clear=True),
              mock.patch.object(hev, "read_charging", return_value=False),
              mock.patch.object(hev, "compose_wave", return_value=Path("/phrase.wav")) as compose,
              mock.patch.object(hev.subprocess, "run")):
            self.assertEqual(hev.main(["announce", "--percent", "20"]), 0)
            compose.assert_called_once_with(hev.DEFAULT_ASSETS, 20, beeps=0)
        with (mock.patch.dict(os.environ, {}, clear=True),
              mock.patch.object(hev, "read_charging", return_value=True),
              mock.patch.object(hev, "compose_wave", return_value=Path("/phrase.wav")) as compose,
              mock.patch.object(hev.subprocess, "run")):
            self.assertEqual(hev.main(["announce", "--percent", "20"]), 0)
            compose.assert_called_once_with(hev.DEFAULT_ASSETS, 20, beeps=1)
        with (mock.patch.dict(os.environ, {}, clear=True),
              mock.patch.object(hev, "read_charging", return_value=False),
              mock.patch.object(hev, "compose_wave", return_value=Path("/phrase.wav")) as compose,
              mock.patch.object(hev.subprocess, "run")):
            self.assertEqual(hev.main(["announce", "--beeps", "off", "--percent", "100"]), 0)
            compose.assert_called_once_with(hev.DEFAULT_ASSETS, 100, beeps=0)

    def test_levels_stay_silent_until_crossed_and_fire_once(self):
        watcher = hev.ThresholdWatcher((20, 10, 5))
        self.assertIsNone(watcher.update(25))
        self.assertEqual(watcher.armed, {20, 10, 5})
        self.assertEqual(watcher.update(20), 20)
        self.assertIsNone(watcher.update(19))
        self.assertIsNone(watcher.update(19))
        self.assertEqual(watcher.update(10), 10)
        self.assertEqual(watcher.update(5), 5)
        self.assertIsNone(watcher.update(4))
        self.assertIsNone(watcher.update(0))

    def test_restart_on_a_low_battery_stays_quiet(self):
        watcher = hev.ThresholdWatcher((20, 10, 5))
        self.assertIsNone(watcher.update(8))
        self.assertEqual(watcher.armed, {5})
        self.assertEqual(watcher.update(5), 5)

    def test_charging_crossings_are_silent_and_a_recharge_rearms(self):
        watcher = hev.ThresholdWatcher((20,))
        self.assertIsNone(watcher.update(25))
        self.assertIsNone(watcher.update(20, charging=True))
        self.assertIsNone(watcher.update(21))
        self.assertIsNone(watcher.update(22))
        self.assertEqual(watcher.update(20), 20)

    def test_a_level_crossed_while_charging_still_fires_after_unplugging(self):
        watcher = hev.ThresholdWatcher((20,))
        watcher.update(25)
        self.assertIsNone(watcher.update(19, charging=True))
        self.assertEqual(watcher.armed, {20})
        self.assertEqual(watcher.update(19), 20)

    def test_one_poll_that_passes_several_levels_announces_the_lowest(self):
        watcher = hev.ThresholdWatcher((20, 10, 5))
        watcher.update(25)
        self.assertEqual(watcher.update(4), 5)
        self.assertEqual(watcher.armed, set())

    def test_hysteresis_blocks_a_drifting_reading_from_repeating(self):
        watcher = hev.ThresholdWatcher((20,))
        watcher.update(21)
        self.assertEqual(watcher.update(20), 20)
        self.assertIsNone(watcher.update(21))
        self.assertIsNone(watcher.update(20))

    def test_a_coarse_poll_still_fires_a_single_crossed_level(self):
        """At 1% per minute, a 120 s poll can land on 24 after 26; it still fires 25."""
        watcher = hev.ThresholdWatcher((25,))
        watcher.update(28)
        self.assertEqual(watcher.update(24), 25)

    def test_starting_exactly_at_a_level_announces_the_next_drop(self):
        watcher = hev.ThresholdWatcher((50,))
        self.assertIsNone(watcher.update(50))
        self.assertEqual(watcher.update(49), 50)

    def test_starting_below_a_level_stays_quiet_until_charged_above_it(self):
        watcher = hev.ThresholdWatcher((50,))
        watcher.update(48)
        self.assertIsNone(watcher.update(47))
        watcher.update(52)
        self.assertEqual(watcher.update(50), 50)

    def test_charging_status_reads_the_same_battery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "power_supply"
            battery = root / "max1720x_bat_7-36"
            battery.mkdir(parents=True)
            (battery / "type").write_text("Battery\n")
            (battery / "capacity").write_text("50\n")
            (battery / "status").write_text("Charging\n")
            self.assertIs(hev.read_charging(root), True)
            (battery / "status").write_text("Discharging\n")
            self.assertIs(hev.read_charging(root), False)
            (battery / "status").write_text("Unknown\n")
            self.assertIsNone(hev.read_charging(root))
            (battery / "status").unlink()
            self.assertIsNone(hev.read_charging(root))
        self.assertIsNone(hev.read_charging(Path("/nonexistent/power_supply")))

    def test_settings_validation_matches_what_the_service_accepts(self):
        good = ("FRAME_HEV_BUTTON=power\nFRAME_HEV_VOLUME=0.65\n"
                "FRAME_HEV_DOUBLE_TAP_MS=350\nFRAME_HEV_THRESHOLDS=20,10,5\n"
                "FRAME_HEV_THRESHOLD_POLL=120\nFRAME_HEV_BEEPS=on\n"
                "FRAME_HEV_BEEP_THRESHOLD=20\n")
        self.assertIsNone(hev.settings_problem(good))
        self.assertIsNone(hev.settings_problem("# nothing but a comment\n"))
        self.assertIsNone(hev.settings_problem("FRAME_HEV_BATTERY_SOURCE=lowest\n"))
        self.assertIsNone(hev.settings_problem("FRAME_HEV_BEEPS=off\n"))
        self.assertIsNone(hev.settings_problem("FRAME_HEV_BEEP_THRESHOLD=off\n"))
        for bad, expected in (("FRAME_HEV_THRESHOLDS=100\n", "1-99"),
                              ("FRAME_HEV_BEEPS=sometimes\n", "on or off"),
                              ("FRAME_HEV_BEEP_THRESHOLD=0\n", "1-99"),
                              ("FRAME_HEV_BEEP_THRESHOLD=often\n", "whole percentage"),
                              ("FRAME_HEV_VOLUME=1.5\n", "FRAME_HEV_VOLUME"),
                              ("FRAME_HEV_THRESHOLD_POLL=2\n", "at least 5"),
                              ("FRAME_HEV_BUTTON=volume\n", "power or aux"),
                              ("FRAME_HEV_BATTERY_SOURCE=upower\n", "kernel, steamvr, auto, or lowest")):
            with self.subTest(bad=bad):
                self.assertIn(expected, hev.settings_problem(bad))

    def test_settings_rendering_preserves_comments_and_other_keys(self):
        original = ("# keep me\nFRAME_HEV_VOLUME=0.65\nFRAME_HEV_THRESHOLDS=20,10,5\n"
                    "FRAME_HEV_UPDATE_REPO=someone/else\n")
        rendered = hev.render_settings(original, {"FRAME_HEV_THRESHOLDS": "25,15",
                                                  "FRAME_HEV_THRESHOLD_POLL": "300"})
        self.assertIn("# keep me", rendered)
        self.assertIn("FRAME_HEV_VOLUME=0.65", rendered)
        self.assertIn("FRAME_HEV_UPDATE_REPO=someone/else", rendered)
        self.assertEqual(rendered.count("FRAME_HEV_THRESHOLDS="), 1)
        self.assertIn("FRAME_HEV_THRESHOLDS=25,15", rendered)
        self.assertIn("FRAME_HEV_THRESHOLD_POLL=300", rendered)
        self.assertIsNone(hev.settings_problem(rendered))

    def test_monitor_announces_each_level_once_and_stops(self):
        readings = [50, 20, 19, 19, 10, 5]
        submitted = []

        def reader():
            return "test", readings.pop(0) if readings else 5

        monitor = hev.ThresholdMonitor(hev.ThresholdWatcher((20, 10, 5)), submitted.append, 0.01,
                                       reader=reader, charging=lambda: False)
        monitor.start()
        deadline = time.monotonic() + 5
        while len(submitted) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        monitor.close()
        self.assertEqual(submitted, ["announce", "announce", "announce"])
        self.assertFalse(monitor.is_alive())

    def test_monitor_survives_a_failed_poll(self):
        calls = []

        def reader():
            calls.append(None)
            if len(calls) == 1:
                raise RuntimeError("SteamVR unavailable")
            return "kernel", 50

        monitor = hev.ThresholdMonitor(hev.ThresholdWatcher((20,)), lambda _action: None, 0.01,
                                       reader=reader, charging=lambda: None)
        monitor.start()
        deadline = time.monotonic() + 5
        while len(calls) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        monitor.close()
        self.assertTrue(monitor.watcher.primed)


if __name__ == "__main__":
    unittest.main()
