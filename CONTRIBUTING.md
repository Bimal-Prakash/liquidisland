# Contributing to IsleGlass

Bug reports, ideas and pull requests are welcome. For anything larger than a small fix, open an issue first so we can agree on the approach.

## Setup

You need Windows 10 or 11 and Python 3.10 to 3.12. Newer Python versions have no prebuilt `winsdk` wheels, so pip would try to compile it.

Fork the repository, clone your fork, then from its folder:

```cmd
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Running from source never triggers the installer. Right-click the island and choose **Quit** to close it. Avoid **Uninstall** unless you mean it: it removes an installed copy too.

## Project layout

| Path | Purpose |
| --- | --- |
| `main.py` | Entry point, installer, module registration |
| `core/island.py` | The window: animation, input, context menu, uninstaller |
| `core/module.py` | `BaseModule`, the interface every module implements |
| `modules/` | One file per feature |

## Writing a module

1. Create `modules/your_module.py` with a class that extends `BaseModule`.
2. Register it in `main()` in `main.py`.

```python
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from core.module import BaseModule

class HelloModule(BaseModule):
    def __init__(self, island):
        super().__init__(island)
        self.is_cycleable = True  # reachable by scrolling over the island

    def paint_expanded(self, painter, rect, anim_step):
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Hello")
```

- Modules that are not cycleable appear when `is_active()` returns true; the highest `priority` wins.
- An optional `on_tick(step)` method runs on the UI thread about 60 times a second. Keep it cheap, and do slow work in a thread started from `on_start()`.
- Use `self.island.popup_requested_signal.emit(self, duration_ms)` to show a popup from a background thread.

## Pull requests

- Keep each pull request to one change.
- Run the lint check that CI runs: `pip install ruff`, then `ruff check --select E9,F63,F7,F82 .`
- There is no automated test suite yet, so describe what you tested by hand.
- Use [Conventional Commits](https://www.conventionalcommits.org/) prefixes such as `feat:` and `fix:`.

By contributing you agree that your work is licensed under the [MIT License](LICENSE), and to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
