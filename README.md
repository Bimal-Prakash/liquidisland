# IsleGlass

[![Build](https://github.com/Bimal-Prakash/liquidisland/actions/workflows/build.yml/badge.svg)](https://github.com/Bimal-Prakash/liquidisland/actions/workflows/build.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A glass-style dynamic island for the Windows desktop. IsleGlass sits at the top of your screen as a small pill, and expands on hover into a media player, quick controls and system status.

Formerly known as LiquidIsland.

## Features

- **Media**: track, artist, album art and live progress for whatever is playing on Windows, with play, pause, next, previous and seek. Click the album art to focus the app that is playing.
- **Controls**: volume and brightness sliders.
- **Status**: time, Wi-Fi, Bluetooth and battery.
- **Camera**: a privacy dot while your webcam is in use, and a shortcut to the Camera app.
- **Lock keys**: a brief popup when Caps Lock or Num Lock changes.
- **Accent color**: follows your Windows accent color.

## Usage

| Action | Result |
| --- | --- |
| Hover | Expand the island |
| Scroll while expanded | Switch between modules |
| Right-click | Scroll sensitivity, Quit, Uninstall |

Clicking the expanded battery view toggles an energy saver that dims the screen, limits the CPU to 50% and switches the Windows power plan. Click again to turn it off. Turning it off sets the CPU limit to 100%, even if you had a different limit before.

## Run from source

You need Windows 10 or 11 and Python 3.10 to 3.12.

```cmd
git clone https://github.com/Bimal-Prakash/liquidisland.git isleglass
cd isleglass
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

## Build the executable

```cmd
pip install pyinstaller
pyinstaller --noconfirm --onefile --windowed --name IsleGlass --icon icon.ico --add-data "icon.ico;." main.py
```

This creates `dist\IsleGlass.exe`. On first launch it offers to install itself to `%APPDATA%\IsleGlass` and start with Windows.

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers setup and how to write a module. Please report security problems as described in [SECURITY.md](SECURITY.md).

## License

The IsleGlass source code is released under the [MIT License](LICENSE).

It depends on [PyQt6](https://www.riverbankcomputing.com/software/pyqt/), which is licensed under GPL v3 or a commercial license. If you distribute a built executable that bundles PyQt6, the GPL's terms apply to that executable.
