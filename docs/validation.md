# Validation record

Tested on a Steam Frame on October 3, 2026.
SteamOS 0.4.3, variant `vr`, build `20260930.6234839`, aarch64 Linux 6.18.

- All 34 downloaded WAV files matched recorded SHA-256, size, frame count,
  and PCM format. The runtime uses 32 clips; fuzz and power-restored are available
  for future variations.
- All 21 unit tests ran on both the development Mac and Frame, covering exact phrase
  assembly at every integer from 0 through 100, PCM/cache integrity, battery
  selection, button timing, repeat/bounce handling, aux isolation, and wake-event
  rejection when suspend occurs inside `select()`.
- Three of those regression tests cover stale queued actions after
  suspend, sleep during the logind query, and the final check before a subprocess
  starts. These prevent a pre-suspend queued action from immediately sleeping the
  Frame again after wake.
- `tools/smoke_input.py` ran on the Frame with a virtual power button: double tap
  announced, single tap selected the short action, and hold selected the long
  action. A second input reader received no grabbed events and resumed receiving
  them after the process stopped. All power actions were dry-run for this test.
- `systemd-analyze --user verify` accepted the user service. The daemon reached
  readiness after grabbing `pmic_pwrkey` and the installer enabled startup under
  `graphical-session.target`.
- A manual current-battery announcement completed through `pw-play` at 80%.
  The running service also logged a physical double-tap announcement at 80%.
- **User confirmed: “Double tap speaks; sleep/wake works.”**
- Live logs confirmed the forwarded single press and wake-event guard after
  resume. The final resume-queue fix was deployed, all 21 tests and the virtual
  input smoke check passed again on the Frame, and deployed/source SHA-256 hashes
  matched. Both HEV and native power services were active afterward; HEV startup
  registration was enabled.
- The UI helper's live target listing, rendered DOM inspection, and PNG screenshot
  succeeded through an SSH tunnel. Eight local DOM-selection cases passed,
  including ambiguity, hidden/disabled controls, covered controls, and case
  sensitivity. Actual remote clicking was not exercised.

Not yet physically checked: long-hold menu with the custom daemon, aux fallback,
cold-boot startup, or behavior across a SteamOS update. Native single/long action
selection is tested; these remaining device checks should not be inferred from
the automated results. There is no change to boot firmware or the native power
button service.

## Public package validation

- The release contains source, installers, license, and documentation. Original
  WAV files, machine-specific agent instructions, settings, and Git history are
  excluded through an explicit release file list. ZIP and tar.gz builds are
  reproducible from identical source bytes and ship with SHA-256 checksums.
- The macOS/Linux root installer was exercised from the extracted release
  archive against the real Frame over SSH. It transferred an audio-free package,
  reused 34 verified clips from the existing installation, and successfully
  enabled the updated user service.
- The automated suite has 36 tests: 21 runtime tests, 10 downloader tests, and
  5 installer transaction tests with multiple failure/state combinations.
  Downloader tests cover four concurrent requests, offline/cache imports, and
  preservation of existing files after corrupt downloads. Installer tests cover
  preserved settings, failures before replacement, and rollback of app files
  and service state after startup failure.
- Bash syntax and one-connection transport were checked. Source-directory
  arguments containing quotes, command substitution syntax, and newlines were
  preserved literally. Windows uses a file transfer rather than a binary
  PowerShell pipeline; its remote argument-decoding protocol was checked, but
  the PowerShell script has not been executed on Windows.

## Installer troubleshooting changes (v0.1.1)

- All 44 Python tests pass on the development Mac, including eight new
  preflight tests for inherited desktop-session variables, absent session bus,
  service-manager errors, missing/masked native units, inactive/failed state,
  and incomplete status output. Existing staging and rollback tests still pass.
- Bash syntax and `git diff --check` pass. These installer checks only read
  native service state; the systemd unit and native service requirement are unchanged.
- Windows changes add an early ISE/redirected-input check, prompt guidance, and
  noninteractive cleanup after failed uploads. They have not been executed in
  Windows; the reporting user's terminal and exact cause remain unknown.
