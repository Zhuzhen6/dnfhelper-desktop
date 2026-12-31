"""用模拟的注册表和托盘验证后台行为，不改动本机 Windows 设置。"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call, patch

import desktop_background as background


class BackgroundTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.root, self.quit, self.log = Mock(), Mock(), Mock()
        self.root.after_idle.side_effect = lambda fn, *args: fn(*args)
        self.enterContext(patch.object(background, "WINDOWS", True))
        self.reg = MagicMock()
        self.reg.QueryValueEx.side_effect = FileNotFoundError()
        self.gui = Mock(NIM_ADD=0, NIM_DELETE=2, NIF_ICON=1, NIF_TIP=2, NIF_MESSAGE=4)
        self.gui.CreateWindow.return_value = 777
        self.gui.RegisterWindowMessage.return_value = 50001
        self.gui.GetCursorPos.return_value = (12, 34)
        self.con = SimpleNamespace(WS_POPUP=1, IDI_APPLICATION=2, WM_COMMAND=3, WM_LBUTTONUP=4,
                                   WM_RBUTTONUP=5, MF_STRING=6, TPM_RIGHTBUTTON=7, WM_NULL=0)
        self.enterContext(patch.dict(sys.modules, {"winreg": self.reg, "win32api": Mock(),
                                                   "win32gui": self.gui, "win32con": self.con}))
        self.bg = background.Background(self.root, self.directory, self.quit, self.log)

    def test_default_visible_and_close_is_exit(self):
        with patch.object(sys, "argv", ["desktop.py"]):
            self.assertFalse(self.bg.start_hidden())
        self.assertFalse(self.bg.hide_on_close())
        self.reg.CreateKeyEx.assert_not_called()
        self.root.withdraw.assert_not_called()

    def test_settings_independent_and_command_quotes_paths(self):
        with patch.object(sys, "executable", r"C:\Program Files\助手\DNF助手.exe"), \
                patch.object(sys, "frozen", True, create=True):
            self.bg._save(True, False)
            command = self.reg.SetValueEx.call_args.args[-1]
            self.assertEqual(command, r'"C:\Program Files\助手\DNF助手.exe" --background')
        self.assertFalse(self.bg.hide_on_close())
        self.reg.QueryValueEx.side_effect = None
        self.reg.QueryValueEx.return_value = command, self.reg.REG_SZ
        self.bg._save(False, True)
        self.reg.DeleteValue.assert_called_once()
        reopened = background.Background(self.root, self.directory, self.quit, self.log)
        self.assertTrue(reopened.hide_on_close())
        reopened.close()

    def test_source_command_uses_sibling_pythonw(self):
        executable = self.directory / "python.exe"
        windowed = executable.with_name("pythonw.exe")
        windowed.touch()
        with patch.object(sys, "executable", str(executable)):
            self.assertIn(str(windowed), background._command())
            self.assertIn("desktop.py", background._command())

    def test_failed_save_restores_startup_registry_and_previous_preference(self):
        with patch.object(background, "write_json", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                self.bg._save(True, True)
        self.reg.SetValueEx.assert_called_once()
        self.reg.DeleteValue.assert_called_once()
        self.assertFalse(self.bg.hide_when_closed)

    def test_autostart_and_duplicate_instance_restoration(self):
        with patch.object(sys, "argv", ["desktop.exe", "--background"]):
            self.assertTrue(self.bg.start_hidden())
        self.assertTrue(self.bg.hide())
        self.gui.CreateWindow.assert_called_once()
        self.gui.FindWindow.return_value = 777
        self.assertTrue(background.restore_existing())
        self.gui.PostMessage.assert_called_once_with(777, background.RESTORE_MESSAGE, 0, 0)
        self.bg.tray._message(777, background.RESTORE_MESSAGE, 0, 0)
        self.bg.close()
        self.gui.DestroyWindow.assert_called_once_with(777)
        self.assertEqual(self.gui.Shell_NotifyIcon.call_args, call(2, (777, 1)))
        self.root.deiconify.assert_called_once()
        self.quit.assert_not_called()

    def test_left_click_restores_right_click_menu_quits_explicitly(self):
        self.assertTrue(self.bg.hide())
        self.bg.tray._message(777, background.TRAY_MESSAGE, 1, self.con.WM_LBUTTONUP)
        self.assertIsNone(self.bg.tray)
        self.quit.assert_not_called()
        self.assertTrue(self.bg.hide())
        self.bg.tray._message(777, background.TRAY_MESSAGE, 1, self.con.WM_RBUTTONUP)
        self.gui.TrackPopupMenu.assert_called_once()
        self.gui.DestroyMenu.assert_called_once()
        self.bg.tray._message(777, self.con.WM_COMMAND, 2, 0)
        self.quit.assert_called_once()
        self.assertIsNone(self.bg.tray)

    def test_taskbar_restart_readds_icon_or_shows_window(self):
        self.assertTrue(self.bg.hide())
        self.bg.tray._message(777, 50001, 0, 0)
        self.assertEqual(self.gui.Shell_NotifyIcon.call_count, 2)
        self.gui.Shell_NotifyIcon.side_effect = OSError()
        self.bg.tray._message(777, 50001, 0, 0)
        self.root.deiconify.assert_called_once()
        self.gui.UnregisterClass.assert_called_once()

    def test_missing_tray_or_platform_never_withdraws(self):
        with patch.dict(sys.modules, {"win32gui": None}):
            self.assertFalse(self.bg.hide())
            self.assertFalse(background.restore_existing())
        self.gui.Shell_NotifyIcon.side_effect = OSError()
        self.assertFalse(self.bg.hide())
        self.gui.DestroyWindow.assert_called_once()
        with patch.object(background, "WINDOWS", False):
            self.assertFalse(self.bg.hide())
            self.assertFalse(background.restore_existing())
        self.root.withdraw.assert_not_called()
