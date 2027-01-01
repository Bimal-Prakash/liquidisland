"""Native Windows 10/11 Share Sheet (DataTransferManagerInterop) for sharing multiple files together."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import time
import uuid

# pyrefly: ignore [missing-import]
from PySide6.QtCore import Qt, QTimer
# pyrefly: ignore [missing-import]
from PySide6.QtWidgets import QApplication, QWidget

LOGGER = logging.getLogger("isleglass.share")

_IID_INTEROP = "{3A3DCD6C-3EAB-43DC-BCDE-45671CE800C8}"
_IID_DTM = "{A5CAEE9B-8708-49D1-8D36-67D25A8DA00C}"
_IID_STORAGE_FILE_STATICS = "{5984C710-DAF2-43C8-8BB4-A4D3EACFD03F}"
_IID_STORAGE_FOLDER_STATICS = "{08F327FF-85D5-48B9-AEE9-28511E339F9F}"
_IID_STORAGE_ITEM = "{4207A996-CA2F-42F7-BDE8-8B10457A7F30}"
_IID_ASYNC_INFO = "{00000036-0000-0000-C000-000000000046}"
_IID_DATA_PACKAGE = "{61EBF5C7-EFEA-4346-9554-981D7E198FFE}"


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


class _HSTRING(ctypes.c_void_p):
    pass


class _COMObj(ctypes.Structure):
    _fields_ = [("lpVtbl", ctypes.c_void_p)]


_combase = ctypes.WinDLL("combase", use_last_error=True)
_combase.WindowsCreateString.argtypes = [wintypes.LPCWSTR, wintypes.UINT, ctypes.POINTER(_HSTRING)]
_combase.WindowsCreateString.restype = ctypes.c_long
_combase.WindowsDeleteString.argtypes = [_HSTRING]
_combase.WindowsDeleteString.restype = ctypes.c_long
_combase.RoGetActivationFactory.argtypes = [_HSTRING, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
_combase.RoGetActivationFactory.restype = ctypes.c_long
_combase.RoInitialize.argtypes = [ctypes.c_int]
_combase.RoInitialize.restype = ctypes.c_long


def _vcall(ptr_val: int, idx: int, restype, *argtypes):
    vt = ctypes.cast(ptr_val, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vt[idx])


def _make_hstring(text: str) -> _HSTRING:
    hs = _HSTRING()
    _combase.WindowsCreateString(text, len(text), ctypes.byref(hs))
    return hs


def _release(ptr_val: int | None) -> None:
    if ptr_val:
        try:
            _vcall(ptr_val, 2, ctypes.c_ulong)(ptr_val)
        except Exception:
            pass


def _resolve_storage_item(path: str) -> int | None:
    """Resolve a local file or folder path into an AddRef'd IStorageItem* pointer."""
    norm = os.path.normpath(path)
    if not os.path.exists(norm):
        return None
    is_dir = os.path.isdir(norm)
    class_name = "Windows.Storage.StorageFolder" if is_dir else "Windows.Storage.StorageFile"
    iid_statics = _IID_STORAGE_FOLDER_STATICS if is_dir else _IID_STORAGE_FILE_STATICS

    hs_cls = _make_hstring(class_name)
    fac = ctypes.c_void_p()
    hr = _combase.RoGetActivationFactory(hs_cls, ctypes.byref(_GUID.from_str(iid_statics)), ctypes.byref(fac))
    _combase.WindowsDeleteString(hs_cls)
    if hr < 0 or not fac.value:
        return None

    hs_path = _make_hstring(norm)
    op = ctypes.c_void_p()
    try:
        # Both IStorageFileStatics::GetFileFromPathAsync and IStorageFolderStatics::GetFolderFromPathAsync are slot 6
        hr = _vcall(fac.value, 6, ctypes.c_long, _HSTRING, ctypes.POINTER(ctypes.c_void_p))(
            fac.value, hs_path, ctypes.byref(op)
        )
    finally:
        _combase.WindowsDeleteString(hs_path)
        _release(fac.value)

    if hr < 0 or not op.value:
        return None

    info = ctypes.c_void_p()
    try:
        _vcall(op.value, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
            op.value, ctypes.byref(_GUID.from_str(_IID_ASYNC_INFO)), ctypes.byref(info)
        )
        if info.value:
            status = ctypes.c_int(0)
            for _ in range(150):
                _vcall(info.value, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(info.value, ctypes.byref(status))
                if status.value != 0:
                    break
                time.sleep(0.005)
            if status.value != 1:
                return None

        raw_item = ctypes.c_void_p()
        hr_res = _vcall(op.value, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(op.value, ctypes.byref(raw_item))
        if hr_res < 0 or not raw_item.value:
            return None

        si = ctypes.c_void_p()
        hr_qi = _vcall(raw_item.value, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
            raw_item.value, ctypes.byref(_GUID.from_str(_IID_STORAGE_ITEM)), ctypes.byref(si)
        )
        _release(raw_item.value)
        if hr_qi < 0 or not si.value:
            return None
        return si.value
    finally:
        _release(info.value)
        _release(op.value)


class _StorageItemIterable:
    """In-memory COM IIterable<IStorageItem> / IIterator<IStorageItem> wrapping StorageItem pointers."""

    _QI_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))
    _REF_FN = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _IIDS_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p))
    _RCN_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_HSTRING))
    _TL_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    _FIRST_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _CUR_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _BOOL_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte))
    _MANY_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint))

    def __init__(self, item_ptrs: list[int]):
        self._items = list(item_ptrs)
        self._idx = 0
        self._keepalive = []

        def _qi(this, riid, ppv):
            ppv[0] = this
            return 0

        def _ref(this):
            return 1

        def _iids(this, cnt, arr):
            cnt[0] = 0
            arr[0] = 0
            return 0

        def _rcn(this, h):
            h[0] = None
            return 0

        def _tl(this, tl):
            tl[0] = 0
            return 0

        def _it_cur(this, out):
            if self._idx < len(self._items):
                p = self._items[self._idx]
                _vcall(p, 1, ctypes.c_ulong)(p)
                out[0] = p
                return 0
            return -2147483637  # E_BOUNDS

        def _it_has(this, out):
            out[0] = 1 if self._idx < len(self._items) else 0
            return 0

        def _it_next(this, out):
            if self._idx < len(self._items):
                self._idx += 1
            out[0] = 1 if self._idx < len(self._items) else 0
            return 0

        def _it_many(this, cap, buf, actual):
            actual[0] = 0
            return 0

        def _first(this, out):
            self._idx = 0
            out[0] = ctypes.addressof(self.it_obj)
            return 0

        cbs = [
            self._QI_FN(_qi),
            self._REF_FN(_ref),
            self._IIDS_FN(_iids),
            self._RCN_FN(_rcn),
            self._TL_FN(_tl),
            self._CUR_FN(_it_cur),
            self._BOOL_FN(_it_has),
            self._BOOL_FN(_it_next),
            self._MANY_FN(_it_many),
            self._FIRST_FN(_first),
        ]
        self._keepalive.extend(cbs)

        self.it_vt = (ctypes.c_void_p * 10)(
            ctypes.cast(cbs[0], ctypes.c_void_p).value,
            ctypes.cast(cbs[1], ctypes.c_void_p).value,
            ctypes.cast(cbs[1], ctypes.c_void_p).value,
            ctypes.cast(cbs[2], ctypes.c_void_p).value,
            ctypes.cast(cbs[3], ctypes.c_void_p).value,
            ctypes.cast(cbs[4], ctypes.c_void_p).value,
            ctypes.cast(cbs[5], ctypes.c_void_p).value,
            ctypes.cast(cbs[6], ctypes.c_void_p).value,
            ctypes.cast(cbs[7], ctypes.c_void_p).value,
            ctypes.cast(cbs[8], ctypes.c_void_p).value,
        )
        self.it_obj = _COMObj(ctypes.cast(self.it_vt, ctypes.c_void_p).value)

        self.iterable_vt = (ctypes.c_void_p * 7)(
            ctypes.cast(cbs[0], ctypes.c_void_p).value,
            ctypes.cast(cbs[1], ctypes.c_void_p).value,
            ctypes.cast(cbs[1], ctypes.c_void_p).value,
            ctypes.cast(cbs[2], ctypes.c_void_p).value,
            ctypes.cast(cbs[3], ctypes.c_void_p).value,
            ctypes.cast(cbs[4], ctypes.c_void_p).value,
            ctypes.cast(cbs[9], ctypes.c_void_p).value,
        )
        self.iterable_obj = _COMObj(ctypes.cast(self.iterable_vt, ctypes.c_void_p).value)

    @property
    def ptr(self) -> int:
        return ctypes.addressof(self.iterable_obj)

    def release_items(self) -> None:
        for p in self._items:
            _release(p)
        self._items.clear()