- A read-only SSH check could not resolve `frame.local` during this validation.
  No device installation or service changes were performed. The local-terminal
  report still needs its actual service status to confirm the cause.

## FrameDrop package (v0.1.1)

Tested on the development Mac and the Frame on October 5, 2026.

- The published FrameDrop manifest format and Passthrough Shortcuts example
  were inspected. The builder generates a versioned Linux ARM64 ZIP and a
  `framedrop.install/v1` manifest containing its SHA-256 checksum.
- The native launcher compiled on the Frame with `cc -O2 -Wall -Wextra -Werror`.
  `file` and `readelf` confirmed AArch64 ELF and glibc requirements no newer than
  2.34. No compiler or other packages were installed on the Frame.
- The actual generated ZIP was uploaded to a temporary directory on the Frame,
  extracted, and launched with the working directory set to `/`. `--help` and
  a real `--no-ui` update succeeded. All 34 existing audio clips were verified
  and reused. The settings file had the same SHA-256 before and after.
- HEV and the stock `steamos-powerbuttond` service were both active afterward.
  No physical power events were generated by these checks.
- The real graphical installer was opened on the Frame. The user selected
  **Install / Update** and confirmed that setup completed successfully.
- The final 62-test suite passed on the Mac and Frame. Tests cover packaging,
  dialog decisions, errors, progress cleanup, OpenVR battery reads and failure
  isolation, and the existing runtime, downloader, session, and rollback behavior.
- The first progress window appeared enlarged and clipped in VR. It now uses
  the same 720×420 requested size as the other dialogs and a shorter two-line
  message. The user checked a live preview and confirmed: **“Yes, it looks correct.”**
- The user also reported HEV announcing several points below Steam's displayed
  battery level. Steam's visible menu and OpenVR both read 45% while the kernel
  read 41%. The runtime now reads the OpenVR HMD property in an isolated,
  time-limited subprocess, rounds the fractional value, and records the source.
  Invalid/unavailable OpenVR readings retain the kernel fallback with a warning.
- After installing that fix, `doctor` reported `source: openvr:hmd`, 37%, and
  raw kernel capacity 34%. Both services were active. The virtual-input smoke
  test again passed double/single/hold handling, exclusive delivery, and release
  on exit; all power actions were dry-run on a virtual device.
- A subsequent Steam menu read showed 36%; the real announcement selected
  “Power level is thirty six percent” and playback completed successfully.
- **Unverified at initial v0.1.1 publication:** Windows FrameDrop download/transfer and automatic
  executable selection, a fresh-device audio download through the GUI, and
  graphical uninstall on a real Frame. Tests of the launcher and manifest do
  not imply that the Windows client has been run end-to-end.

## FrameDrop redirect compatibility (v0.1.2)

Tested on October 5, 2026.

- The user tested the published README button in Windows FrameDrop 1.0.37.
  It failed with the unsupported-file-type error. Downloading the same v0.1.1
  Linux ARM64 ZIP in the browser and dropping the saved file into FrameDrop
  succeeded, confirming manual transfer and launch-target detection.
- The official 1.0.37 installer was unpacked for static inspection, without
  running or installing FrameDrop on the development Mac. Its downloader names
  files from the final redirect URL and its ZIP detector requires `.zip`.
  The public release URL returned a valid, checksum-matching ZIP but redirected
  to an extensionless identifier on `release-assets.githubusercontent.com`.
  The response's correct `Content-Disposition` filename is ignored by this
  FrameDrop version.
- The revised manifest targets a standalone AArch64 ELF containing the setup
  source as an appended Python ZIP application. The manual ZIP contains that
  same executable. FrameDrop's file detector identifies ELF by its bytes, so
  losing the suffix no longer prevents detection.
- All 64 tests pass on both the Mac and Frame. New checks exercise the embedded
  entry point after an extensionless rename, paths with spaces, forwarding of
  arguments/exit status, and keeping extracted files until the child finishes
  before removing them. Manifest checks cover the native file's checksum and
  reproducible output for all six release assets.
