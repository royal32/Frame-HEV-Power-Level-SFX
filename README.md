# Steam Frame HEV battery announcements

Press your Steam Frame's power button once to hear **“Power level is … percent”**
in the original Half-Life HEV suit voice.

- **Single press while awake:** reads the exact battery percentage.
- **Double press:** puts the Frame to sleep.
- **Hold:** opens Steam's normal power menu.
- **Automatic announcements:** speaks 20%, 10%, and 5% as the battery drains.
- **Plug in:** plays the HEV charging-station start beeps, then a fading hum.

These are the defaults. You can change which gesture does what during
installation; see [Choose different power gestures](#choose-different-power-gestures).

> **Fork:** this repository combines customizable power gestures, automatic
> battery-threshold announcements, a plug-in charging-station sound, a Desktop
> Mode control panel, and update checks. The FrameDrop button below installs the
> upstream release, which does not include these extras; build fork packages
> from this repository for the complete feature set.

Runs in the background and starts with your Steam session. No root access,
additional packages, or SteamOS filesystem unlock needed.

## Install

### FrameDrop

[![Install with FrameDrop](assets/framedrop-button.svg)](https://royal32.github.io/Frame-HEV-Power-Level-SFX/install.html)

[Get FrameDrop](https://framedropvr.com/) · [Download the Linux ARM64 package](https://github.com/royal32/Frame-HEV-Power-Level-SFX/releases/download/v0.1.2/frame-hev-0.1.2-linux-arm64.zip)

1. Enable **Settings → System → Enable Developer Mode** on the Frame. Keep it
   awake and on the same Wi-Fi as your PC.
2. Pair once: on the headset choose **Settings → Developer → Pair new host**;
   in FrameDrop click **Pair**, then approve on the headset.
3. Click **Install with FrameDrop** above and confirm the installation in
   FrameDrop. You can also drop the Linux ARM64 ZIP into FrameDrop.
4. On the headset, open **Library → Non-Steam → Frame HEV** and choose
   **Install**. Wait for the success message, then close the app.

Setup downloads the original voice clips, so the Frame needs internet access
the first time. Announcements then run in the background; you do not need to
keep the library entry open. Launch it again to update or uninstall. Removing
only the Steam library entry does **not** uninstall the background service.

The button requires **HEV v0.1.2 or later**. With v0.1.1, download the Linux
ARM64 ZIP in your browser and drop the saved file into FrameDrop. FrameDrop
1.0.37 loses the ZIP extension when following GitHub's download redirect;
v0.1.2 uses a self-contained Linux installer that survives this rename. See
[package and validation details](docs/framedrop.md).

### Terminal installation

#### 1. Prepare the Frame once

On the headset, enable **Settings → System → Enable Developer Mode**, then open
**Settings → Developer → Set User Password** and choose a password. This enables
SSH access as `steamos`; use that password when the installer asks.
See [Valve's setup guide](https://partner.steamgames.com/doc/steamhardware/steamframe/setup)
and [SSH documentation](https://partner.steamgames.com/doc/steamhardware/steamframe/debugging).

Keep the Frame awake, with Steam running, and connect it to the same network as
your computer.

#### 2. Download and run

Download the release ZIP, or choose **Code → Download ZIP** on GitHub, and
**extract the whole folder**. Open a terminal in that extracted folder.

**macOS or Linux:**

```sh
bash install.sh
```

**Windows PowerShell:**

Use a PowerShell tab in **Windows Terminal**, or press **Win+R**, type
`powershell`, and press Enter to open a normal console. PowerShell ISE cannot
handle SSH's interactive keyboard prompts. Run the command from the extracted
folder without piping or redirecting its input.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Enter the Frame's password when SSH asks. Password characters do not appear as
you type. Windows may ask twice, once to upload and once to install. On the
first connection, SSH may ask you to accept the headset's host key.

The installer copies the app to the Frame, downloads and verifies the original
audio, and enables the background service. Your computer needs SSH and tar;
Windows also needs scp (part of OpenSSH Client). Python is only required on the
Frame, where SteamOS already provides it.

When it says **installed**, use your configured announce gesture (single press
by default) on the awake headset. Installation does not automatically play a
sound.

If `frame.local` cannot be found, try `frame` or the Frame's IP address:

```sh
bash install.sh --host steamos@frame
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -HostName steamos@frame
```

**Already using a terminal on the Frame?** Extract the download there and run
`bash install.sh --local`. All installer commands run as the normal Steam user,
without `sudo`.

### Choose different power gestures

The defaults are **single press announces**, **double press sleeps**, and
**hold opens the power menu**. You can bind each gesture to `announce`, `sleep`,
`power-menu`, or `none` during installation. For example, this restores the
upstream single-sleep/double-announce mapping:

```sh
bash install.sh --single-action sleep --double-action announce
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 `
  -SingleAction sleep -DoubleAction announce
```

The same flags work on later updates. Only the actions you pass are changed;
omitted actions and all other settings are preserved. The installer also writes
the bindings to `~/.config/frame-hev/environment`, so they survive updates.

A single press waits for the double-tap window (350 ms by default) before it
acts, because the service must first rule out a double press. Set an action to
`none` to disable that gesture. In aux mode the button is observe-only, so only
`announce` and `none` bindings run; the button's native action still fires.

## Update or uninstall

To update, download a newer release and run the same installer again. It reuses
verified audio and preserves your settings, including gesture bindings. It
prepares and checks the update before replacing the running installation, and
rolls back if startup fails. Pass the action flags again only when you want to
change a binding.

With FrameDrop, install the newer package and launch **Frame HEV** again, then
choose **Install / Update**. Choose **Uninstall** in that window to remove the
background service while keeping your settings and audio cache.

In **Desktop Mode** the application menu entry is the quickest way: right-click
**Frame HEV** and choose **Uninstall Frame HEV…**, or open the panel and press
**Uninstall…**. The confirmation lists exactly what will be deleted first.

To uninstall from a terminal, connect with `ssh steamos@frame.local` and run:

```sh
~/.local/bin/frame-hev uninstall --purge
```

This removes the app, startup service, menu entry, panel, icons, settings, and
cached audio. Omit `--purge` to keep your settings and cache. The native
power-button handler receives presses again when the HEV service stops.

## Application menu

The installer adds **Frame HEV** to the application menu in Desktop Mode:

- **Left-click** opens a small panel with the battery percentage and its source,
  a running/paused dot for the background service, and a switch that starts or
  stops that service. **Announce now** speaks the current level, **Settings…**
  opens real controls instead of a text file, and **Check for updates** follows
  this project's GitHub releases.
- **Right-click → Uninstall Frame HEV…** opens a confirmation that lists every
  path to be removed, then removes the app and its settings.
- **Settings…** edits the settings as toggles, a volume slider, and a poll
  interval, then saves and restarts the service. Values that would stop the
  service from starting are rejected before anything is written.

The menu needs GTK3 Python bindings, which SteamOS provides. If the installer
cannot find them it prints a notice and skips only the menu; announcements and
the background service are unaffected.

## Controls and settings

These commands run **on the Frame**, either in its terminal or over SSH:

```sh
~/.local/bin/frame-hev announce   # Speak the current battery
~/.local/bin/frame-hev panel      # Open the status panel
~/.local/bin/frame-hev status     # Check the service
~/.local/bin/frame-hev logs       # Follow logs; Ctrl+C to exit
~/.local/bin/frame-hev update --check   # Is a newer release available?
~/.local/bin/frame-hev stop       # Temporarily restore normal power behavior
~/.local/bin/frame-hev start
```

Edit `~/.config/frame-hev/environment`, then run
`~/.local/bin/frame-hev restart`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `FRAME_HEV_VOLUME` | `0.65` | Announcement volume from `0.0` to `1.0`, relative to headset volume |
| `FRAME_HEV_DOUBLE_TAP_MS` | `350` | Maximum gap between the first release and second press |
| `FRAME_HEV_LONG_HOLD_MS` | `1000` | Hold duration before the long-press gesture fires |
| `FRAME_HEV_SINGLE_ACTION` | `announce` | One-press action: `announce`, `sleep`, `power-menu`, or `none` |
| `FRAME_HEV_DOUBLE_ACTION` | `sleep` | Double-press action: `announce`, `sleep`, `power-menu`, or `none` |
| `FRAME_HEV_LONG_ACTION` | `power-menu` | Hold action: `announce`, `sleep`, `power-menu`, or `none` |
| `FRAME_HEV_BUTTON` | `power` | Use `aux` for the button above power instead |
| `FRAME_HEV_THRESHOLDS` | `20,10,5` | Levels announced automatically while discharging, or `off` |
| `FRAME_HEV_THRESHOLD_POLL` | `120` | Seconds between battery checks for those announcements |
| `FRAME_HEV_BEEPS` | `on` | Master switch for the one-, two-, and three-beep warning patterns |
| `FRAME_HEV_BEEP_THRESHOLD` | `20` | Three warning beeps at or below this percentage while discharging; full charge gets two and other announcements one; `off` also disables all beeps |
| `FRAME_HEV_BATTERY_SOURCE` | `kernel` | `kernel` (OS gauge), `steamvr` (Steam's display), `auto`, or `lowest` |
| `FRAME_HEV_CHARGE_SOUND` | `on` | Master switch for all charger audio; `off` disables the plug, unplug, and full-charge sounds |
| `FRAME_HEV_CHARGE_UNPLUG_SOUND` | `on` | Play the charger-off cue when external power disconnects |
| `FRAME_HEV_CHARGE_FULL_SOUND` | `on` | Announce HEV power level 100 once a connected charge finishes |
| `FRAME_HEV_CHARGE_LOOP_MS` | `5000` | Total hum length; with the default fade, the fade-out begins when the 250 ms fade-in ends |
| `FRAME_HEV_CHARGE_FADE_MS` | `5000` | Fade-out length, shortened if needed to finish with the loop; `0` disables the fade |
| `FRAME_HEV_UPDATE_REPO` | `SolacianAllie/Frame-HEV-Power-Level-SFX` | GitHub repository checked for updates |

Aux mode also allows the button's normal action to occur. Power mode is the
tested default. After waking the Frame, wait one second before using the power
button gestures; the wake press is ignored so it does not immediately trigger
an action.

At 0%, the original “Armor compromised” clip plays, because the HEV vocabulary
does not contain a recorded zero.

Announcements follow the **OS battery gauge** by default: the percentage UPower
and sysfs report, and the level the headset actually shuts down at. SteamVR's
own HMD percentage runs a few points higher (50 vs 46 observed), which made
low-battery warnings arrive late. Set `FRAME_HEV_BATTERY_SOURCE=steamvr` to
follow Steam's display only, `auto` to prefer SteamVR when it is available
and fall back to the kernel, or `lowest` to read both and follow the lower one
so a warning can never be late — that mode costs a SteamVR probe per check.
`frame-hev doctor` shows the selected source and the raw reading.

## Automatic battery announcements

While the Frame is discharging, HEV speaks on its own when a periodic check
first sees the battery at or below each configured level — 20%, 10%, and 5% by
default:

- Each level is announced once per discharge. It re-arms only after the battery
  climbs two points above it, so a reading that drifts back and forth does not
  repeat the same level.
- Nothing is announced while charging. Charging moves the percentage in both
  directions and would produce announcements that mean nothing. A level crossed
  while plugged in still announces on the first reading after you unplug.
- Nothing is announced right after the service starts. The first reading only
  arms the levels, so restarting on a low battery stays quiet instead of
  talking over you. Starting exactly on a level arms that level, so the next
  drop announces it; starting below a level leaves it until the battery
  charges above it.
- If a single check passes several levels — after a long sleep, for example —
  only the lowest crossed level is spoken, because that is the level you are
  actually at.
- Checks are periodic, so a level fires on the first check below it, not
  necessarily on the exact point. With the default 120-second poll, the 20%
  level can first be seen at 18% and speak “18 percent”; the configured level
  is the trigger, not the spoken number. A shorter
  `FRAME_HEV_THRESHOLD_POLL` tightens the landing.

Set `FRAME_HEV_THRESHOLDS` to choose the levels (`30,15,5`), or to `off` to
disable automatic announcements. `FRAME_HEV_THRESHOLD_POLL` sets the number of
seconds between battery checks. Apply either change with
`~/.local/bin/frame-hev restart`.

Threshold checks read the same gauge as a manual announcement: the OS level by
default, SteamVR's displayed percentage when it is selected.

Every announcement begins with the original `fvox/beep.wav` warning beeps at
140% pitch, separated by the original `_comma.wav` pauses: one beep for a
normal button announcement, two for a full-battery announcement, and three at
or below `FRAME_HEV_BEEP_THRESHOLD` — 20% by default — while discharging. The
three-beep low-battery pattern is the `HEV_HLTH5` warning; while the battery
reports Charging, low readings use the normal single beep instead. Set
`FRAME_HEV_BEEPS=off` to disable all warning beeps; setting the threshold to
`off` also disables them.

For a diagnosis, set `FRAME_HEV_DEBUG=1` in the settings and restart. Every
poll is then logged with its reading, gauge, charging state, and armed levels;
remove the line when you are done.

## Charging sound

Connecting the charger plays both original Half-Life charging-station clips.
The start beeps (`sound/items/suitchargeok1.wav`) play first at full volume.
The hum (`sound/items/suitcharge1.wav`) begins 250 ms before the beeps finish
and fades in under their tail. `FRAME_HEV_CHARGE_LOOP_MS` sets the total hum
length. With the default five-second loop and five-second fade, the fade-out
begins as soon as the fade-in finishes, so there is no full-volume hold: the
whole effect is roughly 1.5 seconds of beeps and another 4.75 seconds of fading
hum. A shorter fade starts later so it still finishes at the end of the loop,
and `FRAME_HEV_CHARGE_FADE_MS=0` keeps the hum at full volume until the loop
ends.

The hum is mixed and streamed at runtime rather than written to a prebaked WAV,
so the configured loop length takes effect on the next restart without
generating a full-length file. The stream is paced in real time, so only a small
buffer is queued and unplugging does not have to wait for a pre-buffered hum to
drain. The sound is triggered by a line/USB supply reporting `online=1`, not by
the battery's `Charging` status. That matters at 100% (`Full`), when the battery
is no longer charging but the charger is still connected. UPower property changes
wake the service immediately; a five-second sysfs check covers systems where the
signal is missing. Starting the service while already plugged in never plays the
plug cue.

Unplugging hands the already-open charger stream to the charger-off cue
(`sound/items/suitchargeno1.wav`) instead of stopping one player and starting
another, so the hum and cue meet without a silent gap. The original off clip has
a very quiet opening, so it is level-boosted at playback to make the hand-off
audible. When the off cue is enabled, a service that starts while already
plugged in opens the same stream and leaves it idle until unplugged; the stream
closes after the cue. Keeping it open without writing a silent buffer means the
first unplug is immediate instead of paying a new player's connection latency or
starting behind buffered silence.

When a charge that began below 100% reaches full while connected, the HEV suit
says “Power level is one hundred percent” using the original voice clips. That
confirmation fires once per connection, after the level has been observed below
100% during the connection, so 99/100 gauge fluctuations cannot repeat it and
plugging in an already-full headset stays quiet. Both events have individual
switches, and `FRAME_HEV_CHARGE_SOUND=off` disables all charger audio.

Charger audio uses the same `FRAME_HEV_VOLUME` gain as announcements. The
plug/off stream has its own worker and the full-charge phrase uses a separate
short-effect worker, so charger audio never blocks a power-button announcement.
Apply changes with `~/.local/bin/frame-hev restart`.

## Updates

The panel's **Check for updates** button, or `~/.local/bin/frame-hev update
--check`, reads `SHA256SUMS` from the project's latest GitHub release — the same
release assets FrameDrop installs — and compares that version with the installed
`VERSION`. `~/.local/bin/frame-hev update --apply` downloads the matching source
archive, verifies it against that checksum, and runs its installer, which
preserves your settings and audio cache. No API quota is involved.

`FRAME_HEV_UPDATE_REPO` selects the repository. It defaults to this fork,
`SolacianAllie/Frame-HEV-Power-Level-SFX`; set another `owner/repo` to follow a
different release stream. Both the archive and the checksum come over the same
TLS connection, so the checksum catches a truncated or swapped download rather
than a compromised account.

## Audio

The source repository and release downloads contain **no Half-Life audio**.
The installer fetches the original voice clips plus the charging-station start
and loop clips from [hl1sfx.com](https://hl1sfx.com/) and verifies their recorded
SHA-256 hashes and WAV format. Audio remains Valve's property and is not covered
by the code's license.

To use loose audio files from your own Half-Life installation, point to its
`valve`, `sound`, `fvox`, or `items` directory **on the Frame**:

```sh
bash install.sh --source-dir /path/on/frame/to/Half-Life/valve
```

On Windows, use `-SourceDir` instead. `--offline` (Windows: `-Offline`) prevents
downloads and uses verified files already on the Frame. See
[audio provenance and import details](assets/README.md).

## Troubleshooting

- **Cannot connect:** keep the headset awake, check Developer Mode and your
  password, and try `ssh steamos@frame.local`. Try `frame` or the headset's IP if
  your network does not resolve `.local` names.
- **Windows prompt accepts no typing:** use Windows Terminal or a normal
  PowerShell console, rather than PowerShell ISE. Run `ssh steamos@frame.local`
  there first. At the host-key confirmation, type `yes` and press Enter after
  checking it is your Frame; at the password prompt, characters are invisible.
  After connecting, type `exit`, then rerun the installer from the extracted
  folder. If even standalone SSH cannot accept input, the issue is with the
  terminal/SSH client before the Frame installer starts.
- **“Wake the Frame” while it is already awake (v0.1.0):** that release uses
  the same error for an inactive native button service and a failed connection
  to the Steam user's service manager. It does not prove the headset is asleep.
  A desktop terminal can also have different session environment variables.
  From the extracted folder **on the Frame**, retry with the Steam user's session:

  ```sh
  env XDG_RUNTIME_DIR="/run/user/$(id -u)" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u)/bus" bash install.sh --local
  ```

  If it still fails, leave Steam/SteamVR running and collect the actual state
  with this read-only command on the Frame:

  ```sh
  env XDG_RUNTIME_DIR="/run/user/$(id -u)" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u)/bus" systemctl --user --no-pager --full status steamos-powerbuttond.service steamvr.service
  ```

  Include that output and your SteamOS version in a bug report. The current
  installer selects this session automatically and reports the specific
  failure. Keep the native power-button service installed and enabled.
- **No sound:** check headset volume, run `~/.local/bin/frame-hev announce`, then
  `~/.local/bin/frame-hev doctor` and `~/.local/bin/frame-hev logs`.
- **No charger sound:** confirm `FRAME_HEV_CHARGE_SOUND=on` and run
  `~/.local/bin/frame-hev doctor`; it reports the charger clips and settings.
  The plug effect fires on a plug transition, so it stays silent when the
  service starts while power is already connected. The full-charge voice only
  fires after the level has been seen below 100% during that connection. Set
  `FRAME_HEV_DEBUG=1` to log plug polling.
- **Download or checksum error:** retry. A failed download does not replace a
  working installation. If the source remains unavailable, use a local game
  copy as described above.
- **After a SteamOS update:** rerun the installer. Input or Steam interfaces may
  change across firmware versions.

## Development and releases

Tested on SteamOS 0.4.3, variant `vr`, build `20260930.6234839`. Physical
single-press announcement was confirmed for this fork's defaults; virtual-input
runs cover the full fork mapping and the reversed upstream mapping. The Windows
installer is provided, but has not yet been run end-to-end on Windows.

```sh
python3 -m unittest discover -s tests -v
python3 tools/build_release.py
```

On the Frame, `python3 tools/smoke_input.py` checks virtual button delivery and
release of the input grab. `python3 tools/smoke_input.py --resume` checks aux
resume handling through an isolated D-Bus, without suspending the headset.
`python3 tools/measure_idle.py --seconds 60` measures idle CPU time and context
switches on a virtual button. These checks do not generate physical power events.

The release builder creates the source ZIP, tar.gz, and `dist/SHA256SUMS`, using
the version in `VERSION`. To also build the FrameDrop ZIP and manifest, pass
`--framedrop-launcher /path/to/frame-hev-setup`; see
[FrameDrop release instructions](docs/framedrop.md). Pass `--release-url` to
write the manifest for a fork's releases; the default is this repository, and
`docs/install.html` follows its own GitHub Pages origin, so a fork's page
installs the fork's build. The builder uses an explicit file list and excludes
audio, credentials, local agent settings, and Git history.

[Frame development notes](docs/frame-development.md) include remote UI
inspection, screenshots, and click automation.
[Validation details](docs/validation.md) separate automated results from
physical checks.

## License

Application code: **GPL-3.0-only**. See [LICENSE](LICENSE).
Half-Life audio is separate Valve material. This is an unofficial community
project and is not affiliated with or endorsed by Valve.
