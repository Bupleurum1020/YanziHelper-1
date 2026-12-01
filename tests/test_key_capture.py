import ctypes
import gc
import queue
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import YanziHelper as app
from app_config import DEFAULTS, MOUSE_KEY_LABELS, MOUSE_TRIGGER_FIELDS, TARGET_MODES, key_label
from keyboard_hook import (HC_ACTION, KBDLLHOOKSTRUCT, MSLLHOOKSTRUCT, VK_CODES,
                           WM_KEYDOWN, WM_KEYUP, WM_MOUSEWHEEL, WM_XBUTTONDOWN, WM_XBUTTONUP)


def tearDownModule():
    # Finalize destroyed Tk fixtures on their owning thread before worker tests.
    gc.collect()


class ShortcutDropdownTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.root = tk.Tk()
        self.root.withdraw()
        with patch.object(app, "load_config", return_value=dict(DEFAULTS)):
            self.ui = app.YanziHelper(self.root, MagicMock(), start_listener=False)
        self.root.update_idletasks()

    def tearDown(self):
        if self.ui.engine is not None:
            self.assertTrue(self.ui.engine.close())
        if self.ui.closed:
            return
        if self.ui.poll_id is not None:
            self.root.after_cancel(self.ui.poll_id)
        self.ui.key_capture.cancel()
        self.ui.overlay.hide()
        self.root.update_idletasks()
        self.root.destroy()
        self.ui = self.root = None
        gc.collect()

    def test_shortcuts_use_readonly_dropdowns_and_capture_with_role_specific_options(self):
        for field, box in self.ui.key_combos.items():
            self.assertTrue(box.instate(["readonly"]) or box.instate(["disabled"]))
            self.assertTrue(box.bind("<Double-Button-1>"))
            self.assertTrue(box.bind("<KeyPress>"))
            offered = set(box.cget("values")).intersection(MOUSE_KEY_LABELS.values())
            self.assertEqual(offered, set(MOUSE_KEY_LABELS.values()) if field in MOUSE_TRIGGER_FIELDS else set())

    def show_window(self):
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        self.root.focus_force()

    def begin_capture(self, field):
        box = self.ui.key_combos[field]
        event = SimpleNamespace(widget=box, x=5, y=box.winfo_height() // 2)
        self.assertEqual(self.ui.key_capture._double_click(event), "break")
        self.root.update_idletasks()
        self.assertTrue(self.ui.key_capture.active)
        self.assertEqual(self.ui.hook._state.toggle, "")
        return box

    def send_key(self, key, down=True):
        event = KBDLLHOOKSTRUCT(vkCode=VK_CODES[key])
        return self.ui.hook._callback(HC_ACTION, WM_KEYDOWN if down else WM_KEYUP, ctypes.addressof(event))

    def send_mouse(self, message, data):
        event = MSLLHOOKSTRUCT(mouseData=(data & 0xFFFF) << 16)
        return self.ui.hook._mouse_callback(HC_ACTION, message, ctypes.addressof(event))

    def fake_mouse_backend(self):
        user32 = MagicMock()
        user32.GetAsyncKeyState.return_value = 0
        user32.CallNextHookEx.return_value = 99
        self.ui.hook._backend = SimpleNamespace(user32=user32)

    def poll(self):
        self.root.after_cancel(self.ui.poll_id)
        self.ui.poll_events()

    def test_capture_cancel_clear_and_native_dropdown_arrow(self):
        self.show_window()
        box = self.begin_capture("toggle")
        capture = self.ui.key_capture
        self.assertEqual(str(box.cget("style")), "yunchang.Capture.TCombobox")
        self.assertEqual(capture._key_press(SimpleNamespace(widget=box, keycode=27, keysym="Escape")), "break")
        self.assertFalse(capture.active)
        self.assertEqual(box.get(), "F3")
        self.root.update_idletasks()
        arrow_x = next(x for x in range(box.winfo_width()) if "arrow" in box.identify(x, box.winfo_height() // 2))
        event = SimpleNamespace(widget=box, x=arrow_x, y=box.winfo_height() // 2)
        self.assertIsNone(capture._single_click(event))
        self.assertIsNone(capture.pending_id)
        self.begin_capture("toggle")
        key = SimpleNamespace(widget=box, keycode=VK_CODES["space"], keysym="space", state=0)
        self.assertEqual(capture._key_press(key), "break")
        self.assertEqual(capture._key_press(key), "break")
        self.assertEqual(capture._key_release(key), "break")
        self.assertEqual(self.ui.collect_config()["toggle"], "space")
        self.assertTrue(self.ui.view.save_dirty)
        for keysym, keycode in (("BackSpace", 8), ("Delete", 46)):
            self.begin_capture("toggle")
            key = SimpleNamespace(widget=box, keycode=keycode, keysym=keysym, state=0)
            self.assertEqual(capture._key_press(key), "break")
            self.assertEqual(capture._key_release(key), "break")
            self.assertEqual(box.get(), "")

    def test_windows_num_lock_allows_letters_and_preserves_keypad_virtual_keys(self):
        if not self.ui.key_capture.windows:
            self.skipTest("requires Windows Tk virtual-key events")
        self.show_window()
        for value, state in (("e", 0), ("1", 0x8), ("num1", 0x8), ("e", 0x8)):
            with self.subTest(value=value, state=state):
                box = self.begin_capture("toggle")
                box.event_generate("<KeyPress>", keycode=VK_CODES[value], state=state)
                box.event_generate("<KeyRelease>", keycode=VK_CODES[value], state=state)
                self.assertFalse(self.ui.key_capture.active)
                self.assertEqual(self.ui.collect_config()["toggle"], value)

    def test_capture_keeps_rejecting_modified_keys(self):
        self.show_window()
        capture = self.ui.key_capture
        box = self.begin_capture("toggle")
        for windows, states in ((True, (0x9, 0xC, 0x20008)), (False, (0x1, 0x4, 0x8, 0x20000))):
            with patch.object(capture, "windows", windows):
                for state in states:
                    with self.subTest(windows=windows, state=state):
                        event = SimpleNamespace(widget=box, keycode=VK_CODES["e"], keysym="e", state=state)
                        self.assertEqual(capture._key_press(event), "break")
                        self.assertTrue(capture.active)
                        self.assertEqual(box.get(), "F3")

    def test_mouse_capture_is_consumed_and_canceled_on_focus_page_or_profile(self):
        ui = self.ui
        self.show_window()
        self.fake_mouse_backend()
        box = self.begin_capture("toggle")
        self.assertEqual(self.send_mouse(WM_XBUTTONDOWN, 1), 1)
        self.poll()
        self.assertEqual(box.get(), key_label("x1"))
        self.assertEqual(ui.hook._state.toggle, "x1")
        self.assertEqual(self.send_mouse(WM_XBUTTONUP, 1), 1)
        self.assertFalse(ui.macro_enabled)
        self.assertTrue(ui.view.save_dirty)

        box = self.begin_capture("hx1")
        self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 120), 1)
        self.poll()
        self.assertEqual(box.get(), "Q")
        self.assertTrue(ui.key_capture.active)
        ui.key_capture._leave(SimpleNamespace(widget=box))
        self.assertFalse(ui.key_capture.active)

        self.begin_capture("toggle")
        self.send_mouse(WM_XBUTTONDOWN, 1)
        ui.select_school("feitian")
        self.assertFalse(ui.key_capture.active)
        self.assertTrue(ui.events.empty())
        self.send_mouse(WM_XBUTTONUP, 1)
        ui.select_school("yunchang")
        self.begin_capture("toggle")
        self.send_mouse(WM_MOUSEWHEEL, -120)
        with ui.profile_dialog():
            self.assertFalse(ui.key_capture.active)
            self.assertEqual(self.send_mouse(WM_XBUTTONDOWN, 1), 99)
            self.assertEqual(self.send_mouse(WM_XBUTTONUP, 1), 99)
        self.poll()
        self.assertFalse(ui.macro_enabled)
        self.assertEqual(ui.collect_config()["toggle"], "x1")

    def test_wheel_recording_can_bind_toggle_without_activating_it_in_same_gesture(self):
        self.show_window()
        self.fake_mouse_backend()
        box = self.begin_capture("toggle")
        with patch("keyboard_hook.monotonic", side_effect=(1, 1.01, 1.03, 1.05)):
            self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 60), 1)
            self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 300), 1)
            self.poll()
            self.assertEqual(box.get(), key_label("wheel_up"))
            self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 240), 1)
            self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 120), 1)
        self.poll()
        self.assertFalse(self.ui.macro_enabled)
        self.assertTrue(self.ui.events.empty())

    def configure_wheel_skills(self):
        self.fake_mouse_backend()
        outputs = queue.Queue()
        self.ui.dd.key_press.side_effect = outputs.put
        self.ui.apply_config({**DEFAULTS, "sy1": "wheel_up", "xl1": "wheel_down", "fx1": "x1",
                              "delay_ms": "0", "loop_interval_s": ".12"})
        self.ui.toggle_macro()
        self.assertTrue(self.ui.macro_enabled)
        return outputs

    def test_hook_to_engine_preserves_first_and_latest_and_never_holds_wheel(self):
        outputs = self.configure_wheel_skills()
        self.send_mouse(WM_MOUSEWHEEL, 600)
        self.send_key("r")
        self.send_key("r", down=False)
        for _ in range(100):
            self.send_mouse(WM_MOUSEWHEEL, -120)
        self.assertEqual(self.ui.events.qsize(), 4)
        self.poll()
        self.assertEqual([outputs.get(timeout=1) for _ in range(4)], ["f10", "f11", "f9", "f11"])
        with self.assertRaises(queue.Empty):
            outputs.get(timeout=.17)

    def test_delayed_poll_during_protection_only_replays_latest_valid_skill(self):
        outputs = self.configure_wheel_skills()
        self.send_mouse(WM_MOUSEWHEEL, 120)
        self.poll()
        self.assertEqual([outputs.get(timeout=1) for _ in range(2)], ["f10", "f11"])
        self.send_mouse(WM_MOUSEWHEEL, 600)
        self.send_mouse(WM_MOUSEWHEEL, -120)
        self.assertEqual(self.ui.events.qsize(), 2)
        time.sleep(.17)
        self.poll()
        self.assertEqual([outputs.get(timeout=1) for _ in range(2)], ["f9", "f11"])
        with self.assertRaises(queue.Empty):
            outputs.get(timeout=.17)

    def test_later_keyboard_skill_wins_when_tk_misses_wheel_protection_window(self):
        outputs = self.configure_wheel_skills()
        self.send_mouse(WM_MOUSEWHEEL, 120)
        self.poll()
        self.assertEqual([outputs.get(timeout=1) for _ in range(2)], ["f10", "f11"])
        self.send_mouse(WM_MOUSEWHEEL, 240)
        self.send_mouse(WM_MOUSEWHEEL, -120)
        self.send_key("r")
        self.send_key("r", down=False)
        time.sleep(.17)
        self.poll()
        self.assertEqual([outputs.get(timeout=1) for _ in range(2)], ["f8", "f11"])
        with self.assertRaises(queue.Empty):
            outputs.get(timeout=.17)

    def test_x1_repeats_hot_until_physical_release(self):
        self.fake_mouse_backend()
        outputs = queue.Queue()
        self.ui.dd.key_press.side_effect = outputs.put
        self.ui.apply_config({**DEFAULTS, "sy1": "x1", "delay_ms": "0", "loop_interval_s": ".12"})
        self.ui.toggle_macro()
        self.assertEqual(self.send_mouse(WM_XBUTTONDOWN, 1), 1)
        self.assertEqual(self.send_mouse(WM_XBUTTONDOWN, 1), 1)
        self.assertEqual(self.ui.events.qsize(), 1)
        self.poll()
        self.assertEqual([outputs.get(timeout=1) for _ in range(4)], ["f10", "f11", "f10", "f11"])
        self.assertEqual(self.send_mouse(WM_XBUTTONUP, 1), 1)
        self.poll()
        with self.assertRaises(queue.Empty):
            outputs.get(timeout=.17)

    def test_mouse_control_bindings_reach_feitian_and_manual_target_flow(self):
        self.fake_mouse_backend()
        ui = self.ui
        ui.engine = MagicMock()
        ui.apply_config({**DEFAULTS, "school": "feitian", "ft_toggle": "x2", "overlay_toggle": "wheel_up",
                         "ft_begin": "wheel_down", "ft_confirm": "x1"})
        self.assertEqual(self.send_mouse(WM_XBUTTONDOWN, 2), 1)
        self.assertEqual(self.send_mouse(WM_XBUTTONUP, 2), 1)
        self.poll()
        self.assertTrue(ui.macro_enabled)
        self.assertEqual(ui.ft_phase, 1)
        self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 600), 1)
        self.poll()
        self.assertTrue(ui.manual_target)
        self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, -600), 1)
        self.poll()
        self.assertEqual(ui.ft_phase, 2)
        self.assertEqual(self.send_mouse(WM_XBUTTONDOWN, 1), 1)
        self.assertEqual(self.send_mouse(WM_XBUTTONUP, 1), 1)
        self.poll()
        self.assertEqual(ui.ft_phase, 3)
        self.assertEqual([call.args[0] for call in ui.engine.submit.call_args_list],
                         ["feitian-1", "feitian-2", "feitian-3"])

    def test_foreground_stop_discards_wheel_backlog_before_controller_dispatch(self):
        outputs = self.configure_wheel_skills()
        self.send_mouse(WM_MOUSEWHEEL, 240)
        self.assertEqual(self.ui.events.qsize(), 2)
        with patch.object(self.ui.foreground_guard, "allows_output", return_value=False):
            self.poll()
        self.assertFalse(self.ui.macro_enabled)
        self.assertTrue(self.ui.events.empty())
        self.assertTrue(outputs.empty())
        self.assertEqual(self.send_mouse(WM_MOUSEWHEEL, 120), 99)
        self.ui.toggle_macro()
        self.poll()
        self.assertTrue(self.ui.macro_enabled)
        self.assertTrue(outputs.empty())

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
        self.assertEqual(str(ui.view.widgets["save"].cget("style")), "yunchang.Unsaved.TButton")
        self.assertEqual(ui.hook._state.toggle, "f6")
        choose("toggle", "F3")
        self.assertFalse(ui.view.save_shimmer.items)
        self.assertIsNone(ui.view.save_shimmer.track)
        self.assertEqual(str(ui.view.widgets["save"].cget("style")), "yunchang.Primary.TButton")
        ui.select_school("advanced")
        choose("sy_low", "Z")
        ui.select_school("feitian")
        self.root.update()
        with (patch.object(app, "save_config", side_effect=OSError("simulated write failure")),
              patch.object(app.messagebox, "showerror") as error):
            ui.save_current_config()
            error.assert_called_once()
        self.assertTrue(ui.view.save_shimmer.items)
        ui.select_school("yunchang")
        choose("target_low_key", "F5")
        with patch.object(app, "save_config") as save:
            ui.save_current_config()
            save.assert_called_once()
        self.assertFalse(ui.view.save_shimmer.items)