- The updated launcher compiled on the Frame with `cc -O2 -Wall -Wextra -Werror`.
  The complete installer was copied there as an extensionless filename, then
  launched natively from `/`. `--help` and a real `--no-ui` update both succeeded.
  The installed version was 0.1.2; all 34 verified audio clips were reused, the
  settings checksum was unchanged, and both HEV and `steamos-powerbuttond`
  remained active. No packages were installed on the Frame and no physical
  power events were generated.
- The runtime and gesture logic are unchanged in this release. PR #1 remains
  separate from this packaging fix.
- The user subsequently confirmed that the published v0.1.2 button installed
  successfully in Windows FrameDrop, then displayed another offer to install.
  Inspection of `framedropvr.com/install` found two unconditional protocol
  requests: a hidden iframe and a top-level navigation. A JavaScript harness
  executing that page's launch script with instrumented browser interfaces
  recorded two identical requests. The replacement `docs/install.html` recorded
  one request to the same manifest. It is served through this repository's
  GitHub Pages deployment, with an explicit manual retry link.
- GitHub Pages deployed the replacement page successfully. Its public HTML
  matched the committed source, and the same JavaScript harness recorded one
  request from the downloaded live page. The user then tested it in Windows
  and confirmed: **“Yes, just one installation offer.”** The README now points
  to this page. The published v0.1.2 release assets were not replaced.
- **Still unverified:** fresh-device audio download through the GUI and
  graphical uninstall on a real Frame.

## Event-driven idle runtime (PR #1 adaptation)

Tested on the development Mac and the Frame on October 5, 2026, SteamOS 0.4.3,
build `20260930.6234839`, aarch64 Linux 6.18. No packages or kernel settings
were changed. HEV had been uninstalled when this session began; baseline and
candidate runs were staged separately under a temporary directory.

- The optimization adds gesture deadlines, blocking worker queues, and a wake
  pipe for signals and Steam dispatch errors. A logind sleep/resume subscription
  fixes the delayed resume guard in aux mode. Mac tests use portable pipe mocks.
- All 76 tests passed on the Mac and Frame. New coverage includes exact gesture
  deadlines, aux resume without input, worker shutdown and error notification,
  priority of shutdown/errors over simultaneous input, ctypes bus callbacks,
  malformed signals/disconnects, and resource cleanup before grabbing power.
- The virtual-input smoke test passed double/single/hold, exclusive input
  delivery, and restored delivery to a second reader after shutdown. All power
  actions were dry-run; no real power events were generated.
- The private-bus aux resume check passed using real libsystemd/ctypes signal
  delivery. It reset a pending gesture on sleep, ignored gestures during the
  resume guard, announced a fresh double tap after the guard, and shut down
  from idle. It did not suspend the headset.
- The transactional installer downloaded and verified all 34 original clips
  and installed the candidate. HEV was active and enabled, and the stock
  `steamos-powerbuttond` remained active. Installed and local runtime hashes
  matched. `doctor` succeeded with OpenVR at 37% and raw kernel capacity 34%.
- A real command-line announcement completed through `pw-play`. The user
  confirmed physical announcements, single-press sleep, wake, and announcements
  after the resume guard: **“Everything works.”** Live logs recorded two real
  sleep/resume cycles, logind signals, the independent clock guard, and fresh
  announcements after waking. Both services remained active afterward.

Idle measurements used `tools/measure_idle.py` with a virtual power device,
dry-run actions, a separate lock, and one second of startup settling. Each
60-second window sums CPU runtime and context switches across all three
daemon threads. CPU percent below is relative to one core.

| Metric | Before | After |
| --- | ---: | ---: |
| Elapsed seconds | 60.000073425 | 60.000078115 |
| CPU seconds | 0.059377231 | 0 |
| CPU percent of one core | 0.098961931% | 0% observed |
| Voluntary context switches | 2,018 | 0 |
| Involuntary context switches | 77 | 0 |
| Threads | 3 | 3 |

Baseline runtime SHA-256:
`a117e3f1254e13b279a4ace8d23e3b468e7a632523effb059a522c0b5e926fcf`.
Candidate and installed runtime SHA-256:
`e4da99190b3e00dd2a3f9f81ac96a4debfc6c68d1392028c65f215b8ffd2049f`.

