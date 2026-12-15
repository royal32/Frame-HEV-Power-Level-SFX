"""Installer transactions exercised without touching services, network, or HOME."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("frame_hev_install", ROOT / "tools/install.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class PreflightTests(unittest.TestCase):
    def invoke(self, result, *, bus_exists=True, inherited=None):
        with (mock.patch.object(installer.sys, "platform", "linux"),
              mock.patch.object(installer.os, "getuid", return_value=1000),
              mock.patch.object(installer.shutil, "which", return_value="/usr/bin/tool"),
              mock.patch.object(Path, "is_socket", return_value=bus_exists),
              mock.patch.dict(os.environ, inherited or {}, clear=True),
              mock.patch.object(installer, "systemctl", return_value=result) as service):
            try:
                installer.preflight()
            finally:
                self.environment = dict(os.environ)
                self.service_calls = service.call_args_list

    def state(self, *, load="loaded", active="active", sub="running", result="success", code=0):
        return subprocess.CompletedProcess([], code, stdout=(
            f"LoadState={load}\nActiveState={active}\nSubState={sub}\nResult={result}\n"), stderr="")

    def assert_read_only(self):
        self.assertTrue(self.service_calls)
        self.assertTrue(all(call.args[0] == "show" for call in self.service_calls))

    def test_active_native_service_uses_steam_session_even_with_inherited_desktop_bus(self):
        self.invoke(self.state(), inherited={
            "XDG_RUNTIME_DIR": "/tmp/other-session",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/desktop-private-bus",
        })
        self.assertEqual(self.environment["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertEqual(self.environment["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assert_read_only()

    def test_active_native_service_without_inherited_session(self):
        self.invoke(self.state())
        self.assertEqual(self.environment["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertEqual(self.environment["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")

    def test_missing_bus_fails_before_service_query(self):
        with self.assertRaisesRegex(RuntimeError, "session bus was not found at /run/user/1000/bus"):
            self.invoke(self.state(), bus_exists=False)
        self.assertEqual(self.service_calls, [])

    def test_service_manager_error_preserves_diagnostic_instead_of_claiming_sleep(self):
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="Failed to connect to bus: Permission denied\n")
        with self.assertRaisesRegex(RuntimeError, "Failed to connect to bus: Permission denied") as error:
            self.invoke(result)
        self.assertNotIn("Wake the Frame", str(error.exception))
        self.assert_read_only()

    def test_missing_native_unit_reports_firmware_difference(self):
        for code in (0, 1):
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, "no steamos-powerbuttond.service"):
                self.invoke(self.state(load="not-found", active="inactive", sub="dead", code=code))
            self.assert_read_only()

    def test_inactive_or_failed_service_reports_state_and_diagnostic_command(self):
        for active, sub, result in (("inactive", "dead", "success"), ("failed", "failed", "exit-code")):
            with self.subTest(active=active):
                with self.assertRaises(RuntimeError) as error:
                    self.invoke(self.state(active=active, sub=sub, result=result))
                self.assertIn(f"ActiveState={active}", str(error.exception))
                self.assertIn(f"Result={result}", str(error.exception))
                self.assertIn("status steamos-powerbuttond.service steamvr.service", str(error.exception))
                self.assert_read_only()

    def test_masked_service_is_not_accepted_even_if_still_running(self):
        with self.assertRaisesRegex(RuntimeError, "LoadState=masked"):
            self.invoke(self.state(load="masked"))
        self.assert_read_only()

    def test_empty_success_output_does_not_bypass_native_service_requirement(self):
        with self.assertRaisesRegex(RuntimeError, "ActiveState=unknown"):
            self.invoke(subprocess.CompletedProcess([], 0, stdout="", stderr=""))
        self.assert_read_only()


class EnvironmentTests(unittest.TestCase):
    def test_partial_update_preserves_comments_unrelated_settings_and_crlf(self):
        original = (b"# Keep this heading\r\n"
                    b"FRAME_HEV_VOLUME=0.23\r\n"
                    b"FRAME_HEV_SINGLE_ACTION=sleep\r\n"
                    b"FRAME_HEV_SINGLE_ACTION=sleep\r\n"
                    b"FRAME_HEV_DOUBLE_ACTION=announce\r\n")
        updated = installer.update_environment(
            original, {"single": "announce", "long": "none"})
        self.assertEqual(updated, (
            b"# Keep this heading\r\n"
            b"FRAME_HEV_VOLUME=0.23\r\n"
            b"FRAME_HEV_SINGLE_ACTION=announce\r\n"
            b"FRAME_HEV_SINGLE_ACTION=announce\r\n"
            b"FRAME_HEV_DOUBLE_ACTION=announce\r\n"
            b"FRAME_HEV_LONG_ACTION=none\n"))

    def test_appends_each_missing_key_and_leaves_other_actions_alone(self):
        original = b"FRAME_HEV_SINGLE_ACTION=announce\nFRAME_HEV_VOLUME=0.4"
        updated = installer.update_environment(original, {"double": "sleep"})
        self.assertEqual(updated, (
            b"FRAME_HEV_SINGLE_ACTION=announce\n"
            b"FRAME_HEV_VOLUME=0.4\n"
            b"FRAME_HEV_DOUBLE_ACTION=sleep\n"))

    def test_read_bindings_uses_last_assignment_and_defaults_old_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "environment"
            self.assertEqual(installer.read_bindings(path), installer.DEFAULT_BINDINGS)
            path.write_text(
                "# FRAME_HEV_SINGLE_ACTION=none\n"
                "FRAME_HEV_VOLUME=0.3\n"
                "FRAME_HEV_SINGLE_ACTION=announce\n"
                "FRAME_HEV_DOUBLE_ACTION='sleep'\n"
                "FRAME_HEV_SINGLE_ACTION=power-menu\n")
            self.assertEqual(installer.read_bindings(path), {
                "single": "power-menu", "double": "sleep", "long": "power-menu"})


class FakeHost:
    def __init__(self, *, active=False, enabled=False, stage_failure=None, startup_failure=False):
        self.active = active
        self.enabled = enabled
        self.stage_failure = stage_failure
        self.startup_failure = startup_failure
        self.service_calls = []
        self.commands = []

    def command(self, args, *, check=True, capture=False):
        self.commands.append(tuple(map(str, args)))
        script = Path(args[1]).name
        phase = "fetch" if script == "fetch_sounds.py" else "doctor"
        if self.stage_failure == phase:
            raise RuntimeError(f"simulated {phase} failure")
        if phase == "fetch":
            output = Path(args[args.index("--output") + 1]) / "fvox"
            output.mkdir(parents=True)
            (output / "one.wav").write_bytes(b"verified fixture audio")
        return subprocess.CompletedProcess(args, 0, stdout="{}", stderr="")

    def systemctl(self, *args, check=True):
        self.service_calls.append(args)
        operation = args[0]
        status = 0
        if operation == "is-active":
            status = 0 if self.active else 3
        elif operation == "is-enabled":
            status = 0 if self.enabled else 1
        elif operation == "stop":
            self.active = False
        elif operation == "enable":
            self.enabled = True
            if "--now" in args:
                if self.startup_failure:
                    # Enabling can succeed even when the accompanying start fails.
                    self.startup_failure = False
                    raise RuntimeError("simulated new service startup failure")
                self.active = True
        elif operation == "disable":
            self.enabled = False
        elif operation == "start":
            self.active = True
        if status and check:
            raise RuntimeError(f"simulated systemctl {operation} status {status}")
        return subprocess.CompletedProcess(args, status, stdout="", stderr="")


class InstallTests(unittest.TestCase):
    def paths(self, home):
        return (home / ".local/share/frame-hev", home / ".config/systemd/user/frame-hev.service",
                home / ".local/bin/frame-hev", home / ".config/frame-hev/environment")

    def invoke(self, home, host, python: "str | None" = "/usr/bin/python3", **kwargs):
        with (mock.patch.object(installer, "preflight"),
              mock.patch.object(installer, "gtk_python", return_value=python),
              mock.patch.object(installer, "command", side_effect=host.command),
              mock.patch.object(installer, "systemctl", side_effect=host.systemctl),
              contextlib.redirect_stdout(io.StringIO()),
              contextlib.redirect_stderr(io.StringIO())):
            installer.install(source=ROOT, home=home, **kwargs)

    def seed_old(self, home):
        app, unit, launcher, settings = self.paths(home)
        for path, data, mode in ((app / "frame_hev.py", b"old runtime", 0o600),
                                 (app / "VERSION", b"old-version\n", 0o644),
                                 (app / "custom.txt", b"keep old application", 0o640),
                                 (unit, b"old unit\n", 0o600),
                                 (launcher, b"old launcher\n", 0o755),
                                 (settings, b"FRAME_HEV_VOLUME=0.12\n", 0o600)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(mode)

    def snapshot(self, home):
        return {str(path.relative_to(home)): (path.read_bytes(), path.stat().st_mode & 0o777)
                for path in home.rglob("*") if path.is_file()}

    def assert_clean_stage(self, home):
        self.assertEqual(list((home / ".local/share").glob(".frame-hev-install-*")), [])

    def assert_native_untouched(self, host):
        self.assertFalse(any("steamos-powerbuttond.service" in call for call in host.service_calls))
        for call in host.service_calls:
            if call[0] not in ("daemon-reload",):
                self.assertIn(installer.UNIT, call)

    def test_fresh_install_writes_app_permissions_settings_and_enables(self):
        with tempfile.TemporaryDirectory() as temp:
            home, host = Path(temp), FakeHost()
            self.invoke(home, host)
            app, unit, launcher, settings = self.paths(home)
            self.assertEqual((app / "frame_hev.py").read_bytes(), (ROOT / "frame_hev.py").read_bytes())
            self.assertEqual((app / "assets/fvox/one.wav").read_bytes(), b"verified fixture audio")
            self.assertEqual(unit.read_bytes(), (ROOT / "systemd/frame-hev.service").read_bytes())
            self.assertEqual(launcher.read_bytes(), (ROOT / "tools/control.sh").read_bytes())
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
            self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
            self.assertEqual(settings.read_bytes(), (ROOT / "config/environment").read_bytes())
            self.assertTrue(host.active)
            self.assertTrue(host.enabled)
            self.assertIn(("enable", "--now", installer.UNIT), host.service_calls)
            self.assert_clean_stage(home)
            self.assert_native_untouched(host)

    def test_repeat_update_preserves_user_settings_and_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            home, host = Path(temp), FakeHost()
            self.invoke(home, host)
            settings = self.paths(home)[3]
            settings.write_bytes(b"FRAME_HEV_VOLUME=0.23\nFRAME_HEV_BUTTON=aux\n")
            settings.chmod(0o640)
            previous = settings.read_bytes(), settings.stat().st_mode & 0o777
            self.invoke(home, host)
            self.assertEqual((settings.read_bytes(), settings.stat().st_mode & 0o777), previous)
            self.assertTrue(host.active)
            self.assertTrue(host.enabled)
            self.assert_clean_stage(home)
            self.assert_native_untouched(host)

    def test_fresh_install_with_custom_actions_writes_effective_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            home, host = Path(temp), FakeHost()
            self.invoke(home, host, actions={"single": "sleep", "double": "announce"})
            app, unit, launcher, settings = self.paths(home)
            text = settings.read_text()
            self.assertIn("# Bind each gesture to announce, sleep, power-menu, or none.\n", text)
            self.assertIn("FRAME_HEV_SINGLE_ACTION=sleep\n", text)
            self.assertIn("FRAME_HEV_DOUBLE_ACTION=announce\n", text)
            self.assertIn("FRAME_HEV_LONG_ACTION=power-menu\n", text)
            self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
            self.assertEqual(installer.read_bindings(settings), {
                "single": "sleep", "double": "announce", "long": "power-menu"})
            self.assertTrue(host.active)
            self.assertTrue(host.enabled)
            self.assert_clean_stage(home)
            self.assert_native_untouched(host)

    def test_update_with_actions_changes_only_named_bindings_and_preserves_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            home, host = Path(temp), FakeHost()
            self.invoke(home, host)
            settings = self.paths(home)[3]
            settings.write_bytes(
                b"# my settings\n"
                b"FRAME_HEV_VOLUME=0.23\n"
                b"FRAME_HEV_SINGLE_ACTION=sleep\n"
                b"FRAME_HEV_DOUBLE_ACTION=announce\n"
                b"FRAME_HEV_BUTTON=aux\n")
            settings.chmod(0o640)
            self.invoke(home, host, actions={"single": "announce", "long": "none"})
            text = settings.read_text()
            self.assertIn("# my settings\n", text)
            self.assertIn("FRAME_HEV_VOLUME=0.23\n", text)
            self.assertIn("FRAME_HEV_SINGLE_ACTION=announce\n", text)
            self.assertIn("FRAME_HEV_DOUBLE_ACTION=announce\n", text)
            self.assertIn("FRAME_HEV_BUTTON=aux\n", text)
            self.assertIn("FRAME_HEV_LONG_ACTION=none\n", text)
            self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
            self.assertEqual(installer.read_bindings(settings), {
                "single": "announce", "double": "announce", "long": "none"})
            self.assertTrue(host.active)
            self.assertTrue(host.enabled)
            self.assert_clean_stage(home)
            self.assert_native_untouched(host)

    def test_startup_failure_restores_modified_bindings(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            self.seed_old(home)
            settings = self.paths(home)[3]
            previous = settings.read_bytes(), settings.stat().st_mode & 0o777
            host = FakeHost(active=True, enabled=True, startup_failure=True)
            with self.assertRaisesRegex(RuntimeError, "startup failure"):
                self.invoke(home, host, actions={"single": "announce"})
            self.assertEqual((settings.read_bytes(), settings.stat().st_mode & 0o777), previous)
            self.assert_clean_stage(home)
            self.assert_native_untouched(host)

    def test_invalid_action_is_rejected_before_install_starts(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            with self.assertRaisesRegex(ValueError, "unknown gesture action"):
                self.invoke(home, FakeHost(), actions={"single": "bogus"})
            self.assertEqual(self.snapshot(home), {})

    def test_fetch_or_doctor_failure_leaves_old_installation_running_unchanged(self):
        for phase in ("fetch", "doctor"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                self.seed_old(home)
                previous = self.snapshot(home)
                host = FakeHost(active=True, enabled=True, stage_failure=phase)
                with self.assertRaisesRegex(RuntimeError, phase):
                    self.invoke(home, host)
                self.assertEqual(self.snapshot(home), previous)
                self.assertTrue(host.active)
                self.assertTrue(host.enabled)
                self.assertFalse(any(call[0] == "stop" for call in host.service_calls))
                self.assert_clean_stage(home)
                self.assert_native_untouched(host)

    def test_startup_failure_restores_old_app_files_and_service_state(self):
        for active, enabled in ((True, True), (False, False), (False, True), (True, False)):
            with self.subTest(active=active, enabled=enabled), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                self.seed_old(home)
                previous = self.snapshot(home)
                host = FakeHost(active=active, enabled=enabled, startup_failure=True)
                with self.assertRaisesRegex(RuntimeError, "startup failure"):
                    self.invoke(home, host)
                self.assertEqual(self.snapshot(home), previous)
                self.assertEqual(host.active, active)
                self.assertEqual(host.enabled, enabled)
                self.assert_clean_stage(home)
                self.assert_native_untouched(host)

    def test_first_install_startup_failure_removes_new_files_and_disables(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            host = FakeHost(startup_failure=True)
            with self.assertRaisesRegex(RuntimeError, "startup failure"):
                self.invoke(home, host)
            for path in self.paths(home):
                self.assertFalse(path.exists(), str(path))
            self.assertEqual(self.snapshot(home), {})
            self.assertFalse(host.active)
            self.assertFalse(host.enabled)
            self.assert_clean_stage(home)
            self.assert_native_untouched(host)

    def test_fresh_install_adds_the_menu_panel_and_uninstall_action(self):
        with tempfile.TemporaryDirectory() as temp:
            home, host = Path(temp), FakeHost()
            self.invoke(home, host)
            desktop = home / ".local/share/applications/frame-hev.desktop"
            panel = home / ".local/bin/frame-hev-panel"
            helper = home / ".local/bin/frame-hev-uninstall"
            entry = desktop.read_text()
            self.assertIn(f'Exec="{panel}"', entry)
            self.assertIn(f'Exec="{helper}"', entry)
            self.assertIn("Actions=uninstall;", entry)
            self.assertIn("Uninstall Frame HEV…", entry)
            self.assertEqual(panel.stat().st_mode & 0o777, 0o755)
            self.assertEqual(helper.stat().st_mode & 0o777, 0o755)
            self.assertIn('"/usr/bin/python3"', panel.read_text())
            self.assertTrue((home / ".local/share/frame-hev/frame_hev_panel.py").is_file())
            self.assertTrue((home / ".local/share/frame-hev/update.py").is_file())
            self.assertTrue((home / ".local/share/icons/hicolor/scalable/apps/frame-hev.svg").is_file())

    def test_install_without_gtk_keeps_the_service_and_skips_the_menu(self):
        with tempfile.TemporaryDirectory() as temp:
            home, host = Path(temp), FakeHost()
            self.invoke(home, host, python=None)
            self.assertFalse((home / ".local/share/applications/frame-hev.desktop").exists())
            self.assertFalse((home / ".local/bin/frame-hev-panel").exists())
            self.assertTrue((home / ".local/bin/frame-hev").is_file())
            self.assertTrue(host.active)


class UninstallTests(unittest.TestCase):
    def make_home(self, home):
        paths = [
            home / ".local/share/frame-hev/frame_hev.py",
            home / ".local/share/frame-hev/frame_hev_panel.py",
            home / ".config/systemd/user/frame-hev.service",
            home / ".local/bin/frame-hev",
            home / ".local/bin/frame-hev-panel",
            home / ".local/bin/frame-hev-uninstall",
            home / ".local/share/applications/frame-hev.desktop",
            home / ".local/share/icons/hicolor/48x48/apps/frame-hev.png",
            home / ".local/share/icons/hicolor/scalable/apps/frame-hev.svg",
            home / ".config/frame-hev/environment",
            home / ".cache/frame-hev/10-abc.wav",
            home / ".cache/frame-hev-uninstall.log",
        ]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        stubs, log = home / "stubs", home / "stub.log"
        stubs.mkdir()
        for name in ("systemctl", "kbuildsycoca6", "gtk-update-icon-cache", "pgrep"):
            stub = stubs / name
            stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n')
            stub.chmod(0o755)
        return paths, stubs, log

    def run_uninstaller(self, home, stubs, *arguments):
        environment = {"HOME": str(home), "PATH": f"{stubs}:/usr/bin:/bin",
                       "XDG_CACHE_HOME": str(home / ".cache")}
        return subprocess.run(["bash", str(ROOT / "tools/uninstall.sh"), *arguments],
                              capture_output=True, text=True, env=environment)

    def test_dry_run_lists_targets_without_removing_anything(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            paths, stubs, _log = self.make_home(home)
            result = self.run_uninstaller(home, stubs, "--dry-run", "--purge")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("will be removed", result.stdout)
            self.assertIn(str(home / ".config/frame-hev"), result.stdout)
            self.assertTrue(all(path.exists() for path in paths))
            without_purge = self.run_uninstaller(home, stubs, "--dry-run")
            self.assertNotIn(str(home / ".config/frame-hev"), without_purge.stdout)

    def test_purge_removes_every_installed_surface_and_refreshes_the_menu(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            paths, stubs, log = self.make_home(home)
            result = self.run_uninstaller(home, stubs, "--purge")
            self.assertEqual(result.returncode, 0, result.stderr)
            for path in paths:
                self.assertFalse(path.exists(), str(path))
            self.assertFalse((home / ".local/share/frame-hev").exists())
            self.assertFalse((home / ".config/frame-hev").exists())
            self.assertFalse((home / ".cache/frame-hev").exists())
            calls = log.read_text()
            self.assertIn("kbuildsycoca6 --noincremental", calls)
            self.assertIn("gtk-update-icon-cache", calls)
            self.assertIn("systemctl --user stop frame-hev.service", calls)

    def test_without_purge_keeps_settings_and_cached_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            _paths, stubs, _log = self.make_home(home)
            result = self.run_uninstaller(home, stubs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((home / ".config/frame-hev/environment").is_file())
            self.assertTrue((home / ".cache/frame-hev/10-abc.wav").is_file())
            self.assertFalse((home / ".local/share/frame-hev").exists())

    def test_desktop_shortcut_is_removed_only_when_it_is_ours(self):
        for link in (True, False):
            with self.subTest(symlink=link), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                _paths, stubs, _log = self.make_home(home)
                desktop = home / "Desktop"
                desktop.mkdir()
                shortcut = desktop / "frame-hev.desktop"
                if link:
                    shortcut.symlink_to(home / ".local/share/applications/frame-hev.desktop")
                else:
                    shortcut.write_text("a shortcut the user made")
                result = self.run_uninstaller(home, stubs, "--purge")
                self.assertEqual(result.returncode, 0, result.stderr)
                if link:
                    self.assertFalse(shortcut.is_symlink())
                else:
                    self.assertTrue(shortcut.is_file())


class MainTests(unittest.TestCase):
    def test_action_flags_are_forwarded_to_install(self):
        with (mock.patch.object(installer, "install") as install,
              mock.patch.object(installer.sys, "argv", ["install.py",
                                                       "--single-action", "announce",
                                                       "--double-action", "sleep",
                                                       "--long-action", "none"])):
            self.assertEqual(installer.main(), 0)
        install.assert_called_once_with(offline=False, source_dir=None, actions={
            "single": "announce", "double": "sleep", "long": "none"})


if __name__ == "__main__":
    unittest.main()
