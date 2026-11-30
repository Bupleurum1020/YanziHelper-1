import gc
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

import YanziHelper as app
from app_config import DEFAULTS, TARGET_MODES


def tearDownModule():
    # Finalize destroyed Tk fixtures on their owning thread before worker tests.
    gc.collect()


class ShortcutDropdownTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(app, "load_config", return_value=dict(DEFAULTS)):
            self.ui = app.YanziHelper(self.root, MagicMock(), start_listener=False)
        self.root.update_idletasks()

    def tearDown(self):
        if self.ui.closed:
            return
        if self.ui.poll_id is not None:
            self.root.after_cancel(self.ui.poll_id)
        self.root.destroy()

    def test_shortcuts_use_readonly_dropdowns_without_recording(self):
        for box in self.ui.key_combos.values():
            self.assertTrue(box.instate(["readonly"]) or box.instate(["disabled"]))
            self.assertFalse(box.bind("<Double-Button-1>"))
            self.assertFalse(box.bind("<KeyPress>"))

    def test_all_main_settings_contribute_to_one_save_reminder(self):
        ui = self.ui
        self.assertFalse(ui.view.save_dirty)
        for entry in ui.entries.values():
            original = entry.get()
            entry.delete(0, "end")
            self.assertTrue(ui.view.save_dirty)
            entry.insert(0, original)
            self.assertFalse(ui.view.save_dirty)
        for field in ("target_before", "target_after"):
            box = ui.view.widgets[field]
            original = box.get()
            box.set(TARGET_MODES["ally"])
            box.event_generate("<<ComboboxSelected>>")
            self.assertTrue(ui.view.save_dirty)
            box.set(original)
            box.event_generate("<<ComboboxSelected>>")
            self.assertFalse(ui.view.save_dirty)
        for field in ("ft_use_macro", "foreground_guard"):
            box = ui.view.widgets[field]
            box.invoke()
            self.assertTrue(ui.view.save_dirty)
            box.invoke()
            self.assertFalse(ui.view.save_dirty)
        ui.view.widgets["overlay_opacity"].set(62)
        self.assertTrue(ui.view.save_dirty)
        ui.foreground_guard_enabled.set(True)
        ui.view.widgets["overlay_opacity"].set(100)
        self.assertTrue(ui.view.save_dirty)
        with patch.object(app, "save_config"):
            ui.save_current_config()
        self.assertFalse(ui.view.save_dirty)
        ui.select_school("feitian")
        self.assertTrue(ui.view.save_dirty)
        ui.select_school("yunchang")
        self.assertFalse(ui.view.save_dirty)
        ui.apply_config({**DEFAULTS, "overlay_opacity": "85", "delay_ms": "70"})
        self.assertFalse(ui.view.save_dirty)

    def test_save_reminder_tracks_shortcuts_across_pages_and_failed_saves(self):
        ui = self.ui
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        def choose(field, value):
            box = ui.key_combos[field]
            box.set(value)
            box.event_generate("<<ComboboxSelected>>")
        choose("toggle", "F6")
        self.assertTrue(ui.view.save_shimmer.items)
        self.assertIsNotNone(ui.view.save_shimmer.track)
        self.assertEqual(str(ui.view.widgets["save"].cget("style")), "Unsaved.TButton")
        self.assertEqual(ui.hook._state.toggle, "f6")
        choose("toggle", "F3")
        self.assertFalse(ui.view.save_shimmer.items)
        self.assertIsNone(ui.view.save_shimmer.track)
        self.assertEqual(str(ui.view.widgets["save"].cget("style")), "Primary.TButton")
        ui.select_school("advanced")
        choose("sy_low", "Z")
        ui.select_school("feitian")
        with patch.object(app.messagebox, "showerror") as error:
            ui.save_current_config()
            error.assert_called_once()
        self.assertTrue(ui.view.save_shimmer.items)
        ui.select_school("yunchang")
        choose("target_low_key", "F5")
        with patch.object(app, "save_config") as save:
            ui.save_current_config()
            save.assert_called_once()
        self.assertFalse(ui.view.save_shimmer.items)
