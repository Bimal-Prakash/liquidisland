# IsleGlass

[![Build](https://github.com/Bimal-Prakash/IsleGlass/actions/workflows/build.yml/badge.svg)](https://github.com/Bimal-Prakash/IsleGlass/actions/workflows/build.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Windows](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078D4)
![Python](https://img.shields.io/badge/python-3.10%20--%203.12-3776AB)

A sleek, lightweight dynamic island for Windows 10 and 11 built with PySide6 and native Win32/WinRT APIs. IsleGlass sits unobtrusively at the top of your screen as a compact 36px pill and expands on hover into media controls, synced lyrics, an AirDrop-style file drop tray, quick system toggles, and a focus timer.

Formerly known as LiquidIsland.

<p align="center">
  <img src="docs/screenshots/hero-showcase.png" alt="IsleGlass Mac Notch Merge, Synced Lyrics, Liquid Glass, Idle Pill, and Lock HUD showcase" width="900">
</p>

## Highlights

- **Media & Synced Lyrics:** Displays live Windows playback metadata, album art, progress scrubbing, and playback controls (`Prev`, `Play/Pause`, `Next`). Click the album cover to focus the playing app, or open the **Lyrics Stage** for timestamped synced lyrics with an adaptive accent palette sampled directly from the album cover.
- **IsleDrop + Windows Share:** Drag files or folders onto the island from any window to stash them with native thumbnails/icons, drag them back out into another app, or click **Share** to open the native multi-file Windows Share sheet.
- **Volume & Brightness:** Responsive Core Audio (`ole32`) volume + mute slider and DDC/CI / WMI screen brightness slider.
- **Focus Timer:** Built-in Pomodoro/focus live activity (`1`, `5`, `10`, `25` min) showing a live progress ring in the compact idle pill.
- **Wi-Fi & Bluetooth:** Shows your current Wi-Fi SSID or active Bluetooth audio device name (`DeviceWatcher`) with instant one-click radio toggles.
- **Battery & Windows 11 Energy Saver:** Displays remaining battery percentage/runtime alongside an **Energy Saver** switch that syncs with the Windows tray and restores your previous power overlay, CPU state, and brightness when toggled off.
- **Camera & Lock Key HUD:** Quick shortcut to launch the Windows Camera app (or trigger shutter when active), plus brief `154×36` toasts when Caps Lock or Num Lock changes.
- **Flexible Appearance & Ergonomics:**
  - Switch between **Liquid Glass** (frosted translucent acrylic feel) and **OLED Black** themes.
  - Optional **Mac Notch** top-edge merge when expanded.
  - **Double-click pinning** to keep the island locked open until you double-click again.
  - **Multi-monitor picker**, configurable **top margin** & **scroll sensitivity**, and **fullscreen auto-hide** for games and videos.

## Module Gallery & Settings

<p align="center">
  <img src="docs/screenshots/modules-gallery.png" alt="IsleGlass modules: IsleDrop, Volume and Brightness, Focus Timer, Bluetooth, Wi-Fi, Battery Energy Saver" width="900">
</p>

<details>
<summary><strong>Preview the Preferences / Settings window</strong></summary>

<p align="center">
  <img src="docs/screenshots/settings-dialog.png" alt="IsleGlass Settings dialog showing appearance, monitor, modules, lyrics sources, and updates" width="520">
</p>

</details>

## Controls & Gestures

| Action | Result |
| --- | --- |
| **Hover** | Expand the active island card |
| **Double-click** | Hard-pin the island open (or double-click again to release) |
| **Mouse wheel (while expanded)** | Cycle through enabled modules (`Live Activity / Media → Volume & Brightness → Wi-Fi → Bluetooth → IsleDrop → Focus Timer → Camera → Battery`) |
| **Drag files onto island** | Open **IsleDrop** and stash dropped files |
| **Right-click** | Toggle **Glass / Black**, quick feature toggles, **Settings…**, **Sensitivity**, **Open Logs Folder**, **Quit**, or **Uninstall** |

## Run from Source

> **Python Version Requirement:** You need **Windows 10 or 11** and **Python 3.10 to 3.12**. The `winsdk` package does not publish prebuilt wheels for Python 3.13+, so `pip` would attempt a source C++/WinRT build on newer Python versions. A future migration to modular `winrt-*` packages is planned for Python 3.13+ support.

```cmd
git clone https://github.com/Bimal-Prakash/IsleGlass.git isleglass
cd isleglass
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Running from source starts IsleGlass directly without triggering the self-installer.

## Running Tests & Linting

Headless unit tests cover LRC parsing, track normalization, local `.lrc` lookup, update semver comparison, `ShelfModule` (IsleDrop), `TimerModule`, `LockStatusModule`, and isolated `IsleGlass` settings/module ordering:

```cmd
python -m unittest discover -s tests -v
pip install ruff
ruff check --select E9,F63,F7,F82 .
```

## Build the Executable

```cmd
pip install pyinstaller
pyinstaller --noconfirm --onefile --windowed --name IsleGlass --icon icon.ico --add-data "icon.ico;." main.py
```

This creates `dist\IsleGlass.exe`. Tagged releases built by GitHub Actions also attach `IsleGlass.exe.sha256` so you can verify download integrity before launching:

```powershell
Get-FileHash .\IsleGlass.exe -Algorithm SHA256
Get-Content .\IsleGlass.exe.sha256
```

On first launch, the compiled executable offers to install itself into `%APPDATA%\IsleGlass` and register Windows startup/uninstall entries under the current user (`HKCU`).

## Network & Privacy Notes

- **Lyrics (`lrclib.net`):** When synced lyrics are enabled in `Local .lrc + LRCLIB` mode, active track metadata (title, artist, album, duration) is queried over HTTPS against the public [LRCLIB](https://lrclib.net/) API. You can switch to **Local `.lrc` files only** or turn off synced lyrics completely in **Settings → Lyrics**.
- **Update checks (`api.github.com`):** Optional startup update checks query `Bimal-Prakash/IsleGlass` releases via GitHub's REST API and can be disabled in **Settings → Updates**.
- **Local data:** Settings are stored in `HKCU\Software\IsleGlass`, logs rotate in `%LOCALAPPDATA%\IsleGlass\logs`, and IsleDrop stashed paths are stored in `%LOCALAPPDATA%\IsleGlass\shelf.json`.

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidelines and how to write a new module, and [SECURITY.md](SECURITY.md) for reporting vulnerabilities privately.

## License

IsleGlass source code is licensed under the [MIT License](LICENSE).

It depends on [PySide6](https://wiki.qt.io/Qt_for_Python), which is licensed under LGPL v3 or a commercial Qt license.
