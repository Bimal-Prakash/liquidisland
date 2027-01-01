"""Windows taskbar / Jump List application identity helpers for IsleGlass."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import sys
import uuid

# pyrefly: ignore [missing-import]
from PySide6.QtCore import QEvent, QObject, Qt

LOGGER = logging.getLogger("isleglass.identity")

APP_USER_MODEL_ID = "IsleGlass.App.1"
APP_DISPLAY_NAME = "IsleGlass"

_WM_SETICON = 0x0080
_ICON_SMALL = 0
_ICON_BIG = 1
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010

_CACHED_HICONS: dict[str, tuple[int, int]] = {}


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [
        ("fmtid", _GUID),
        ("pid", wintypes.DWORD),
    ]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
        ("wReserved2", wintypes.WORD),
        ("wReserved3", wintypes.WORD),
        ("pwszVal", wintypes.LPCWSTR),
        ("pad", ctypes.c_uint64),
    ]


_IID_PROPERTY_STORE = _GUID.from_str("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
_FMTID_APPUSERMODEL = _GUID.from_str("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}")

_PKEY_ID = _PROPERTYKEY(_FMTID_APPUSERMODEL, 5)
_PKEY_RELAUNCH_CMD = _PROPERTYKEY(_FMTID_APPUSERMODEL, 2)
_PKEY_RELAUNCH_ICON = _PROPERTYKEY(_FMTID_APPUSERMODEL, 3)
_PKEY_RELAUNCH_DISPLAY_NAME = _PROPERTYKEY(_FMTID_APPUSERMODEL, 4)


def set_process_app_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Assign an explicit process-wide AppUserModelID before creating windows."""
    if os.name != "nt":
        return False
    try:
        hr = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
        return hr == 0
    except Exception:
        return False


def _get_relaunch_command(main_py_path: str | None = None) -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'
    py_path = Path(sys.executable)
    pythonw = py_path.with_name("pythonw.exe")
    exe = str(pythonw) if pythonw.exists() else str(py_path)
    if main_py_path and os.path.exists(main_py_path):
        entry = os.path.abspath(main_py_path)
    else:
        entry = os.path.abspath(str(Path(__file__).resolve().parent.parent / "main.py"))
    return f'"{exe}" "{entry}"'


def _get_relaunch_icon(icon_path: str | None = None) -> str:
    if getattr(sys, "frozen", False):
        return f"{os.path.abspath(sys.executable)},0"
    if icon_path and os.path.exists(icon_path):
        return f"{os.path.abspath(icon_path)},0"
    fallback = Path(__file__).resolve().parent.parent / "icon.ico"
    if fallback.exists():
        return f"{os.path.abspath(str(fallback))},0"
    return ""


def _load_hicons(icon_path: str | None) -> tuple[int, int]:
    if not icon_path or not os.path.exists(icon_path):
        return 0, 0
    abs_p = os.path.abspath(icon_path)
    cached = _CACHED_HICONS.get(abs_p)
    if cached is not None:
        return cached
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        h_small = int(user32.LoadImageW(None, abs_p, _IMAGE_ICON, 16, 16, _LR_LOADFROMFILE) or 0)
        h_big = int(user32.LoadImageW(None, abs_p, _IMAGE_ICON, 48, 48, _LR_LOADFROMFILE) or 0)
        _CACHED_HICONS[abs_p] = (h_small, h_big)
        return h_small, h_big
    except Exception:
        return 0, 0


def apply_window_identity(
    hwnd: int,
    *,
    icon_path: str | None = None,
    main_py_path: str | None = None,
    display_name: str = APP_DISPLAY_NAME,
    app_id: str = APP_USER_MODEL_ID,
) -> bool:
    """Attach IsleGlass AppUserModel properties & icon handles directly to an HWND."""
    if os.name != "nt" or not hwnd:
        return False

    try:
        shell32 = ctypes.WinDLL("shell32")
        shell32.SHGetPropertyStoreForWindow.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long

        prop_store = ctypes.c_void_p()
        hr = shell32.SHGetPropertyStoreForWindow(
            wintypes.HWND(int(hwnd)),
            ctypes.byref(_IID_PROPERTY_STORE),
            ctypes.byref(prop_store),
        )
        if hr != 0 or not prop_store.value:
            return False

        vt = ctypes.cast(prop_store.value, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        set_value = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_PROPERTYKEY),
            ctypes.POINTER(_PROPVARIANT),
        )(vt[6])
        commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vt[7])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])

        relaunch_cmd = _get_relaunch_command(main_py_path)
        relaunch_icon = _get_relaunch_icon(icon_path)

        pairs: list[tuple[_PROPERTYKEY, str]] = [
            (_PKEY_ID, app_id),
            (_PKEY_RELAUNCH_CMD, relaunch_cmd),
            (_PKEY_RELAUNCH_DISPLAY_NAME, display_name),
        ]
        if relaunch_icon:
            pairs.append((_PKEY_RELAUNCH_ICON, relaunch_icon))

        try:
            for pkey, text in pairs:
                pv = _PROPVARIANT(31, 0, 0, 0, str(text), 0)  # VT_LPWSTR = 31
                set_value(prop_store.value, ctypes.byref(pkey), ctypes.byref(pv))
            commit(prop_store.value)
        finally:
            release(prop_store.value)

        h_small, h_big = _load_hicons(icon_path)
        if h_small or h_big:
            user32 = ctypes.windll.user32
            if h_small:
                user32.SendMessageW(wintypes.HWND(int(hwnd)), _WM_SETICON, _ICON_SMALL, h_small)
            if h_big:
                user32.SendMessageW(wintypes.HWND(int(hwnd)), _WM_SETICON, _ICON_BIG, h_big)

        return True
    except Exception as exc:
        LOGGER.debug("Failed applying window identity to HWND %s: %s", hwnd, exc)
        return False


class WindowIdentityFilter(QObject):
    """Automatically tags every IsleGlass top-level window HWND so Taskbar never falls back to Python."""

    def __init__(self, parent=None, *, icon_path: str | None = None, main_py_path: str | None = None):
        super().__init__(parent)
        self.icon_path = icon_path
        self.main_py_path = main_py_path
        self._tagged_hwnds: set[int] = set()

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype in (QEvent.Type.Show, QEvent.Type.WinIdChange) and obj.isWidgetType():
            try:
                wtype = obj.windowType()
                if (
                    obj.isWindow()
                    and wtype not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)
                    and obj.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
                ):
                    hwnd = int(obj.winId())
                    if hwnd and hwnd not in self._tagged_hwnds:
                        self._tagged_hwnds.add(hwnd)
                        apply_window_identity(
                            hwnd,
                            icon_path=self.icon_path,
                            main_py_path=self.main_py_path,
                        )
            except Exception:
                pass
        return super().eventFilter(obj, event)


def install_app_identity(app, *, icon_path: str | None = None, main_py_path: str | None = None) -> WindowIdentityFilter:
    """Install global window identity enforcement on a QApplication instance."""
    set_process_app_id(APP_USER_MODEL_ID)
    filt = WindowIdentityFilter(app, icon_path=icon_path, main_py_path=main_py_path)
    app.installEventFilter(filt)
    app._isleglass_identity_filter = filt
    return filt