These are process measurements from one controlled window per version,
not measurements of headset-wide CPU use, physical CPU wakeups, or battery
runtime. Physical power-mode sleep/wake was user-confirmed. Aux resume remains
verified through virtual input and private-bus signals, rather than a physical
aux test. The published v0.1.2 assets were not replaced.

## Custom gesture bindings

Validated on the development Deck and the Frame on December 15, 2026.

- All 88 Python tests pass on both hosts. New coverage includes gesture-to-action
  mapping, custom action validation, environment-file merging, permission and
  comment preservation, and installer rollback after a failed startup.
- `tools/smoke_input.py` passed on the Frame with the fork defaults: single tap
  announced, double tap selected sleep, and hold selected the power menu. Actions
  were dry-run on a virtual device.
- A second virtual-input run used explicit
  `--single-action sleep --double-action announce --long-action power-menu`
  overrides and recorded the reversed mapping exactly once, with no physical
  power events.
- `bash -n install.sh`, `py_compile`, and `git diff --check` pass. Windows
  PowerShell argument forwarding was reviewed but not executed on Windows.
- Not yet checked: a real Frame install/update with action flags, and physical
  power-button presses using custom bindings. The release version was not bumped
  and no package was published.

## Battery thresholds and panel (v0.2.0)

Tested on the Frame on November 2, 2026, SteamOS 0.4.3, aarch64.

- All 111 tests pass. New coverage: threshold parsing, arming on the first
  reading, one announcement per level per discharge, re-arming two points
  above a level, charging crossings that stay armed, a poll that passes
  several levels, the monitor's failure handling, kernel/SteamVR/lowest gauge
  selection, settings validation and in-place rendering, the updater's version,
  checksum, extraction, and JSON paths, and the uninstaller's full surface.
- The installed service armed at the live reading and logged
  `thresholds armed at percent=... levels=20,10,5`. At 20% it logged
  `threshold=20 percent=17 source=kernel action=announce` followed by
  `power_level_is seventeen percent`; the poll caught the level at 17 because
  the battery was draining quickly. A manual announcement and a physical
  double tap were user-confirmed. The 20% sound itself was not heard, while
  SteamVR was re-initialising its audio device.
- SteamVR's HMD percentage read 50-54% while UPower and the kernel read 46-49%
  in the same checks. Thresholds therefore follow the kernel gauge by default;
  `steamvr` matches Steam's display and `lowest` reads both.
- Idle measurement with `tools/measure_idle.py --seconds 60` on a virtual
  button: 0 CPU seconds, 0% of one core, 0 context switches, 4 threads. The
  fourth thread is the threshold poller; with the kernel gauge it wakes only
  every 120 seconds. `steamvr` and `lowest` add one OpenVR probe child per poll.
- The panel was checked headlessly: battery and source labels, service switch
  stop and start, the settings dialog and its save against a temporary
  settings file, and the update check (installed 0.2.0 against upstream 0.1.2).
- Not verified: a threshold announcement heard end to end; the FrameDrop
  package for this fork (needs a Windows PC); graphical uninstall on a live
  desktop.

### Polling cost

Measured on the Frame on November 2, 2026 with the installed code:

- A kernel read is a sysfs scan: 0.9 ms of CPU per poll. At the 120 s default
  that is under 0.001% of one core; at 30 s it is under 0.003%.
- A SteamVR probe is a short-lived Python process: 115 ms CPU and 139 ms wall
  on average. `auto`, `steamvr`, and `lowest` spawn one per threshold poll.
  At 120 s that is 3.5 CPU-seconds per hour (0.1% of one core); at 30 s it is
  13.8 CPU-seconds per hour (0.38%). The kernel default never spawns it.
- The panel reads both gauges in one pass, so a 30 s refresh costs one probe
  while the window is open, not two.
- The threshold thread adds one wakeup per interval and no measurable CPU when
  polling the kernel: `tools/measure_idle.py --seconds 60` reports 0 CPU
  seconds and 0 context switches with four threads.

