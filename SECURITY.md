# Security Policy

Only the latest release and the `main` branch receive security fixes.

## Reporting a vulnerability

Please do not put vulnerability details in a public issue. Use **Report a vulnerability** on the repository's **Security** tab. If that button is missing, open an issue that only asks for a private contact.

Include the affected version, steps to reproduce, and the impact.

## What the app touches

Useful context for reviewers:

- **Registry (current user only):** writes the startup entry and uninstall entry when installed, and its own settings. Reads the accent color and the webcam usage records.
- **Files:** installs itself to `%APPDATA%\IsleGlass`.
- **Power settings:** the battery module's energy saver changes brightness, the active power plan and the maximum CPU state through `powercfg`.
