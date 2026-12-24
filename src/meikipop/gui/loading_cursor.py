# meikipop/gui/loading_cursor.py
import atexit
import logging
import os

from meikipop.config.config import IS_WINDOWS

logger = logging.getLogger(__name__)

if IS_WINDOWS:
    import ctypes
    import winreg
    from ctypes import wintypes

    # own library instance, so our prototypes don't clash with other users of ctypes.windll.user32
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.LoadCursorFromFileW.argtypes = [wintypes.LPCWSTR]
    user32.LoadCursorFromFileW.restype = wintypes.HANDLE
    user32.SetSystemCursor.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    user32.SetSystemCursor.restype = wintypes.BOOL
    user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT]
    user32.SystemParametersInfoW.restype = wintypes.BOOL

    SPI_SETCURSORS = 0x0057

    # OCR_* ids of the system cursors to replace: normal, ibeam, cross, up, sizenwse, sizenesw, sizewe, sizens,
    # sizeall, no, hand, appstarting
    SYSTEM_CURSOR_IDS = [32512, 32513, 32515, 32516, 32642, 32643, 32644, 32645, 32646, 32648, 32649, 32650]


class LoadingCursor:
    """
    Replaces the mouse cursor of the whole system with the loading cursor. Qt can only change the cursor above our
    own windows, so this needs a platform specific implementation. It does nothing on platforms other than Windows.
    """

    def __init__(self):
        self._is_active = False
        if IS_WINDOWS:
            self._restore()  # in case a previous run got killed while the loading cursor was active
            atexit.register(self.set_active, False)

    def set_active(self, active: bool):
        if not IS_WINDOWS or active == self._is_active:
            return
        self._is_active = active
        if active:
            self._replace()
        else:
            self._restore()

    @staticmethod
    def _get_cursor_path() -> str:
        """Path of the loading cursor of the user's cursor scheme."""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\Cursors') as key:
                path = os.path.expandvars(winreg.QueryValueEx(key, 'Wait')[0])
            if os.path.isfile(path):
                return path
        except OSError:
            pass
        return os.path.expandvars(r'%SystemRoot%\Cursors\aero_busy.ani')

    def _replace(self):
        path = self._get_cursor_path()
        for cursor_id in SYSTEM_CURSOR_IDS:
            # SetSystemCursor takes ownership of the handle, so every id needs its own
            cursor = user32.LoadCursorFromFileW(path)
            if not cursor or not user32.SetSystemCursor(cursor, cursor_id):
                logger.warning(f"Could not set loading cursor '{path}' (error {ctypes.get_last_error()}).")
                return

    @staticmethod
    def _restore():
        # reloads all system cursors from the user's cursor scheme
        if not user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0):
            logger.warning(f"Could not restore cursors (error {ctypes.get_last_error()}).")
