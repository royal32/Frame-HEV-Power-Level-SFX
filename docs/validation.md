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
- `tools/smoke_input.py` passed on the Frame with the default bindings and the
  renamed gesture logs: double tap announced, single tap selected sleep, and hold
  selected the power menu. Actions were dry-run on a virtual device.
- A second virtual-input run used
  `--single-action announce --double-action sleep --long-action power-menu` and
  recorded each custom gesture exactly once, with no physical power events.
- `bash -n install.sh`, `py_compile`, and `git diff --check` pass. Windows
  PowerShell argument forwarding was reviewed but not executed on Windows.
- Not yet checked: a real Frame install/update with action flags, and physical
  power-button presses using custom bindings. The release version was not bumped
  and no package was published.
