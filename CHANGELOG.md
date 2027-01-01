# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed

- Renamed the product from LiquidIsland to IsleGlass. Installing IsleGlass removes an existing LiquidIsland install, and the scroll sensitivity setting carries over.

### Fixed

- Added the missing `psutil`, `pycaw`, `comtypes` and `screen-brightness-control` entries to `requirements.txt`. A clean install could not start without them.

### Added

- Contributing guide, code of conduct, security policy, and issue and pull request templates.
- GitHub Actions workflow that builds `IsleGlass.exe` and drafts a release for version tags.
