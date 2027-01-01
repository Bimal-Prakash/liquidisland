# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed

- Redesigned the Focus Timer: round controls, a large countdown, and a preset selector that becomes a progress line.
- Redesigned the battery panel: flat battery glyph, large percentage, and an Energy Saver switch.
- Transitions run at the display's refresh rate with spring motion. The pill morphs continuously into the notch, and content cross-fades and zooms with it.
- Renamed the product and repository configuration from LiquidIsland to IsleGlass (`Bimal-Prakash/IsleGlass`). Installing IsleGlass removes an existing LiquidIsland install, and the scroll sensitivity setting carries over.

### Fixed

- Cleaned up `requirements.txt` by removing unused `pycaw` and `comtypes` dependencies and listing `pywin32>=306` explicitly.

### Added

- Settings window, IsleDrop file stash with Windows Share support, Synced Lyrics stage with album-cover accent theming, Focus Timer, Glass/Black appearance toggle, Mac Notch merge mode, double-click pinning, and fullscreen auto-hide.
- Refreshed `README.md` with rendered showcase screenshots, interaction guide, and Python 3.10–3.12 compatibility notes.
- Headless unit test suite in `tests/` (`unittest`), contributing guide, code of conduct, security policy, and issue/PR templates.
- GitHub Actions workflow that runs unit tests, builds `IsleGlass.exe`, generates `IsleGlass.exe.sha256`, and drafts a release for version tags.