The 50% level fired at exactly 50% at 16:57:19 on November 2, `source=kernel`,
five minutes after a restart at 56% armed it.

With the interval at 120 s, the 50% level fired at 49% at 17:55:37 on November
2, after arming at 53%. The poll landed one point below the level and still
announced it.

The 20% level first fired at 18% at 06:09:24 on December 15, 2026 with the
default 120 s poll: `threshold=20 percent=18 source=kernel action=announce`
announced `power_level_is eighteen percent`. This is expected for poll-based
thresholds: the configured level is the trigger, while the spoken number is the
current reading on the first check at or below it.

## Combined gesture bindings and fork features

Validated on the Deck and the Frame on December 15, 2026.

- Merged the `variablefate` fork's 0.2.0 features — automatic thresholds, the
  status panel, update checks, uninstaller, and release packaging — with the
  customizable gesture bindings.
- All 135 Python tests pass on both hosts. Installer coverage includes action
  merging and rollback alongside the panel, menu, updater, and uninstall paths.
- `tools/smoke_input.py` passed on the Frame with the fork defaults: single tap
  announced, double tap selected sleep, and hold selected the power menu. The
  private-bus aux resume smoke test also passed.
- Automatic threshold announcements dispatch the `announce` action directly,
  so they do not depend on, or get remapped by, the configured power gestures.
- Source and FrameDrop release builds include the panel, updater, desktop entry,
  and icon. The FrameDrop manifest points at this fork's releases by default.
- Not yet checked: a live Frame install or update of the combined branch,
  physical power-button presses with custom bindings, and a published release.

## Configurable charging-station sound

Validated on the Deck and Frame on December 15, 2026.

- All 163 Python tests pass on both hosts. New coverage includes line-power
  `online` detection at 100% (`Full`), battery-status fallback, false-to-true
  plug transitions without a startup sound, true-to-false unplug transitions,
  full-charge arming after a below-100% reading, latching across repeated
  99/100 gauge fluctuations until disconnect, coalesced UPower changes, a
  failed UPower subscription falling back to polling, raw streamed generation
  for 8-bit and 16-bit PCM, mixing the charger start cue under a hum fade-in,
  delaying the hum until the cue is nearly finished, total-loop timing,
  immediate fade-out when the fade covers the loop, matching PCM formats,
  fade disable, no generated charger files, bounded effect submission,
  cancellation when the charger disconnects, the full-charge phrase, the
  unplug cue, dry-run behavior, and the dedicated streaming/event workers.
  The persistent-session additions cover idle priming, the same-stream off
  cue with playback gain, real-time paced writes, unbuffered pipe cleanup,
  rapid replug, and skipping a queued plug after power is lost again.
- A clean fetch downloaded and verified all 37 clips, including the charger
  loop, start cue, and charger-off cue. The real `items/suitcharge1.wav` asset
  is 22,974 bytes, 22,731 frames, unsigned 8-bit mono 11025 Hz, SHA-256
  `90e3f34e5ac1bf0fbff37eed4ada54aaa7f694bbe97af7e2951369b876ca3d0f`.
  The real `items/suitchargeok1.wav` start cue is 16,412 bytes, 16,285 frames,
  the same PCM format, SHA-256
  `00baad51adaa3f5d6664e85ae5442221db6818bfd85124c164324d22f6723ab2`.
  The charger-off cue is 6,724 bytes, 6,597 frames (0.60 s), the same PCM
  format, SHA-256
  `1a9c2476160f1eb86a89a120210a68a2c399a6053a03cc24abfdcb78b4440b61`.
  With the 5000 ms loop and 5000 ms fade defaults, the streamed sequence is
  68,654 frames (6.227 s): the 16,285-frame start cue stays at full volume, the
  hum starts 2,756 frames before the cue ends and fades in under its tail, and
  the fade-out begins at the end of the fade-in and runs for 52,369 frames.
  The final sample is the 8-bit silence value (128). A 0 ms fade keeps the hum
  at full volume through the loop end.
