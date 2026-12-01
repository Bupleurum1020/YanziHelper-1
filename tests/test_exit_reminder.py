import configparser
import tkinter as tk
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import ttk
from unittest.mock import MagicMock, patch

import YanziHelper as app
from exit_reminder import TITLE
from switch_style import switch_style


class ExitReminderTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.profile = folder / "config.ini"
        self.preferences = folder / "local" / "preferences.ini"
        self.enterContext(patch.object(app, "CONFIG_FILE", self.profile))
        self.enterContext(patch.object(app, "LOCAL_PREFERENCES_FILE", self.preferences))
        self.errors = self.enterContext(patch.object(app.messagebox, "showerror"))
        app.write_config_file(self.profile, app.DEFAULTS)

    def close_app(self, *, response=None, error=None, invalid_edit=False, school="yunchang", advanced=False):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(self.destroy, root)
        driver, session = MagicMock(), MagicMock()
        session.close.side_effect = error
        ui = app.YanziHelper(root, driver, start_listener=False, device_session=session)
        ui.view.select(school)
        if advanced:
            ui.view.select("advanced")
        if invalid_edit:
            ui.view.entry_values["delay_ms"].set("无效")
        observed, callback_errors = [], []

        def act_on_reminder():
            dialog = next((widget for widget in root.winfo_children() if isinstance(widget, tk.Toplevel)
                           and widget.winfo_viewable()), None)
            if dialog is None:
                root.after(25, act_on_reminder)
                return
            try:
                self.assertEqual(dialog.title(), TITLE)
                driver.close.assert_called_once_with()
                session.close.assert_called_once_with()
                frame, = dialog.winfo_children()
                check = next(widget for widget in frame.winfo_children() if isinstance(widget, ttk.Checkbutton))
                button = next(widget for widget in frame.winfo_children() if isinstance(widget, ttk.Button))
                self.assertTrue(check.cget("style"))
                observed.append((check.cget("text"), check.instate(("selected",))))
                if response != "unchecked":
                    check.invoke()
                    self.assertTrue(check.instate(("selected",)))
                if response == "dismiss":
                    dialog.tk.call(dialog.protocol("WM_DELETE_WINDOW"))
                else:
                    button.invoke()
            except Exception as exc:
                callback_errors.append(exc)
                dialog.destroy()

        if response is None:
            with patch.object(app, "ask_exit_restart_reminder") as unexpected_dialog:
                ui.on_close()
                unexpected_dialog.assert_not_called()
        else:
            with patch("exit_reminder.switch_style", wraps=switch_style) as themed_switch:
                root.after(50, act_on_reminder)
                ui.on_close()
            if callback_errors:
                raise callback_errors[0]
            themed_switch.assert_called_once()
            colors = themed_switch.call_args.kwargs
            self.assertEqual((colors["accent"], colors["soft"]), app.PALETTES[school][:2])
            self.assertEqual(observed, [("我已知悉，如果玩FPS等其他游戏之前我会自己重启电脑，以后不再提醒我", False)])
        self.assertTrue(ui.closed)
        driver.close.assert_called_once_with()
        session.close.assert_called_once_with()

    @staticmethod
    def destroy(root):
        try:
            root.destroy()
        except tk.TclError:
            pass

    def test_only_confirmed_acknowledgement_is_persisted(self):
        profile_before = self.profile.read_bytes()
        for response in ("unchecked", "dismiss", "checked"):
            with self.subTest(response=response):
                self.close_app(response=response, error=app.RestartRequired("DD 仍在运行"), invalid_edit=True)
                self.assertEqual(self.profile.read_bytes(), profile_before)
                self.assertEqual(self.preferences.exists(), response == "checked")
        self.assertTrue(app.exit_reminder_disabled(self.preferences))

        self.close_app(error=app.RestartRequired("DD 仍在运行"))
        self.assertEqual(self.errors.call_count, 3)
        self.assertTrue(all(call.args[0] == "配置保存失败" for call in self.errors.call_args_list))

    def test_preference_does_not_suppress_independent_close_errors(self):
        app.disable_exit_reminder(self.preferences)
        cases = (
            (app.EnableRestartRequired("无法启用"), "DD 启用需要重启"),
            (app.InstallationRestartRequired("无法安装"), "DD 安装需要重启"),
            (app.StopRequestError("请求失败"), "DD 停用请求未送达"),
            (app.DDError("DD 错误"), "DD 驱动尚未确认停止"),
        )
        for error, title in cases:
            with self.subTest(title=title):
                self.errors.reset_mock()
                self.close_app(error=error)
                self.assertEqual(self.errors.call_args.args[0], title)

    def test_advanced_page_uses_the_current_school_switch_palette(self):
        for school in app.PALETTES:
            with self.subTest(school=school):
                self.close_app(response="unchecked", error=app.RestartRequired("DD 仍在运行"),
                               school=school, advanced=True)
        self.assertFalse(self.preferences.exists())

    def test_normal_exit_never_opens_the_reminder(self):
        self.close_app()
        self.errors.assert_not_called()
        self.assertFalse(self.preferences.exists())

    def test_writing_preference_preserves_other_settings(self):
        self.preferences.parent.mkdir()
        self.preferences.write_text("[PREFERENCES]\nother_setting = keep\n[OTHER]\nvalue = keep too\n", encoding="utf-8")
        app.disable_exit_reminder(self.preferences)
        self.assertTrue(app.exit_reminder_disabled(self.preferences))
        preferences = configparser.ConfigParser()
        preferences.read(self.preferences, encoding="utf-8")
        self.assertEqual(preferences["PREFERENCES"]["other_setting"], "keep")
        self.assertEqual(preferences["OTHER"]["value"], "keep too")

    def test_corrupt_preferences_are_preserved_if_saving_fails(self):
        self.preferences.parent.mkdir()
        original = b"[BROKEN"
        self.preferences.write_bytes(original)
        self.close_app(response="checked", error=app.RestartRequired("DD 仍在运行"))
        self.errors.assert_called_once()
        self.assertEqual(self.errors.call_args.args[0], "保存退出提醒设置失败")
        self.assertEqual(self.preferences.read_bytes(), original)
