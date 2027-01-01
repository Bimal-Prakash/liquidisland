# Security Policy

Only the latest release and the `main` branch receive security fixes.

## Reporting a vulnerability

Please do not put vulnerability details in a public issue. Use **Report a vulnerability** on the repository's **Security** tab. If that button is missing, open an issue that only asks for a private contact.

Include the affected version, steps to reproduce, and the impact.

## What the app touches

Useful context for reviewers:

- **Registry (`HKCU` only):** reads and writes IsleGlass preferences (`Software\IsleGlass`), Windows DWM accent color, webcam active timestamps (`CapabilityAccessManager\ConsentStore\webcam`), and optional Run / Uninstall entries when installed.
- **Files & logs:** installs optionally to `%APPDATA%\IsleGlass` (or runs portable), writes rotating logs to `%LOCALAPPDATA%\IsleGlass\logs\isleglass.log`, and persists IsleDrop stashed paths in `%LOCALAPPDATA%\IsleGlass\shelf.json`.
- **Network requests (HTTPS only):**
  - **Lyrics:** when synced lyrics are enabled in `Local .lrc + LRCLIB` mode, active track title, artist, album, and duration are sent over HTTPS to `https://lrclib.net/api` (switchable to offline `Local .lrc files only` or disabled in **Settings → Lyrics**).
  - **Updates:** optional release checks query `api.github.com/repos/Bimal-Prakash/IsleGlass/releases/latest`. Compiled `.exe` updates validate GitHub HTTPS URLs, check PE headers, and verify the release `IsleGlass.exe.sha256` digest in an isolated temporary directory before swapping executables.
- **Power settings:** the battery module's energy saver toggles Windows 11 WNF/overlay power state, brightness, and CPU throttle state, and restores previous values when turned off.
- **Key state checks:** uses passive Win32 `GetKeyState` polling strictly for Caps Lock and Num Lock indicators and `GetAsyncKeyState(0x01)` (left mouse click) only while expanded to dismiss on outside clicks; no keystrokes are logged or recorded.
