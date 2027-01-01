import signal
import sys
import logging
# pyrefly: ignore [missing-import]
from PySide6.QtWidgets import QApplication
from core.logging_setup import setup_logging
from core.island import IsleGlass
from core.version import APP_VERSION
from modules.time_module import TimeModule
from modules.media_module import MediaModule
from modules.wifi_module import WifiModule
from modules.bluetooth_module import BluetoothModule
from modules.battery_module import BatteryModule
from modules.camera_module import CameraModule
from modules.control_module import ControlModule
from modules.lock_status_module import LockStatusModule
from modules.tray_module import ShelfModule
from modules.timer_module import TimerModule

setup_logging(level=logging.INFO)

import os
import shutil
import winreg
import subprocess
# pyrefly: ignore [missing-import]
from PySide6.QtWidgets import QApplication, QMessageBox
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QIcon

def _show_foreground_box(box):
    try:
        from PySide6.QtCore import Qt
        box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
    except Exception:
        pass
    box.show()
    box.raise_()
    box.activateWindow()
    return box.exec()


def get_resource_path(relative_path):
    if hasattr(sys, '_MEIPASS'):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.abspath("."), relative_path)

def remove_legacy_install():
    """Removes an install made under the app's former name, LiquidIsland, so both don't launch at startup."""
    import psutil
    for proc in psutil.process_iter(['name']):
        try:
            if (proc.info['name'] or '').lower() == 'liquidisland.exe':
                proc.kill()
                proc.wait(timeout=3)
        except psutil.Error:
            pass

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, "liquidisland")
    except OSError:
        pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LiquidIsland")
    except OSError:
        pass

    # Only the exe we installed is deleted; rmdir leaves the folder alone if anything else is in it.
    appdata_dir = os.getenv('APPDATA')
    if appdata_dir:
        legacy_dir = os.path.join(appdata_dir, 'liquidisland')
        try:
            os.remove(os.path.join(legacy_dir, 'LiquidIsland.exe'))
            os.rmdir(legacy_dir)
        except OSError:
            pass