- A raw `pw-play --raw --format=u8 --rate=11025 --channels=1 --volume=0 -`
  run on the Frame consumed the full 68,654-byte generated stream and exited
  0. This verifies the streaming command and format before the audible replay.
- The unplug cue is written into the already-open charger stream instead of
  stopping one player and starting another. While the off cue is enabled, a
  service started while already plugged in opens the same stream and leaves it
  idle, so the first unplug does not pay a new player's connection cost. The
  cue is boosted 1.8x at playback because the original clip's first ~200 ms is
  much quieter than the hum. The charger loop and off cue must share a PCM
  format; startup and `doctor` both check that. The full-charge sound assembles
  the existing `power_level_is`, `onehundred`, and `percent` voice clips and
  fires once per connected session, only after the battery has been observed
  below 100%. An already-full headset stays quiet at plug-in, and repeated
  99/100 gauge fluctuations cannot replay the phrase until the charger is
  disconnected and reconnected.
- Deployed with `bash install.sh --host frame`. The installer fetched the new
  charger-off clip (36 cached, 1 downloaded), the live settings were preserved
  (`350` ms double tap, `1500` ms hold, volume `0.65`, charger sound on with
  `5000` ms loop and fade), and `frame-hev doctor` reports `ok: true` with
  `"streamed": true`, unplug and full-charge audio enabled, and the 100% phrase
  `power_level_is onehundred percent`. The service restarted cleanly.
- The persistent-stream build was deployed at 05:37 with the live `350` ms
  double tap, `1500` ms hold, volume `0.65`, and charger settings preserved.
  `frame-hev doctor` reports `ok: true`, `"streamed": true`, all three charger
  paths enabled, and matching PCM. At volume 0 on the Frame audio stack, an
  unplug from a primed idle stream completed in 0.624 s (the 0.598 s cue plus
  about 26 ms), and an unplug one second into a hum completed in 0.786 s (the
  cue plus about 0.19 s), with no playback warnings. A rapid unplug/replug
  logged the off cue followed by a fresh plug session. The user confirmed the
  hand-off through the headset: unplugging during and after the hum now feels
  immediate, and the boosted cue is clearly audible. Physical runs at 05:43:02
  and 05:43:07 logged `external power disconnected` followed by `playing
  unplug sound`; replugs at 05:43:04 and 05:43:10 started fresh plug sessions.
  No playback warnings were logged.
- Plug detection reads line-power `online`, not battery `status=Charging`, so
  a charger connected at 100% still triggers. UPower
  `PropertiesChanged` wakes the input loop; a five-second sysfs check is the
  fallback. Starting the service while already connected does not play the
  effect.
- `python3 -m py_compile`, `git diff --check`, and `bash -n install.sh` pass.
  No package was published.
- The physical streamed plug sequence was replayed on the Frame and confirmed
  through the headset. Unplug/replug runs at 05:09 and 05:15 logged the
  charger-off cue and new plug sequences with no playback warnings. The
  full-charge event fired at 05:13:19 when the kernel gauge reached 100%
  (`Full`): the log recorded `battery reached full while connected` and
  `playing full sound`, and the user heard the 100% phrase. A second charge
  from 99% after the 05:15 replug fired the phrase again at 05:15:45, while a
  05:16 restart at 100% stayed silent as intended.
- The final build was deployed at 05:13 with the same live settings, and
  `doctor` again reports `ok: true`, the plug, start, unplug, and full-charge
  paths, and `"streamed": true`. A direct run of the installed module at
  volume 0 started the hum, called the unplug path after one second, stopped
  the hum, played the off cue, and produced no warning. The user reported the
  quick cutoff working; the cancellation path is also covered by the automated
  tests.
- On a live 100% charge, repeated 99/100 gauge wiggles replayed the full-charge
  phrase every 15–30 seconds (logs from 14:46–14:52). The transition now
  latches in `notified` until disconnect, so the phrase plays at most once per
  connected session; the 163-test suite covers the jitter and replug behavior.
  The fixed build was installed on the Frame at 14:53 with live settings
  preserved, the service active, and `doctor` reporting `ok: true`.