class _ShareSession:
    """Holds COM handler + invisible owner HWND alive while the Windows Share UI runs."""

    _QI_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))
    _REF_FN = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _INVOKE_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    def __init__(self, paths: list[str], anchor_widget=None):
        self.paths = [os.path.normpath(p) for p in paths if os.path.exists(p)]
        self.anchor_widget = anchor_widget
        self.owner: QWidget | None = None
        self.iterable: _StorageItemIterable | None = None
        self._keepalive = []
        self._dtm_ptr = 0
        self._token = ctypes.c_int64(0)
        self._watch_timer: QTimer | None = None
        self._saw_share_fg = False
        self._positioned_share_hwnd = 0
        self._nudge_until = 0.0
        self._started_at = 0.0

    def launch(self) -> tuple[bool, str]:
        if not self.paths:
            return False, "No files to share"

        try:
            _combase.RoInitialize(1)
        except Exception:
            pass

        item_ptrs: list[int] = []
        for p in self.paths:
            ptr = _resolve_storage_item(p)
            if ptr:
                item_ptrs.append(ptr)

        if not item_ptrs:
            return False, "Could not prepare files for Windows Share"

        self.iterable = _StorageItemIterable(item_ptrs)

        # Place tiny owner window well below the island so Windows places Share below it
        owner = QWidget(None)
        owner.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        owner.setWindowTitle("IsleGlass Share")
        owner.setWindowOpacity(0.01)
        if self.anchor_widget is not None:
            geo = self.anchor_widget.visible_geometry()
            owner.setGeometry(geo.center().x(), geo.bottom() + 340, 2, 2)
        else:
            owner.setGeometry(960, 480, 2, 2)
        owner.show()
        owner.raise_()
        owner.activateWindow()
        self.owner = owner
        hwnd = int(owner.winId())

        hs = _make_hstring("Windows.ApplicationModel.DataTransfer.DataTransferManager")
        factory = ctypes.c_void_p()
        hr1 = _combase.RoGetActivationFactory(hs, ctypes.byref(_GUID.from_str(_IID_INTEROP)), ctypes.byref(factory))
        _combase.WindowsDeleteString(hs)
        if hr1 < 0 or not factory.value:
            self.cleanup()
            return False, f"Share factory unavailable (0x{hr1 & 0xFFFFFFFF:08x})"

        dtm = ctypes.c_void_p()
        hr2 = _vcall(
            factory.value, 3, ctypes.c_long, wintypes.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
        )(factory.value, hwnd, ctypes.byref(_GUID.from_str(_IID_DTM)), ctypes.byref(dtm))
        if hr2 < 0 or not dtm.value:
            _release(factory.value)
            self.cleanup()
            return False, f"Share window init failed (0x{hr2 & 0xFFFFFFFF:08x})"

        self._dtm_ptr = dtm.value

        def _qi(this, riid, ppv):
            ppv[0] = this
            return 0

        def _ref(this):
            return 1

        def _invoke(this, sender, args):
            try:
                req = ctypes.c_void_p()
                _vcall(args, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(args, ctypes.byref(req))
                if not req.value:
                    return 0
                dp = ctypes.c_void_p()
                _vcall(req.value, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(req.value, ctypes.byref(dp))
                if dp.value:
                    # Properties::put_Title (slot 7)
                    props = ctypes.c_void_p()
                    _vcall(dp.value, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(dp.value, ctypes.byref(props))
                    if props.value:
                        title_txt = (
                            os.path.basename(self.paths[0])
                            if len(self.paths) == 1
                            else f"{len(self.paths)} items from IsleGlass"
                        )
                        ht = _make_hstring(title_txt)
                        _vcall(props.value, 7, ctypes.c_long, _HSTRING)(props.value, ht)
                        _combase.WindowsDeleteString(ht)
                        _release(props.value)

                    # put_RequestedOperation(Copy = 1) -> slot 9
                    _vcall(dp.value, 9, ctypes.c_long, ctypes.c_int)(dp.value, 1)
                    # SetStorageItemsReadOnly -> slot 22
                    if self.iterable is not None:
                        _vcall(dp.value, 22, ctypes.c_long, ctypes.c_void_p)(dp.value, self.iterable.ptr)
                    _release(dp.value)
                _release(req.value)
            except Exception as exc:
                LOGGER.warning("DataRequested callback failed: %s", exc)
            return 0

        cb_qi = self._QI_FN(_qi)
        cb_ref = self._REF_FN(_ref)
        cb_inv = self._INVOKE_FN(_invoke)
        self._keepalive.extend([cb_qi, cb_ref, cb_inv])

        handler_vt = (ctypes.c_void_p * 4)(
            ctypes.cast(cb_qi, ctypes.c_void_p).value,
            ctypes.cast(cb_ref, ctypes.c_void_p).value,
            ctypes.cast(cb_ref, ctypes.c_void_p).value,
            ctypes.cast(cb_inv, ctypes.c_void_p).value,
        )
        self._handler_vt = handler_vt
        self._handler_obj = _COMObj(ctypes.cast(handler_vt, ctypes.c_void_p).value)

        # IDataTransferManager::add_DataRequested -> slot 6
        hr_add = _vcall(
            self._dtm_ptr, 6, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)
        )(self._dtm_ptr, ctypes.addressof(self._handler_obj), ctypes.byref(self._token))

        if hr_add < 0:
            _release(factory.value)
            self.cleanup()
            return False, f"Share handler registration failed (0x{hr_add & 0xFFFFFFFF:08x})"

        # Keep IsleGlass visible above the Share Sheet and prevent dismissal while Share UI is open
        if self.anchor_widget is not None:
            try:
                self.anchor_widget._share_ui_open = True
                self.anchor_widget._pinned_expanded = True
            except Exception:
                pass

        # IDataTransferManagerInterop::ShowShareUIForWindow -> slot 4
        hr_show = _vcall(factory.value, 4, ctypes.c_long, wintypes.HWND)(factory.value, hwnd)
        _release(factory.value)

        if hr_show < 0:
            self.cleanup()
            return False, f"Could not open Windows Share UI (0x{hr_show & 0xFFFFFFFF:08x})"

        self._started_at = time.monotonic()
        self._watch_timer = QTimer()
        self._watch_timer.setInterval(40)
        self._watch_timer.timeout.connect(self._check_share_window)
        self._watch_timer.start()
        return True, f"Sharing {len(item_ptrs)} items"

    def _get_share_fg_hwnd(self) -> int:
        try:
            fg = ctypes.windll.user32.GetForegroundWindow()
            if not fg:
                return 0
            if self.anchor_widget is not None and int(fg) == int(self.anchor_widget.winId()):
                return 0
            cls_buf = ctypes.create_unicode_buffer(128)
            ctypes.windll.user32.GetClassNameW(fg, cls_buf, 128)
            cls = cls_buf.value
            title_buf = ctypes.create_unicode_buffer(128)
            ctypes.windll.user32.GetWindowTextW(fg, title_buf, 128)
            title_low = title_buf.value.lower()
            if cls in ("Windows.UI.Core.CoreWindow", "ApplicationFrameWindow", "Shell_Dialog") or "share" in title_low:
                return int(fg)
        except Exception:
            pass
        return 0

    def _position_share_below_island(self, share_hwnd: int) -> bool:
        if not share_hwnd or self.anchor_widget is None:
            return False
        try:
            rc = wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(share_hwnd), ctypes.byref(rc)):
                return False
            sw = rc.right - rc.left
            sh = rc.bottom - rc.top
            if sw < 200 or sh < 200:
                return False

            scr = self.anchor_widget.screen() or QApplication.primaryScreen()
            dpr = float(scr.devicePixelRatio()) if scr else 1.0
            geo = self.anchor_widget.visible_geometry()
            avail = scr.availableGeometry() if scr else geo

            # Convert logical Qt coords to physical Win32 pixels
            cx_px = int(round((geo.left() + geo.width() / 2.0) * dpr))
            below_y_px = int(round((geo.top() + geo.height() + 12.0) * dpr))
            avail_l = int(round(avail.left() * dpr))
            avail_r = int(round((avail.left() + avail.width()) * dpr))
            avail_b = int(round((avail.top() + avail.height()) * dpr))

            tx = max(avail_l + 8, min(cx_px - sw // 2, avail_r - sw - 8))
            ty = min(below_y_px, max(int(round(avail.top() * dpr)), avail_b - sh - 8))

            # Place cleanly below the island without changing Z-order focus
            SWP_NOSIZE = 0x0001
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            ctypes.windll.user32.SetWindowPos(
                wintypes.HWND(share_hwnd), None, tx, ty, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
            )
            return True
        except Exception:
            return False

    def _check_share_window(self):
        elapsed = time.monotonic() - self._started_at
        share_hwnd = self._get_share_fg_hwnd()
        if share_hwnd:
            self._saw_share_fg = True
            now_m = time.monotonic()
            if self._positioned_share_hwnd != share_hwnd or now_m < self._nudge_until:
                if self._position_share_below_island(share_hwnd):
                    if self._positioned_share_hwnd != share_hwnd:
                        self._positioned_share_hwnd = share_hwnd
                        self._nudge_until = now_m + 0.45
            return
        if self.owner is not None:
            try:
                fg = ctypes.windll.user32.GetForegroundWindow()
                if fg and int(fg) == int(self.owner.winId()):
                    return
            except Exception:
                pass
        if (self._saw_share_fg and elapsed > 0.4) or (elapsed > 2.5 and not self._saw_share_fg) or elapsed > 45.0:
            self.cleanup()

    def cleanup(self):
        if self._watch_timer is not None:
            try:
                self._watch_timer.stop()
                self._watch_timer.deleteLater()
            except Exception:
                pass
            self._watch_timer = None
        if self.anchor_widget is not None:
            try:
                self.anchor_widget._share_ui_open = False
            except Exception:
                pass
        if self._dtm_ptr:
            if self._token.value:
                try:
                    _vcall(self._dtm_ptr, 7, ctypes.c_long, ctypes.c_int64)(self._dtm_ptr, self._token)
                except Exception:
                    pass
                self._token.value = 0
            _release(self._dtm_ptr)
            self._dtm_ptr = 0
        if self.iterable is not None:
            self.iterable.release_items()
            self.iterable = None
        if self.owner is not None:
            try:
                self.owner.close()
                self.owner.deleteLater()
            except Exception:
                pass
            self.owner = None
        if self in _ACTIVE_SESSIONS:
            _ACTIVE_SESSIONS.remove(self)


_ACTIVE_SESSIONS: list[_ShareSession] = []


def share_files_via_windows(paths: list[str], anchor_widget=None) -> tuple[bool, str]:
    """Open the native Windows Share picker pre-loaded with all given files/folders together."""
    session = _ShareSession(paths, anchor_widget=anchor_widget)
    _ACTIVE_SESSIONS.append(session)
    ok, msg = session.launch()
    if not ok and session in _ACTIVE_SESSIONS:
        session.cleanup()
    return ok, msg