def prompt_install():
    if not getattr(sys, 'frozen', False):
        return # Only run if compiled as EXE
        
    exe_path = sys.executable
    appdata = os.getenv('APPDATA')
    if not appdata:
        return
    install_dir = os.path.join(appdata, 'IsleGlass')
    target_exe = os.path.join(install_dir, 'IsleGlass.exe')
    
    if os.path.normcase(exe_path) != os.path.normcase(target_exe):
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setWindowTitle('Install IsleGlass')
        msg.setText('Install IsleGlass to your PC or run portable?')
        msg.setInformativeText(
            'Install copies IsleGlass to %APPDATA%\\IsleGlass and starts it with Windows.\n'
            'Run Portable launches directly without modifying startup or registry entries.'
        )
        install_btn = msg.addButton('Install', QMessageBox.ButtonRole.AcceptRole)
        portable_btn = msg.addButton('Run Portable', QMessageBox.ButtonRole.ActionRole)
        cancel_btn = msg.addButton(QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(install_btn)
        _show_foreground_box(msg)
        clicked = msg.clickedButton()

        if clicked == portable_btn:
            return
        if clicked == cancel_btn or clicked is None:
            sys.exit(0)

        if clicked == install_btn:
            try:
                if not os.path.exists(install_dir):
                    os.makedirs(install_dir)
                    
                import psutil
                current_pid = os.getpid()
                for proc in psutil.process_iter(['pid', 'name']):
                    try:
                        if proc.info['name'] and proc.info['name'].lower() in ['isleglass.exe', 'isleglass']:
                            if proc.info['pid'] != current_pid:
                                proc.kill()
                    except Exception:
                        pass
                
                shutil.copy2(exe_path, target_exe)
                
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, "IsleGlass", 0, winreg.REG_SZ, f'"{target_exe}"')

                # Register in Windows Settings > Apps > Installed apps
                uninstall_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\IsleGlass"
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, uninstall_path) as un_key:
                    winreg.SetValueEx(un_key, "DisplayName", 0, winreg.REG_SZ, "IsleGlass")
                    winreg.SetValueEx(un_key, "DisplayIcon", 0, winreg.REG_SZ, target_exe)
                    winreg.SetValueEx(un_key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
                    winreg.SetValueEx(un_key, "Publisher", 0, winreg.REG_SZ, "IsleGlass")
                    file_size_kb = int(os.path.getsize(target_exe) / 1024)
                    winreg.SetValueEx(un_key, "EstimatedSize", 0, winreg.REG_DWORD, file_size_kb)
                    cmd_uninstall = f'cmd.exe /c "taskkill /F /IM IsleGlass.exe & timeout /t 1 & rmdir /S /Q \"{install_dir}\" & reg delete HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run /v IsleGlass /f & reg delete HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\IsleGlass /f"'
                    winreg.SetValueEx(un_key, "UninstallString", 0, winreg.REG_SZ, cmd_uninstall)

                remove_legacy_install()
                
                ok_box = QMessageBox()
                ok_box.setIcon(QMessageBox.Icon.Information)
                ok_box.setWindowTitle("Success")
                ok_box.setText("Installed successfully! IsleGlass will now run.")
                _show_foreground_box(ok_box)
                subprocess.Popen([target_exe])
                sys.exit(0)
            except Exception as e:
                err_box = QMessageBox()
                err_box.setIcon(QMessageBox.Icon.Critical)
                err_box.setWindowTitle("Error")
                err_box.setText(f"Failed to install: {e}")
                _show_foreground_box(err_box)
                sys.exit(1)

def disable_process_power_throttling():
    """Exempts IsleGlass from Windows EcoQoS / Power Throttling so its animations and rendering remain 100% smooth."""
    try:
        import ctypes
        from ctypes import wintypes
        class PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.DWORD),
                ("ControlMask", wintypes.DWORD),
                ("StateMask", wintypes.DWORD),
            ]
        state = PROCESS_POWER_THROTTLING_STATE()
        state.Version = 1
        state.ControlMask = 1 # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
        state.StateMask = 0   # 0 = High performance, no throttling
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentProcess()
        kernel32.SetProcessInformation(handle, 24, ctypes.byref(state), ctypes.sizeof(state))
    except Exception:
        pass

def set_windows_app_id():
    """Assign an explicit AppUserModelID so Windows taskbar shows IsleGlass instead of python.exe."""
    from core.win_app_identity import set_process_app_id
    set_process_app_id()

def main():
    set_windows_app_id()
    disable_process_power_throttling()
    app = QApplication(sys.argv)
    app.setApplicationName("IsleGlass")
    app.setApplicationDisplayName("IsleGlass")
    app.setDesktopFileName("IsleGlass")
    icon_path = get_resource_path('icon.ico')
    app.setWindowIcon(QIcon(icon_path))
    from core.win_app_identity import install_app_identity
    install_app_identity(app, icon_path=icon_path, main_py_path=os.path.abspath(__file__))
    prompt_install()
    app.setQuitOnLastWindowClosed(False)
    
    island = IsleGlass()
    
    # Register modules
    island.register_module(TimeModule)
    island.register_module(MediaModule)
    island.register_module(ControlModule)
    island.register_module(ShelfModule)
    island.register_module(TimerModule)
    island.register_module(WifiModule)
    island.register_module(BluetoothModule)
    island.register_module(BatteryModule)
    island.register_module(CameraModule)
    island.register_module(LockStatusModule)

    signal.signal(signal.SIGINT, lambda *_: island.quit_app())

    island.update_available_signal.connect(lambda _info: island.open_settings_dialog())
    island.start_background_update_check()

    island.state_changed_signal.emit("ready")
    island.show()
    island.raise_()
    island.activateWindow()
    sys.exit(app.exec())

if __name__ == '__main__':
    main()
