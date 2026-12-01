import configparser
import ctypes
import queue
import gc
import json
import sys
import threading
import tkinter as tk
import time
import traceback
import unittest
from contextlib import contextmanager
from itertools import combinations, product
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import YanziHelper as app
import dd_lifecycle as lifecycle
from app_config import DEFAULTS, MOUSE_TRIGGER_FIELDS, TARGET_MODES, key_label, yun_flow_settings
from dd_device import DDDeviceController
from dd_lifecycle import DDDriverSession
from macro_engine import FlowTargets


def tearDownModule():
    # Finalize destroyed Tk fixtures on their owning thread before worker tests.
    gc.collect()


class AppIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.patches = [patch.object(app, "load_config", return_value=dict(DEFAULTS)),
                        patch.object(app, "save_config"), patch.object(app, "play_sound"),
                        patch.object(app.messagebox, "showerror"),
                        patch.object(app, "exit_reminder_disabled", return_value=False),
                        patch.object(app, "ask_exit_restart_reminder", return_value=False)]
        self.loaded, self.save, self.sound, self.error, _, self.exit_reminder = [item.start() for item in self.patches]
        self.driver = MagicMock()
        self.ui = app.YanziHelper(self.root, self.driver, start_listener=False)
        self.root.update_idletasks()

    def tearDown(self):
        if self.ui.engine and not self.ui.closed:
            self.ui.engine.close()
        self.ui.hook.close()
        try:
            if self.ui.poll_id is not None:
                self.root.after_cancel(self.ui.poll_id)
            self.root.destroy()
        except tk.TclError:
            pass
        for item in reversed(self.patches):
            item.stop()

    def drain(self):
        self.root.after_cancel(self.ui.poll_id)
        self.ui.poll_events()

    def wait_for_ui(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.005)
        self.assertTrue(predicate())

    @contextmanager
    def managed_dd_session(self, *, install=False, bind_error=None, bind_release=None, missing_device=False,
                           pending_disable=False):
        operations, guardians, errors = [], [], []
        trace = []
        entered = threading.Event()
        release = threading.Event()
        running = pending_disable

        def snapshot():
            if missing_device:
                return {"service_state": 1, "devices": []}
            return {"service_state": 4 if running else 1,
                    "devices": [{"instance": "DD-test", "started": running, "problem": 0 if running else 22,
                                 "configured_disabled": pending_disable or not running}]}

        def enable(instance):
            nonlocal running
            operations.append("enable")
            entered.set()
            if not release.wait(2):
                raise AssertionError("test did not release fake device startup")
            running = True

        def disable(instance):
            nonlocal running
            operations.append("disable")
            running = False

        def installer(directory, confirm, *, locked_handles, before_install):
            if not install:
                return True
            if not confirm() or not before_install():
                return False
            enable("DD-test")  # The fake vendor installer publishes a running device.
            return True

        backend = SimpleNamespace(snapshot=snapshot, enable=enable, disable=disable)
        controller = DDDeviceController(backend, timeout=0)
        handles = MagicMock()
        handles.birth.return_value = 99
        handles.alive.return_value = True

        write_state, read_state = lifecycle.write_state, lifecycle.read_state
        request_stop = DDDriverSession.request_stop

        def record_write(path, **state):
            try:
                write_state(path, **state)
            except OSError as exc:
                trace.append(("write failed", path.name, state.get("phase"), repr(exc), getattr(exc, "winerror", None)))
                raise
            trace.append(("write", path.name, state))

        def record_read(path):
            try:
                return read_state(path)
            except lifecycle.DeviceError as exc:
                cause = exc.__cause__
                trace.append(("read failed", path.name, str(exc), repr(cause), getattr(cause, "winerror", None)))
                raise

        def record_stop(session):
            trace.append(("stop requested", [frame.name for frame in traceback.extract_stack(limit=5)[:-1]]))
            return request_stop(session)

        def launch(command, *, env, **kwargs):
            pid, birth, folder, report, driver = command[command.index("--dd-guardian") + 1:]
            folder = Path(folder)
            process = SimpleNamespace(returncode=None)
            process.poll = lambda: process.returncode

            def run():
                try:
                    with patch.dict(lifecycle.os.environ, {lifecycle.INSTALL_APPROVAL_ENV: env[lifecycle.INSTALL_APPROVAL_ENV]}):
                        process.returncode = lifecycle.run_guardian(int(pid), int(birth), folder, Path(report), Path(driver))
                except Exception as exc:
                    errors.append(exc)
                    process.returncode = 1

            thread = threading.Thread(target=run, daemon=True)
            guardians.append((folder, thread))
            thread.start()
            return process

        def bind(path):
            operations.append("bind")
            if bind_release is not None and not bind_release.wait(2):
                raise AssertionError("test did not release fake DLL startup")
            if bind_error is not None and operations.count("bind") == 1:
                raise bind_error
            return self.driver

        self.ui.manage_dd = True
        self.ui.dd = None
        self.driver.close.side_effect = lambda: operations.append("dll-close")
        with TemporaryDirectory() as directory, \
                patch.object(app, "APP_DIR", Path(directory)), patch.object(app, "DD_DLL", Path(__file__)), \
                patch.object(app, "PyDD", side_effect=bind), patch.object(lifecycle, "ProcessHandles", return_value=handles), \
                patch.object(lifecycle, "DDDeviceController", return_value=controller), \
                patch.object(lifecycle, "_parent_exists", return_value=True), \
                patch.object(lifecycle.subprocess, "Popen", side_effect=launch), \
                patch.object(lifecycle, "write_state", side_effect=record_write), \
                patch.object(lifecycle, "read_state", side_effect=record_read), \
                patch.object(DDDriverSession, "request_stop", record_stop), \
                patch("dd_install.ensure_dd_driver", side_effect=installer):
            report = Path(directory) / "dd-driver-status.json"
            try:
                yield SimpleNamespace(operations=operations, entered=entered, release=release,
                                      guardians=guardians, report=report, trace=trace)
            finally:
                release.set()
                if bind_release is not None:
                    bind_release.set()
                for folder, thread in guardians:
                    if thread.is_alive() and folder.exists():
                        (folder / "stop").touch()
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])

    def test_old_profile_has_no_added_behavior(self):
        self.assertEqual({**DEFAULTS, **yun_flow_settings(DEFAULTS)}, self.ui.collect_config())
        self.assertEqual({"sy_low", "xl_low"}, {k for k in self.ui.key_combos if k.endswith("_low")})
        self.assertIsNone(self.ui.engine)
        self.driver.assert_not_called()

    def assert_yun_flow_timeline(self, view):
        body = view.bodies["yunchang"]
        items = body.find_withtag("yun-flow-path")
        labels = [item for item in items if body.type(item) == "text"]
        self.assertEqual([body.itemcget(item, "text") for item in labels],
                         ["选人", "使用 GCD 技能", "选人", "回雪"])
        positions = [body.coords(item)[1] for item in labels]
        self.assertEqual(positions, sorted(set(positions)))
        track, = [body.coords(item) for item in items if body.type(item) == "line"]
        self.assertEqual(track[0], track[2])
        self.assertEqual(track[1::2], [positions[0], positions[-1]])
        markers = [body.coords(item) for item in items if body.type(item) == "oval"]
        self.assertEqual([((x1 + x2) / 2, (y1 + y2) / 2) for x1, y1, x2, y2 in markers],
                         [(track[0], y) for y in positions])
        for field, row in (("target_before", 0), ("target_after", 2)):
            self.assertEqual(body.coords(view.windows[field])[1], positions[row])
            self.assertGreater(body.bbox(view.windows[field])[0], body.bbox(labels[row])[2])
            widget = view.widgets[field]
            widget.xview_moveto(0)
            self.assertEqual(widget.xview(), (0.0, 1.0), field)

    def test_layout_on_both_pages_at_default_and_small_window_sizes(self):
        self.assertEqual(self.root.title(), f"妍姿助手 {app.APP_VERSION}")
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        view = self.ui.view
        common = {"overlay_settings", "advanced", "status", "yunchang", "feitian", "foreground_guard",
                  "import", "export", "save"}
        fields = set(DEFAULTS) - {"overlay_toggle", "advanced_open", "overlay_opacity", "overlay_position", "school", "foreground_guard", "target_mode", "ally_hx_low"}
        feitian_fields = {key for key in fields if key.startswith("ft_")}
        for size in ("default", "minimum"):
            if size == "minimum":
                self.root.geometry("%dx%d" % self.root.minsize())
                self.root.update()
                self.assertTrue(view.horizontal.winfo_ismapped())
                self.assertTrue(view.vertical.winfo_ismapped())
            for school in ("yunchang", "feitian", "advanced"):
                with self.subTest(size=size, school=school):
                    view.widgets[school].invoke()
                    self.root.update()
                    dedicated = {"sy_low", "xl_low"}
                    expected = common | {
                        "advanced": dedicated | {"advanced_capture_help", "overlay_opacity", "overlay_opacity_value",
                                                  "overlay_toggle", "overlay_opacity_help", "overlay_toggle_help"},
                        "feitian": feitian_fields | {"ft_capture_help", "burst_help", "ft_timing_help"},
                        "yunchang": (fields - feitian_fields - dedicated) | {
                            "capture_help", "keybinding_help", "target_low_key_help", "target_ally_key_help",
                            "timing_help", "wanqing_help", "flow_tab_whack", "flow_tab_hot", "flow_tab_manual",
                            "yun_flow_enabled"},
                    }[school]
                    canvas = view.canvas
                    body = view.bodies[school]
                    if school == "yunchang":
                        self.assert_yun_flow_timeline(view)
                    shown = {key for key, item in view.windows.items()
                             if view.control_surfaces[key] in (canvas, body)
                             and view.control_surfaces[key].itemcget(item, "state") != "hidden"}
                    self.assertEqual(shown, expected)
                    self.assertTrue(str(view.widgets[school].cget("style")).endswith(".Selected.TButton"))
                    self.assertTrue(canvas.itemcget(view.background, "image"))
                    boxes = {key: view.control_bbox(key) for key in shown}
                    x1, y1, x2, y2 = view.art.portrait_box
                    nav_bottom = max(boxes[tab][3] for tab in ("yunchang", "feitian", "advanced"))
                    self.assertGreaterEqual(y1 - nav_bottom, view.px(6))
                    self.assertLessEqual(y2, canvas.winfo_height())
                    self.assertTrue(0 < x1 < x2 < boxes["overlay_settings"][2] + view.px(15))
                    for key, box in boxes.items():
                        widget = view.widgets[key]
                        if widget.winfo_class() in {"TCombobox", "TEntry", "TButton", "TCheckbutton"}:
                            self.assertGreaterEqual(box[3] - box[1], widget.winfo_reqheight(), key)
                        if widget.winfo_class() in {"TButton", "TCheckbutton"}:
                            self.assertGreaterEqual(box[2] - box[0], widget.winfo_reqwidth(), key)
                    for surface, (ox, oy) in ((canvas, (0, 0)), (body, view.displayed_layout.body_bounds[:2])):
                        for item in surface.find_withtag("ink"):
                            if surface.type(item) == "text":
                                x1, y1, x2, y2 = surface.bbox(item)
                                boxes[(surface, item, surface.itemcget(item, "text"))] = x1 + ox, y1 + oy, x2 + ox, y2 + oy
                    _, _, width, height = map(int, canvas.cget("scrollregion").split())
                    for name, (x1, y1, x2, y2) in boxes.items():
                        self.assertTrue(0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height, name)
                    for (name, a), (other, b) in combinations(boxes.items(), 2):
                        self.assertFalse(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3],
                                         f"{name} {a} overlaps {other} {b}")
                    # Canvas unmaps windows that have scrolled completely offscreen.
                    # Every active page control must be fully reachable via the scrollbars.
                    reached = set()
                    for x, y in product((0, 1), repeat=2):
                        canvas.xview_moveto(x)
                        canvas.yview_moveto(y)
                        self.root.update_idletasks()
                        for key in shown:
                            widget = view.widgets[key]
                            x = widget.winfo_rootx() - canvas.winfo_rootx()
                            y = widget.winfo_rooty() - canvas.winfo_rooty()
                            if (widget.winfo_ismapped() and x >= 0 and y >= 0
                                    and x + widget.winfo_width() <= canvas.winfo_width()
                                    and y + widget.winfo_height() <= canvas.winfo_height()):
                                if key not in reached and key in self.ui.key_combos:
                                    original = widget.get()
                                    examples = ("SPACE", "NUM0", key_label("x2")) if key in MOUSE_TRIGGER_FIELDS else ("SPACE", "NUM0")
                                    for value in examples:
                                        widget.set(value)
                                        widget.xview_moveto(0)
                                        self.assertEqual(widget.xview(), (0.0, 1.0), (key, value))
                                    widget.set(original)
                                reached.add(key)
                    self.assertEqual(reached, expected)

    def test_short_high_dpi_startup_keeps_footer_and_navigation_in_view(self):
        root = tk.Tk()
        root.withdraw()
        # Tk rounds the requested scale to its display's millimeter grid.
        # Use the rounded value when calculating the expected client width.
        root.tk.call("tk", "scaling", 2.0)
        from desktop_ui import DEFAULT_SIZE

        expected_width = min(1740, round(float(root.tk.call("tk", "scaling")) * .75 * DEFAULT_SIZE[0]))
        try:
            with patch("desktop_ui.startup_work_area", return_value=((0, 0, 1774, 944), (22, 52))):
                ui = app.YanziHelper(root, self.driver, start_listener=False)
            try:
                self.assertGreater(ui.view.display_scale, ui.view.scale)
                expected_x = (1774 - 22 - expected_width) // 2
                self.assertEqual(root.geometry(), f"{expected_width}x880+{expected_x}+6")
                root.geometry("+30000+30000")
                root.attributes("-alpha", 0)
                root.deiconify()
                root.update()
                self.assertEqual((root.winfo_width(), root.winfo_height()), (expected_width, 880))
                for page in ("yunchang", "feitian", "advanced"):
                    ui.select_school(page)
                    root.update()
                    view = ui.view
                    if page == "yunchang":
                        self.assert_yun_flow_timeline(view)
                    self.assertFalse(view.horizontal.winfo_ismapped())
                    self.assertFalse(view.vertical.winfo_ismapped())
                    switches = {"yunchang": ("yun_flow_enabled", "wanqing"), "feitian": ("ft_use_macro",), "advanced": ()}
                    for field in ("save", "overlay_settings", "foreground_guard", *switches[page]):
                        widget = view.widgets[field]
                        self.assertTrue(widget.winfo_ismapped(), (page, field))
                        self.assertLessEqual(widget.winfo_y() + widget.winfo_height(), 880)
                        self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth(), (page, field))
                        self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight(), (page, field))
            finally:
                root.after_cancel(ui.poll_id)
                ui.hook.close()
        finally:
            root.destroy()

    def test_hover_hints_show_image_or_exact_paths_and_disappear_on_leave(self):
        view = self.ui.view
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        for key, text in (("timing_help", "如果2段回雪卡不准，请调节这里的各项时间延迟"),
                          ("keybinding_help", "快捷键设置方式"),
                          ("target_low_key_help", "快捷键设置-剑心插件集-选择最低血量队友"),
                          ("target_ally_key_help", "快捷键设置-目标选择-选择盟友")):
            badge = view.widgets[key]
            badge.event_generate("<Enter>")
            self.root.update_idletasks()
            labels = view.help_bubble.winfo_children()
            self.assertEqual(labels[0].cget("text"), text)
            self.assertEqual(any(getattr(label, "image", None) for label in labels), key == "keybinding_help")
            badge.event_generate("<Leave>")
            self.assertIsNone(view.help_bubble)

    def test_overlay_only_switches_by_displayed_hotkey_for_both_assistants(self):
        for school in ("yunchang", "feitian"):
            ui = self.ui
            ui.apply_config({**DEFAULTS, "school": school, "overlay_toggle": "z"})
            ui.engine = MagicMock(ready=True)
            ui.toggle_macro()
            self.assertIn("z", ui.hook._state.suppressed)
            before = ui.manual_target
            overlay = ui.overlay
            initial = overlay.surface.itemcget(overlay.mode_text, "text")
            ui.events.put(("press", "z"))
            self.drain()
            self.assertNotEqual(overlay.surface.itemcget(overlay.mode_text, "text"), initial)
            self.assertNotEqual(ui.manual_target, before)
            self.assertEqual(overlay.surface.itemcget(overlay.keycap_text, "text"), "Z")
            self.assertTrue(overlay.heading.cget("text").startswith("飞天助手" if school == "feitian" else "妍姿助手"))
            self.assertIn("常态刷血" if school == "feitian" else "等待触发", overlay.heading.cget("text"))
            for item in (overlay.mode_text, overlay.keycap_text):
                x, y = (int(coord) for coord in overlay.surface.coords(item))
                overlay.surface.event_generate("<ButtonPress-1>", x=x, y=y)
                overlay.surface.event_generate("<ButtonRelease-1>", x=x, y=y)
            self.root.update_idletasks()
            self.assertNotEqual(ui.manual_target, before)
            ui.events.put(("press", "z"))
            self.drain()
            self.assertEqual(ui.manual_target, before)
            ui.toggle_macro()
            self.assertTrue(overlay.stopped)
            self.assertIsNone(overlay.active_step)
            self.assertIn("已停止", overlay.heading.cget("text"))

    def test_overlay_settings_link_can_reveal_opacity_while_running(self):
        ui = self.ui
        ui.engine = MagicMock(ready=True, idle=True)
        self.root.geometry("%dx%d" % self.root.minsize())
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        self.root.focus_force()
        ui.toggle_macro()
        view = ui.view
        view.widgets["overlay_settings"].invoke()
        self.root.update()
        opacity = view.widgets["overlay_opacity"]
        self.assertEqual((view.page, view.school), ("advanced", "yunchang"))
        self.assertEqual(self.root.focus_get(), opacity)
        self.assertTrue(view.widgets["overlay_toggle"].instate(["disabled"]))
        opacity.event_generate("<Left>")
        self.root.update()
        self.assertEqual(ui.overlay.settings()["overlay_opacity"], "99")
        self.assertEqual(view.opacity_text.get(), "99%")
        self.assertAlmostEqual(float(ui.overlay.window.attributes("-alpha")), .99, delta=.01)
        opacity.event_generate("<Tab>")
        self.root.update()
        self.assertEqual(self.root.focus_get(), view.widgets["overlay_toggle_help"])
        self.assertIsNotNone(view.help_bubble)
        view.widgets["yunchang"].invoke()
        self.assertEqual(view.page, "yunchang")
        self.assertTrue(view.widgets["feitian"].instate(["disabled"]))

    @unittest.skipUnless(sys.platform == "win32", "checks the native Windows window region")
    def test_overlay_native_shell_uses_rounded_region(self):
        from ctypes import wintypes

        overlay = self.ui.overlay
        overlay.window.attributes("-alpha", 0)
        overlay.show(("选盟友", "上元", "回雪"), False, "运行中", 1, hotkey="x1",
                     flow_label="铺 HoT", flow_labels=("铺 HoT", "手动目标"))
        self.root.update()
        self.assertEqual(overlay.surface.itemcget(overlay.keycap_text, "text"), key_label("x1"))
        user32 = ctypes.WinDLL("user32")
        gdi32 = ctypes.WinDLL("gdi32")
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE]
        gdi32.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        gdi32.CreateRectRgn.restype = wintypes.HANDLE
        gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
        gdi32.PtInRegion.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
        hwnd = user32.GetAncestor(overlay.window.winfo_id(), 2)
        region = gdi32.CreateRectRgn(0, 0, 0, 0)
        try:
            self.assertEqual(user32.GetWindowRgn(hwnd, region), 3)
            self.assertFalse(gdi32.PtInRegion(region, 0, 0))
            self.assertTrue(gdi32.PtInRegion(region, overlay.window.winfo_width() // 2, 5))
        finally:
            gdi32.DeleteObject(region)

    def test_overlay_restores_only_reachable_titles_on_current_monitors(self):
        overlay = self.ui.overlay
        primary = (0, 32, 1920, 1080)
        secondary = (-1280, -400, 0, 624)
        for stored, expected, saved in (
                ("", "+24+112", ""), ("bad", "+24+112", ""),
                ("200,100", "+200+100", "200,100"),
                ("-700,-180", "+-700+-180", "-700,-180"),
                ("-900,800", "+24+112", ""), ("1905,200", "+24+112", ""),
                ("300,-30", "+24+112", ""), ("9000,120", "+24+112", "")):
            with self.subTest(stored=stored), patch.object(overlay, "_work_areas", return_value=[primary, secondary]):
                overlay.hide()
                overlay.apply_settings({**DEFAULTS, "overlay_position": stored})
                overlay.show(["回雪"], False, "运行中")
                self.root.update_idletasks()
                self.assertTrue(overlay.window.geometry().endswith(expected), overlay.window.geometry())
                self.assertEqual(overlay.settings()["overlay_position"], saved)
        with patch.object(overlay, "_work_areas", return_value=[primary]):
            overlay.apply_settings({**DEFAULTS, "overlay_position": "-700,-180"})
            self.assertEqual(overlay.settings()["overlay_position"], "")

    def test_overlay_tracks_dispatched_slots_and_handoff(self):
        ui = self.ui
        ui.engine = MagicMock()
        ui.active_config = {**DEFAULTS, "target_before": "lowest", "target_after": "lowest",
                            "target_low_key": "f5"}
        for step in (0, 1, 2, 3):
            ui.engine.overlay_state.return_value = ("e", "3", ("e", step), step == 3)
            ui.refresh_overlay_progress()
            self.assertEqual(ui.overlay.active_step, step)
        self.assertTrue(ui.overlay.protection_glow.items)
        self.assertIn("回雪二段保护", ui.overlay.heading.cget("text"))
        self.assertIn("翔舞", ui.overlay.heading.cget("text"))
        ui.engine.overlay_state.return_value = (None, None, None, False)
        ui.refresh_overlay_progress()
        self.assertFalse(ui.overlay.protection_glow.items)
        self.assertIsNone(ui.overlay.active_step)
        self.assertIsNone(ui.overlay.animation)

    def test_feitian_overlay_handles_periodic_cast_and_manual_target_slots(self):
        ui = self.ui
        ui.engine = MagicMock()
        ui.active_config = {**DEFAULTS, "school": "feitian", "ft_plant": "p"}
        ui.ft_plant_timer = None
        ui.start_feitian_phase(1)
        ui.engine.overlay_state.return_value = ("feitian-1", None, ("feitian-1", -1), False)
        ui.refresh_overlay_progress()
        self.assertEqual(ui.overlay.last_flow[ui.overlay.active_step], "迷仙引梦")
        ui.manual_target = True
        ui.selection_keys = (DEFAULTS["ft_target_key"],)
        ui.update_overlay()
        self.assertEqual(ui.overlay.last_flow[ui.overlay.active_step], "迷仙引梦")
        ui.overlay.hide()
        self.assertIsNone(ui.overlay.animation)

    def test_sidebar_cannot_switch_a_running_profile(self):
        self.ui.engine = MagicMock(ready=True, idle=True)
        view = self.ui.view
        for school, other in (("yunchang", "feitian"), ("feitian", "yunchang")):
            view.widgets[school].invoke()
            self.ui.toggle_macro()
            self.assertTrue(self.ui.macro_enabled)
            self.assertTrue(view.widgets[other].instate(["disabled"]))
            view.widgets[other].invoke()
            self.assertEqual(self.ui.collect_config()["school"], school)
            self.ui.toggle_macro()
            self.assertFalse(view.widgets[other].instate(["disabled"]))
            view.widgets[other].invoke()
            self.assertEqual(self.ui.collect_config()["school"], other)

    def test_mode_and_extra_keys_round_trip(self):
        data = {**DEFAULTS, "target_mode": "ally", "target_low_key": "f5", "target_ally_key": "tab",
                "sy_low": "z", "xl_low": "x", "ally_hx_low": "1"}
        self.ui.apply_config(data)
        self.assertEqual(self.ui.collect_config(), {**data, **yun_flow_settings(data)})
        self.ui.view.widgets["flow_tab_hot"].invoke()
        self.assertEqual(self.ui.view.widgets["target_before"].get(), TARGET_MODES["ally"])
        self.assertEqual(self.ui.view.widgets["target_after"].get(), TARGET_MODES["lowest"])

    def test_yun_flow_tabs_keep_independent_edits_and_one_flow_enabled(self):
        ui = self.ui
        ui.apply_config({**DEFAULTS, "yun_whack_enabled": "1", "yun_hot_enabled": "1", "yun_manual_enabled": "1",
                         "target_low_key": "f5", "target_ally_key": "tab"})
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        view, widgets = ui.view, ui.view.widgets
        layout = view.displayed_layout
        check = widgets["yun_flow_enabled"]
        active = ui.yun_flow_id
        widgets["flow_tab_whack"].invoke()
        widgets["target_before"].set("沿用目标")
        widgets["flow_tab_hot"].invoke()
        widgets["target_after"].set(TARGET_MODES["ally"])
        widgets["target_after"].event_generate("<<ComboboxSelected>>")
        self.assertEqual(view.flow_settings["yun_hot_after"], "ally")
        check.invoke()
        widgets["flow_tab_whack"].invoke()
        self.assertEqual(widgets["target_before"].get(), "沿用目标")
        self.assertEqual(ui.yun_flow_id, active)
        check.invoke()
        widgets["flow_tab_manual"].invoke()
        self.assertTrue(widgets["target_before"].instate(["disabled"]))
        self.assertEqual(widgets["target_before"].get(), "手动选人")
        self.assertTrue(widgets["target_after"].instate(["disabled"]))
        self.assertEqual(widgets["target_after"].get(), "沿用目标")
        self.assert_yun_flow_timeline(view)
        check.invoke()
        data = ui.collect_config()
        self.assertEqual([data[f"yun_{flow}_enabled"] for flow in ("whack", "hot", "manual")], ["0", "0", "1"])
        self.assertTrue(view.flow_enabled.get())
        self.assertIn("至少启用一个流程", ui.status_label.cget("text"))
        self.assertEqual(data["yun_whack_before"], "none")
        self.assertEqual(data["yun_hot_after"], "ally")
        for flow, expected in (("whack", ("f10", "f5", "f11")), ("hot", ("tab", "f10", "tab", "f11")),
                               ("manual", ("f10", "f11"))):
            steps, _, _ = app.action_for(data, data["sy1"], flow_id=flow)
            self.assertEqual(tuple(key for key, _ in steps), expected, flow)
        widgets["flow_tab_hot"].invoke()
        self.assertEqual(widgets["target_after"].get(), TARGET_MODES["ally"])
        self.assertTrue(widgets["target_after"].instate(["readonly", "!disabled"]))
        self.root.update()
        self.assertIs(view.displayed_layout, layout)
        self.assert_yun_flow_timeline(view)

    def test_switches_preserve_page_theme_and_config_after_layout_warms(self):
        ui, root = self.ui, self.root
        view, widgets = ui.view, ui.view.widgets
        ui.apply_config({**DEFAULTS, "wanqing": "1", "ft_use_macro": "1", "foreground_guard": "1",
                         "yun_whack_enabled": "1", "yun_hot_enabled": "0", "yun_manual_enabled": "1"})
        root.attributes("-alpha", 0)
        root.deiconify()
        root.update()
        self.wait_for_ui(lambda: len(view.layouts) == 4)
        cached_layouts = view.layouts.copy()
        guard = widgets["foreground_guard"]
        switches = {"yunchang": ("yun_flow_enabled", "wanqing"), "feitian": ("ft_use_macro",), "advanced": ()}
        for school in ("yunchang", "feitian", "yunchang"):
            for page in (school, "advanced"):
                with self.subTest(page=page, palette=school):
                    ui.select_school(page)
                    root.update()
                    self.assertIs(view.displayed_layout, cached_layouts[page, school])
                    for name in ("foreground_guard", *switches[page]):
                        widget = widgets[name]
                        self.assertEqual(widget.cget("style"), view.switch_styles[school])
                        self.assertTrue(widget.instate(("selected", "!disabled")))
                    ui.set_all_state(False)
                    for name in ("foreground_guard", *switches[page]):
                        self.assertTrue(widgets[name].instate(("selected", "disabled")))
                        widgets[name].invoke()
                        self.assertTrue(widgets[name].instate(("selected", "disabled")))
                    ui.set_all_state(True)
                    self.assertTrue(guard.instate(("selected", "!disabled")))
        self.assertEqual(len(set(view.switch_styles.values())), 2)
        ui.select_school("yunchang")
        root.update()
        for flow, selected in (("whack", True), ("hot", False), ("manual", True)):
            widgets[f"flow_tab_{flow}"].invoke()
            self.assertEqual(widgets["yun_flow_enabled"].instate(("selected",)), selected)

    def test_switch_track_label_and_keyboard_toggle_same_live_setting(self):
        ui, root = self.ui, self.root
        root.attributes("-alpha", 0)
        root.deiconify()
        root.update()
        root.focus_force()

        def click_part(widget, part):
            y = widget.winfo_height() // 2
            matches = [x for x in range(widget.winfo_width()) if widget.identify(x, y).endswith(part)]
            self.assertTrue(matches, (widget.cget("text"), part))
            x = matches[len(matches) // 2]
            widget.event_generate("<ButtonPress-1>", x=x, y=y)
            widget.event_generate("<ButtonRelease-1>", x=x, y=y)

        for page, name in (("yunchang", "wanqing"), ("feitian", "ft_use_macro"), ("advanced", "foreground_guard")):
            with self.subTest(page=page, field=name):
                ui.select_school(page)
                root.update()
                switch = ui.view.widgets[name]
                self.assertEqual(ui.collect_config()[name], "0")
                click_part(switch, ".indicator")
                self.assertTrue(switch.instate(("selected",)))
                self.assertEqual(ui.collect_config()[name], "1")
                click_part(switch, "label")
                self.assertTrue(switch.instate(("!selected",)))
                self.assertEqual(ui.collect_config()[name], "0")
                switch.focus_set()
                root.update()
                self.assertIs(root.focus_get(), switch)
                switch.event_generate("<space>")
                self.assertTrue(switch.instate(("selected",)))
                self.assertEqual(ui.collect_config()[name], "1")
                if name == "ft_use_macro":
                    self.assertTrue(ui.cb_ft_macro_key.instate(("readonly", "!disabled")))
                ui.set_all_state(False)
                click_part(switch, ".indicator")
                self.assertTrue(switch.instate(("selected", "disabled")))
                self.assertEqual(ui.collect_config()[name], "1")
                ui.set_all_state(True)

    def test_overlay_warms_hidden_and_updates_segments_when_stopped(self):
        ui = self.ui
        overlay = ui.overlay
        self.wait_for_ui(lambda: ui.prepared_overlay is not None)
        self.assertEqual(overlay.window.state(), "withdrawn")
        self.assertIsNotNone(overlay.plate_key)
        flow_mode = overlay.mode_plate
        ui.engine = MagicMock(ready=True, idle=True)
        ui.toggle_macro()
        self.assertIs(overlay.mode_plate, flow_mode)
        ui.toggle_macro()
        for flow in ("whack", "hot"):
            widget = ui.view.widgets[f"flow_tab_{flow}"]
            widget.invoke()
            check = ui.view.widgets["yun_flow_enabled"]
            if not ui.view.flow_enabled.get():
                check.invoke()
        self.assertEqual(overlay.last_mode[0], ("打地鼠", "铺 HoT", "手动目标"))
        self.assertEqual(overlay.surface.itemcget(overlay.keycap_text, "text"), "未绑定")
        self.assertTrue(overlay.stopped)
        ui.select_school("feitian")
        self.assertEqual(overlay.last_mode[:2], (("自动目标", "手动目标"), "自动目标"))

    def test_navigation_keeps_latest_request_and_reuses_warm_pages(self):
        self.root.geometry("1160x716+30000+30000")
        self.root.deiconify()
        self.root.update()
        view = self.ui.view
        self.wait_for_ui(lambda: len(view.layouts) == 4)
        with patch.object(view, "_display_layout", wraps=view._display_layout) as display:
            self.ui.select_school("feitian")
            self.ui.select_school("advanced")
            self.ui.select_school("yunchang")
            self.ui.select_school("advanced")
            self.root.update()
            selected = view.layouts[("advanced", "yunchang")]
            display.assert_called_once_with(selected)
            self.assertIs(view.displayed_layout, selected)
        old_size = view.layout_size
        self.root.geometry("1040x690")
        self.root.update()
        self.assertNotEqual(view.layout_size, old_size)
        self.assertNotIn(selected, view.layouts.values())
        self.wait_for_ui(lambda: len(view.layouts) == 4)

    def test_advanced_page_roundtrip_keeps_active_school_and_dedicated_keys(self):
        self.ui.select_school("feitian")
        self.ui.select_school("advanced")
        self.ui.cb_sy_low.set("Z")
        cfg = self.ui.collect_config()
        self.assertEqual((cfg["school"], cfg["advanced_open"]), ("feitian", "1"))
        self.ui.select_school("yunchang")
        self.ui.apply_config(cfg)
        self.assertEqual((self.ui.view.school, self.ui.view.page), ("feitian", "advanced"))
        self.assertEqual(self.ui.cb_sy_low.get(), "Z")
        self.assertNotIn("low_timing", self.ui.view.widgets)

    def test_selected_timing_is_used_for_repeated_lowest_target_on_a_held_key(self):
        self.ui.apply_config({**DEFAULTS, "target_mode": "lowest", "target_low_key": "f5",
                              "delay_ms": "0", "target_delay_ms": "0", "loop_interval_s": "0.05"})
        timing = self.ui.view.widgets["target_after"]
        self.ui.view.widgets["target_before"].set("沿用目标")
        timing.set(TARGET_MODES["lowest"])
        self.ui.toggle_macro()
        self.assertTrue(timing.instate(["disabled"]))
        self.ui.events.put(("press", "e"))
        self.drain()
        deadline = time.monotonic() + 2
        while self.driver.key_press.call_count < 6 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.ui.events.put(("release", "e"))
        self.drain()
        keys = [call.args[0] for call in self.driver.key_press.call_args_list]
        self.assertEqual(keys[:6], ["f10", "f5", "f11"] * 2)
        deadline = time.monotonic() + 2
        while not self.ui.engine.idle and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(self.ui.engine.idle)
        self.ui.toggle_macro()
        self.assertTrue(timing.instate(["readonly", "!disabled"]))

    def test_feitian_loop_burst_and_manual_confirmations(self):
        self.ui.apply_config({**DEFAULTS, "school": "feitian", "ft_loop_ms": "20", "ft_burst_ms": "20"})
        def press(key):
            self.ui.events.put(("press", key))
            self.drain()

        def wait_until(predicate):
            deadline = time.monotonic() + 2
            while not predicate() and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(predicate())

        def keys():
            return [call.args[0] for call in self.driver.key_press.call_args_list]

        press("f3")
        wait_until(lambda: len(keys()) >= 4)
        self.assertEqual(keys()[:4], ["f10", "f11", "f12", "f10"])
        press("f4")
        press("f5")
        wait_until(lambda: self.ui.engine.idle)
        self.assertEqual(keys()[-3:], ["f1", "1", "2"])
        press("f5")
        wait_until(lambda: self.ui.engine.idle)
        self.assertEqual(keys()[-3:], ["3", "4", "5"])
        press("f5")
        wait_until(lambda: keys()[-1] == "f12")
        press("f3")
        self.assertFalse(self.ui.macro_enabled)

    def test_burst_group_preserves_both_stages_when_switching_macro_mode(self):
        config = {**DEFAULTS, "school": "feitian", "ft_self": "f2", "ft_snake": "a",
                  "ft_scorpion": "b", "ft_sacrifice": "c", "ft_nuwa": "d", "ft_butterfly": "e",
                  "ft_macro_key": "g"}
        self.ui.apply_config(config)
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        view = self.ui.view
        canvas = view.bodies["feitian"]
        labels = [canvas.itemcget(item, "text") for item in canvas.find_withtag("ink")
                  if canvas.type(item) == "text"]
        for name in ("爆发流程", "召宠", "献祭召蝶", "选择自己", "灵蛇引", "圣蝎引", "蛊虫献祭", "女娲补天", "碧蝶引"):
            self.assertEqual(labels.count(name), 1, name)
        manual_fields = ("ft_snake", "ft_scorpion", "ft_sacrifice", "ft_nuwa", "ft_butterfly")
        for macro in (True, False):
            view.widgets["ft_use_macro"].invoke()
            for field in manual_fields:
                self.assertEqual(view.widgets[field].instate(["disabled"]), macro, field)
            self.assertTrue(view.widgets["ft_self"].instate(["readonly", "!disabled"]))
            self.assertEqual(view.widgets["ft_macro_key"].instate(["disabled"]), not macro)
            self.assertEqual(self.ui.collect_config(), {**config, **yun_flow_settings(config),
                                                        "ft_use_macro": str(int(macro))})

    def test_feitian_overdue_plant_waits_for_resume_and_fires_once(self):
        self.ui.apply_config({**DEFAULTS, "school": "feitian", "ft_plant": "g", "ft_burst_ms": "10"})
        self.ui.toggle_macro()
        timer = self.ui.ft_plant_timer
        deadline = time.monotonic() + 2
        while self.driver.key_press.call_count < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual([call.args for call in self.driver.key_press.call_args_list][:2], [("g",), ("f10",)])
        self.assertAlmostEqual(timer.due_at - time.monotonic(), 20, delta=1)
        self.driver.key_press.reset_mock()
        self.ui.feitian_press("f4")

        def wait_idle():
            deadline = time.monotonic() + 2
            while not self.ui.engine.idle and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(self.ui.engine.idle)

        wait_idle()
        timer.due_at = time.monotonic() - 60
        self.ui.feitian_press("f5")
        wait_idle()
        self.assertNotIn(("g",), [call.args for call in self.driver.key_press.call_args_list])
        self.driver.key_press.reset_mock()
        self.ui.feitian_press("f5")
        deadline = time.monotonic() + 2
        while self.driver.key_press.call_count < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual([call.args for call in self.driver.key_press.call_args_list][:2], [("g",), ("f10",)])
        self.assertAlmostEqual(timer.due_at - time.monotonic(), 20, delta=1)

    def test_distinct_burst_keys_keep_the_selected_branch(self):
        cfg = {**DEFAULTS, "school": "feitian", "ft_cw_begin": "f6", "ft_weapon": "8", "ft_shengshou": "9"}
        self.ui.apply_config(cfg)
        engine = self.ui.engine = MagicMock()
        engine.idle = engine.ready = True
        self.ui.toggle_macro()
        self.assertIn("f6", self.ui.hook._state.suppressed)
        for trigger, other in (("f6", "f4"), ("f4", "f6")):
            self.ui.feitian_press(trigger)
            self.ui.feitian_press(other)
            self.assertEqual(self.ui.ft_phase, 2)
            engine.idle = False
            self.ui.feitian_press(trigger)
            self.assertEqual(self.ui.ft_phase, 2)
            engine.idle = True
            self.ui.feitian_press(trigger)
            self.assertEqual(self.ui.ft_phase, 3)
            self.ui.feitian_press(trigger)
            if trigger == "f6":
                self.assertEqual(self.ui.ft_phase, 4)
                keys = [key for key, _ in engine.submit.call_args.args[1]]
                self.assertEqual(keys, ["8", "f12"] + ["9", "f10", "f11", "f12"] * 4)
                self.drain()
            self.assertEqual(self.ui.ft_phase, 1)

    def test_game_macro_mode_retries_and_confirms_each_branch(self):
        cfg = {**DEFAULTS, "school": "feitian", "ft_cw_begin": "f6", "ft_weapon": "8",
               "ft_shengshou": "9", "ft_use_macro": "1", "ft_macro_key": DEFAULTS["ft_snake"]}
        self.ui.apply_config(cfg)
        self.assertEqual(self.ui.collect_config(), {**cfg, **yun_flow_settings(cfg)})
        engine = self.ui.engine = MagicMock()
        engine.idle = engine.ready = True
        self.ui.toggle_macro()
        for key, phase in (("f4", 1), ("f6", 4)):
            for _ in range(2):
                self.ui.feitian_press(key)
                self.assertEqual(self.ui.ft_phase, "game_macro")
                steps = engine.submit.call_args.args[1]
                self.assertEqual([k for k, _ in steps], ["f1"] + [cfg["ft_macro_key"]] * 11)
            self.ui.feitian_press("f5")
            self.assertEqual(self.ui.ft_phase, phase)

    def test_enable_opens_hid_dll_and_close_releases_it(self):
        self.ui.dd = None
        with patch.object(app, "PyDD", return_value=self.driver) as factory:
            self.ui.save_current_config()
            factory.assert_not_called()
            self.ui.toggle_macro()
            factory.assert_called_once_with(app.DD_DLL)
            self.assertTrue(self.ui.macro_enabled)
            self.assertEqual(str(self.ui.cb_sy_low.cget("state")), "disabled")
            self.ui.toggle_macro()
            self.ui.on_close()
            self.assertTrue(self.ui.closed)
            self.driver.close.assert_called_once_with()

    def test_invalid_enable_does_not_load_driver(self):
        self.ui.dd = None
        self.ui.cb_sy_low.set(DEFAULTS["sy1"])
        with patch.object(app, "PyDD") as factory:
            self.ui.toggle_macro()
            factory.assert_not_called()
        self.assertFalse(self.ui.macro_enabled)
        self.error.assert_called_once()

    def test_managed_dd_starts_after_valid_enable_and_is_reused_when_toggled(self):
        self.ui.manage_dd = True
        self.ui.dd = None
        session = MagicMock()
        session.poll_startup.side_effect = [{}, {"phase": "ready"}]
        with patch.object(app, "DD_DLL", Path(__file__)), \
                patch.object(app, "DDDriverSession", return_value=session) as guardian, \
                patch.object(app, "PyDD", return_value=self.driver) as dll:
            self.ui.cb_sy_low.set(DEFAULTS["sy1"])
            self.ui.toggle_macro()
            guardian.assert_not_called()
            self.ui.apply_config(DEFAULTS)
            self.ui.save_current_config()
            guardian.assert_not_called()
            self.ui.toggle_macro()
            session.begin.assert_called_once_with()
            self.assertFalse(self.ui.macro_enabled)
            self.drain()
            dll.assert_not_called()
            deadline = time.monotonic() + 1
            while not self.ui.macro_enabled and time.monotonic() < deadline:
                self.drain()
                time.sleep(.002)
            self.assertTrue(self.ui.macro_enabled)
            dll.assert_called_once_with(Path(__file__))
            self.ui.toggle_macro()
            self.assertFalse(self.ui.macro_enabled)
            session.close.assert_not_called()
            self.ui.toggle_macro()
            self.assertTrue(self.ui.macro_enabled)
            session.begin.assert_called_once_with()
            dll.assert_called_once()
            self.ui.on_close()
        session.close.assert_called_once_with()
        self.driver.close.assert_called_once_with()

    def test_relaunch_binds_running_dd_and_keeps_the_pending_disable_on_exit(self):
        with self.managed_dd_session(pending_disable=True) as device:
            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.ui.macro_enabled)
            self.assertEqual(device.operations, ["bind"])
            ready = lifecycle.read_state(device.report)
            self.assertEqual(ready["phase"], "ready")
            self.assertTrue(ready["reused_running_device"])
            self.assertTrue(ready["snapshot"]["devices"][0]["configured_disabled"])
            self.error.assert_not_called()
            self.ui.on_close()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertEqual(device.operations, ["bind", "dll-close"])
            stopped = lifecycle.read_state(device.report)
            self.assertEqual(stopped["phase"], "restart_required")
            self.assertEqual(stopped["snapshot"], ready["snapshot"])
            self.exit_reminder.assert_called_once()
            self.assertIn("再次使用", self.exit_reminder.call_args.args[1])
            self.error.assert_not_called()

    def test_relaunch_rejects_failed_dd_handshake_without_enabling_input(self):
        error = app.DDInitializationError("DD_btn(0) 返回 0")
        with self.managed_dd_session(pending_disable=True, bind_error=error) as device:
            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.error.called)
            self.assertIn("DD_btn(0)", self.error.call_args.args[1])
            self.assertFalse(self.ui.macro_enabled)
            self.assertIsNone(self.ui.engine)
            self.assertEqual(device.operations, ["bind"])
            self.driver.key_press.assert_not_called()
            self.ui.on_close()
            self.wait_for_ui(lambda: self.ui.closed)

    def test_managed_device_stays_owned_across_preparing_focus_loss_toggles_and_pages(self):
        foreground = [(101, 2)]
        self.ui.foreground_guard = app.ForegroundGuard(lambda: foreground[0], own_pid=1)
        self.ui.apply_config({**DEFAULTS, "foreground_guard": "1"})
        with self.managed_dd_session() as device:
            self.ui.toggle_macro()
            self.wait_for_ui(device.entered.is_set)
            session = self.ui.device_session
            self.ui.toggle_macro()
            self.assertIsNone(self.ui.pending_enable_config)

            foreground[0] = (102, 2)
            self.ui.toggle_macro()
            self.drain()
            self.assertIsNotNone(self.ui.pending_enable_config)
            self.assertIs(self.ui.device_session, session)
            self.assertEqual(device.operations, ["enable"])

            foreground[0] = (103, 2)
            self.drain()
            self.assertIsNone(self.ui.pending_enable_config)
            self.assertFalse((session.folder / "stop").exists())
            device.release.set()
            self.wait_for_ui(lambda: not self.ui.device_starting)
            self.assertFalse(self.ui.macro_enabled)
            self.assertIsNone(self.ui.dd)
            self.assertEqual(device.operations, ["enable"])

            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.ui.macro_enabled)
            for _ in range(2):
                self.ui.toggle_macro()
                self.ui.select_school("feitian")
                self.assertEqual(self.ui.view.page, "feitian")
                self.ui.select_school("yunchang")
                self.ui.toggle_macro()
                self.assertTrue(self.ui.macro_enabled)
            foreground[0] = (104, 2)
            self.drain()
            self.assertFalse(self.ui.macro_enabled)
            self.assertEqual(device.operations, ["enable", "bind"])
            self.assertEqual(len(device.guardians), 1)
            self.assertFalse((session.folder / "stop").exists())
            self.driver.key_press.assert_not_called()

            self.ui.on_close()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertEqual(device.operations, ["enable", "bind", "dll-close", "disable"])
            self.assertEqual(lifecycle.read_state(device.report)["phase"], "stopped")

    def test_exiting_during_device_startup_stops_once_without_binding_or_output(self):
        with self.managed_dd_session() as device:
            self.ui.toggle_macro()
            self.wait_for_ui(device.entered.is_set)
            session = self.ui.device_session
            self.ui.on_close()
            self.assertFalse(self.ui.closed)
            self.assertTrue((session.folder / "stop").exists())
            self.assertEqual(device.operations, ["enable"])
            device.release.set()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertEqual(device.operations, ["enable", "disable"])
            self.assertEqual(lifecycle.read_state(device.report)["phase"], "stopped")
        self.driver.key_press.assert_not_called()

    def test_pausing_approved_install_leaves_ready_device_until_exit(self):
        read_text = lifecycle._read_state_text
        sharing_conflicts = []

        def read_during_publication(path):
            raw = read_text(path)
            if path.name == "state.json" and json.loads(raw).get("phase") == "ready" and not sharing_conflicts:
                sharing_conflicts.append(path)
                conflict = PermissionError("state.json replacement in progress")
                conflict.winerror = 32
                raise conflict
            return raw

        with self.managed_dd_session(install=True) as device, \
                patch.object(app.messagebox, "askyesno", return_value=True) as confirm, \
                patch.object(lifecycle, "_read_state_text", side_effect=read_during_publication):
            self.ui.toggle_macro()
            self.wait_for_ui(device.entered.is_set)
            confirm.assert_called_once()
            session = self.ui.device_session
            self.ui.toggle_macro()
            self.assertIsNone(self.ui.pending_enable_config)
            self.assertFalse((session.folder / "stop").exists())
            device.release.set()
            self.wait_for_ui(lambda: not self.ui.device_starting)
            self.assertIs(self.ui.device_session, session, device.trace)
            self.assertEqual(device.operations, ["enable"], device.trace)
            self.assertEqual(sharing_conflicts, [session.folder / "state.json"])
            self.assertFalse(session.stop_requested)
            self.assertFalse(self.ui.macro_enabled)

            self.ui.on_close()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertEqual(device.operations, ["enable", "disable"])
        self.driver.key_press.assert_not_called()

    def test_retry_after_clean_dll_binding_failure_reuses_ready_guardian(self):
        error = app.DDInitializationError("模拟 DD 认证失败")
        with self.managed_dd_session(bind_error=error) as device:
            device.release.set()
            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.error.called)
            self.assertIn("模拟 DD 认证失败", self.error.call_args.args[1])
            self.assertFalse(self.ui.macro_enabled)
            session = self.ui.device_session
            self.assertIsNotNone(session)
            self.assertFalse((session.folder / "stop").exists())
            self.assertEqual(device.operations, ["enable", "bind"])

            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.ui.macro_enabled)
            self.assertIs(self.ui.device_session, session)
            self.assertEqual(len(device.guardians), 1)
            self.assertEqual(device.operations, ["enable", "bind", "bind"])
            self.ui.on_close()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertEqual(device.operations, ["enable", "bind", "bind", "dll-close", "disable"])

    def test_unreleased_dll_after_binding_failure_is_closed_before_device_stop(self):
        error = app.DDInitializationError("模拟 DLL 清理失败", cleanup_driver=self.driver)
        with self.managed_dd_session(bind_error=error) as device:
            device.release.set()
            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertIn("模拟 DLL 清理失败", self.error.call_args.args[1])
            self.assertEqual(device.operations, ["enable", "bind", "dll-close", "disable"])
        self.driver.key_press.assert_not_called()

    def test_stop_already_queued_before_install_confirmation_suppresses_the_dialog(self):
        with self.managed_dd_session(install=True) as device, patch.object(app.messagebox, "askyesno") as confirm:
            self.ui.toggle_macro()
            session = self.ui.device_session
            deadline = time.monotonic() + 1
            while lifecycle.read_state(session.folder / "state.json").get("phase") != "confirm_install":
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
            self.ui.events.put(("press", DEFAULTS["toggle"]))
            self.drain()
            self.wait_for_ui(lambda: self.ui.device_session is None)
            confirm.assert_not_called()
            self.assertFalse(session.install_requested)
            self.assertEqual(device.operations, [])

    def test_pausing_before_missing_device_result_does_not_show_stale_error(self):
        with self.managed_dd_session(missing_device=True) as device:
            self.ui.toggle_macro()
            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.ui.device_session is None)
            self.assertFalse(self.ui.macro_enabled)
            self.assertEqual(device.operations, [])
            self.assertEqual(lifecycle.read_state(device.report)["phase"], "failed")
            self.error.assert_not_called()

    def test_queued_stop_prevents_ready_dll_from_starting_feitian_output(self):
        self.ui.select_school("feitian")
        release = threading.Event()
        with self.managed_dd_session(bind_release=release) as device:
            device.release.set()
            self.ui.toggle_macro()
            self.wait_for_ui(lambda: self.ui.dd_binding is not None)
            self.ui.events.put(("press", DEFAULTS["ft_toggle"]))
            release.set()
            self.wait_for_ui(lambda: self.ui.dd_binding is None)
            self.assertFalse(self.ui.macro_enabled)
            self.assertIsNone(self.ui.engine)
            self.driver.key_press.assert_not_called()
            self.assertEqual(device.operations, ["enable", "bind"])
            self.ui.on_close()
            self.wait_for_ui(lambda: self.ui.closed)
            self.assertEqual(device.operations, ["enable", "bind", "dll-close", "disable"])

    def test_declined_managed_driver_install_keeps_window_open_and_never_binds_dll(self):
        self.ui.manage_dd = True
        self.ui.dd = None
        session = MagicMock(install_requested=False)
        session.poll_startup.return_value = {"phase": "confirm_install"}
        with patch.object(app, "DD_DLL", Path(__file__)), \
                patch.object(app, "DDDriverSession", return_value=session), \
                patch.object(app.messagebox, "askyesno", return_value=False) as confirm, \
                patch.object(app, "PyDD") as dll:
            self.ui.toggle_macro()
            self.drain()
            self.drain()
        confirm.assert_called_once()
        self.assertEqual(confirm.call_args.kwargs, {"default": "no", "parent": self.root})
        session.approve_install.assert_not_called()
        session.close.assert_called_once_with()
        dll.assert_not_called()
        self.assertFalse(self.ui.macro_enabled)
        self.assertFalse(self.ui.closed)
        self.assertIsNone(self.ui.device_session)

    def test_managed_start_status_distinguishes_pending_stop_install_and_failure(self):
        self.ui.manage_dd = True
        self.ui.dd = None
        observed = {"service": "ddhid63340", "service_state": 4,
                    "devices": [{"instance": r"ROOT\HIDCLASS\0000", "started": True,
                                 "configured_disabled": True, "problem": 0}]}
        cases = (
            (app.EnableRestartRequired("Windows 要求重启（PnPUtil=3010）", snapshot=observed),
             "DD 启用需要重启", "DD 启用需要重启", ("PnPUtil=3010", "ddhid63340", "「重新启动」")),
            (app.RestartRequired("pending disable", snapshot=observed), "DD 停用待完成", "DD 停用待完成",
             ("ddhid63340 服务正在运行（状态 4）", r"ROOT\HIDCLASS\0000 已启动，已标记为禁用",
              "设备问题代码 0", "请保存工作", "「重新启动」", "再次启用妍姿助手", "dd-driver-status.json 的本次记录")),
            (app.InstallationRestartRequired("原厂安装需要重启"), "DD 安装需要重启", "DD 安装需要重启",
             ("原厂安装需要重启",)),
            (app.DDError("模拟初始化失败"), "启动失败", "无法启动", ("模拟初始化失败",)),
        )
        for error, status, title, contents in cases:
            with self.subTest(status=status):
                session = MagicMock(finished=True)
                session.poll_startup.side_effect = error
                self.error.reset_mock()
                with patch.object(app, "DD_DLL", Path(__file__)), \
                        patch.object(app, "DDDriverSession", return_value=session), \
                        patch.object(app, "PyDD") as dll:
                    self.ui.toggle_macro()
                    self.drain()
                    dll.assert_not_called()
                self.assertFalse(self.ui.macro_enabled)
                self.assertEqual(self.ui.status_label.cget("text"), f"● 错误：{status}")
                self.error.assert_called_once()
                actual_title, message = self.error.call_args.args
                self.assertEqual(actual_title, title)
                for content in contents:
                    self.assertIn(content, message)

    def test_start_failure_dialog_discards_hotkeys_before_manual_retry(self):
        self.ui.dd = None

        def show_error(*args, **kwargs):
            self.assertTrue(self.ui.profile_dialog_active)
            self.assertEqual(self.ui.hook._state.toggle, "")
            for down in (True, False):
                _, events = self.ui.hook._state.transition(DEFAULTS["toggle"], down)
                self.assertEqual(events, ())
            self.ui.toggle_macro()
            # Also discard a press already in flight when the dialog opened.
            self.ui.events.put(("press", DEFAULTS["toggle"]))

        self.error.side_effect = show_error
        with patch.object(app, "PyDD", side_effect=[app.DDError("temporary failure"), self.driver]) as factory:
            self.ui.events.put(("press", DEFAULTS["toggle"]))
            self.drain()
            self.assertFalse(self.ui.macro_enabled)
            self.assertIsNone(self.ui.engine)
            self.assertTrue(self.ui.events.empty())
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(self.ui.hook._state.toggle, DEFAULTS["toggle"])
            self.ui.toggle_macro()
            self.assertTrue(self.ui.macro_enabled)
            self.assertEqual(factory.call_count, 2)

    def test_queued_presses_use_snapshot_and_correct_plan(self):
        self.ui.apply_config({**DEFAULTS, "sy_low": "z", "target_low_key": "f5"})
        fake_engine = MagicMock()
        with patch.object(app, "MacroEngine", return_value=fake_engine):
            self.ui.toggle_macro()
        self.ui.events.put(("press", "z"))
        self.ui.events.put(("release", "z"))
        self.drain()
        fake_engine.submit.assert_called_once_with(
            "z", (("f10", 0.0), ("f11", .04)), True, 1.2, wait_for_hx=True, wheel=False,
            flow_targets=FlowTargets({"whack": ("f5", ""), "manual": ("", "")}, .04))
        fake_engine.release.assert_called_once_with("z")

    def test_yunchang_shows_accepted_sequence_until_an_output_error(self):
        self.ui.apply_config({**DEFAULTS, "sy1": "2", "sy2": "num5", "hx2": "num7", "fx1": ""})
        engine = self.ui.engine = MagicMock()
        engine.submit.side_effect = [True, False]
        self.ui.toggle_macro()
        self.ui.events.put(("press", "2"))
        self.drain()
        status = self.ui.status_label.cget("text")
        self.assertIn("已收到 2，已提交 NUM5 → NUM7", status)
        self.ui.events.put(("press", "3"))
        self.drain()
        self.assertEqual(self.ui.status_label.cget("text"), status)
        self.ui.events.put(("error", "按键输出失败"))
        self.ui.events.put(("press", "2"))
        self.drain()
        self.assertEqual(self.ui.status_label.cget("text"), "● 错误：按键输出失败")
        self.assertEqual(engine.submit.call_count, 2)

    def test_worker_error_disables_before_queued_skill(self):
        fake_engine = MagicMock()
        with patch.object(app, "MacroEngine", return_value=fake_engine):
            self.ui.toggle_macro()
        self.ui.events.put(("error", "driver failure"))
        self.ui.events.put(("press", "e"))
        self.drain()
        self.assertFalse(self.ui.macro_enabled)
        fake_engine.stop.assert_called_once()
        fake_engine.submit.assert_not_called()
        self.assertIn("driver failure", self.ui.status_label.cget("text"))

    def test_rapid_toggle_does_not_replay_pending_skill(self):
        fake_engine = MagicMock()
        with patch.object(app, "MacroEngine", return_value=fake_engine):
            self.ui.events.put(("press", "f3"))
            self.ui.events.put(("release", "f3"))
            self.ui.events.put(("press", "f3"))
            self.ui.events.put(("press", "e"))
            self.drain()
        self.assertFalse(self.ui.macro_enabled)
        fake_engine.submit.assert_not_called()

    def test_close_waits_for_worker_before_unloading(self):
        fake_engine = MagicMock()
        fake_engine.close.side_effect = [False, True]
        self.ui.engine = fake_engine
        with patch.object(self.root, "after") as schedule:
            self.ui.on_close()
            self.driver.close.assert_not_called()
            schedule.assert_called_once_with(100, self.ui.finish_close)
        self.ui.finish_close()
        self.assertTrue(self.ui.closed)
        self.driver.close.assert_called_once()

    def test_device_stop_happens_after_dll_release_and_delays_window_close(self):
        session = MagicMock()
        session.close.side_effect = [False, True]
        order = MagicMock()
        order.attach_mock(self.driver.close, "dll_close")
        order.attach_mock(session.close, "device_close")
        self.ui.device_session = session
        with patch.object(self.root, "after") as schedule:
            self.ui.on_close()
            self.assertFalse(self.ui.closed)
            schedule.assert_called_once_with(100, self.ui.finish_close)
        self.assertEqual([call[0] for call in order.mock_calls], ["dll_close", "device_close"])
        self.ui.finish_close()
        self.assertTrue(self.ui.closed)
        self.error.assert_not_called()

    def test_device_stop_failure_is_visible_and_not_an_infinite_exit_loop(self):
        self.ui.device_session = MagicMock()
        self.ui.device_session.close.side_effect = app.DDError("needs reboot")
        self.ui.on_close()
        self.assertTrue(self.ui.closed)
        self.error.assert_called_once()
        self.assertIn("needs reboot", self.error.call_args.args[1])

    def test_device_stop_requiring_restart_displays_exit_reminder(self):
        self.ui.device_session = MagicMock()
        self.ui.device_session.close.side_effect = app.RestartRequired("driver still running")
        self.ui.on_close()
        self.exit_reminder.assert_called_once_with(
            self.root, "driver still running\n如需游玩其他游戏，请先重启电脑，复核 DD 驱动是否已停止。",
            accent=app.PALETTES["yunchang"][0], soft=app.PALETTES["yunchang"][1],
        )
        self.error.assert_not_called()
        self.assertTrue(self.ui.closed)

    def test_missing_stop_directory_exits_after_dll_release_for_guardian_fallback(self):
        with TemporaryDirectory(prefix="yanzi-stop-test-") as folder:
            session = DDDriverSession(Path(folder) / "entry.py", Path(folder) / "report.json")
            session.folder = Path(folder) / "missing-session"
            session.process = MagicMock()
            session.process.poll.return_value = None
            self.ui.device_session = session

            def show_error(*args, **kwargs):
                self.driver.close.assert_called_once()
                self.assertEqual(self.ui.hook._state.toggle, "")

            self.error.side_effect = show_error
            self.ui.on_close()
            self.assertTrue(self.ui.closed)
            self.assertIsNone(self.ui.poll_id)
            self.assertFalse(session.stop_requested)
            self.assertFalse(session.finished)
            self.error.assert_called_once()
            self.assertIn("独立监护", self.error.call_args.args[1])
            self.assertIn("尚未确认", self.error.call_args.args[1])
            session.process.terminate.assert_not_called()
            session.process.kill.assert_not_called()

    def test_save_failure_does_not_skip_cleanup(self):
        self.save.side_effect = OSError("disk full")
        self.ui.on_close()
        self.driver.close.assert_called_once()
        self.assertTrue(self.ui.closed)
        self.error.assert_called_once()

    def test_import_suspends_toggle_and_discards_modal_presses(self):
        imported = {**DEFAULTS, "sy1": "z", "delay_ms": "500"}

        def choose(**kwargs):
            self.assertTrue(self.ui.profile_dialog_active)
            self.assertEqual(self.ui.hook._state.toggle, "")
            self.ui.toggle_macro()
            self.ui.events.put(("press", DEFAULTS["toggle"]))
            self.ui.events.put(("error", "preserve diagnostics"))
            return "profile.ini"

        with patch.object(app.filedialog, "askopenfilename", side_effect=choose), \
                patch.object(app, "read_config_file", return_value=imported):
            self.ui.import_config()
        self.assertFalse(self.ui.macro_enabled)
        self.assertIsNone(self.ui.engine)
        self.assertEqual(self.ui.collect_config(), {**imported, **yun_flow_settings(imported)})
        self.save.assert_called_once_with({**imported, **yun_flow_settings(imported)})
        self.assertEqual(self.ui.hook._state.toggle, DEFAULTS["toggle"])
        self.assertEqual(self.ui.events.get_nowait(), ("error", "preserve diagnostics"))
        self.assertTrue(self.ui.events.empty())

    def test_export_suspends_toggle_and_restores_it_on_cancel(self):
        def choose(**kwargs):
            self.ui.toggle_macro()
            self.ui.events.put(("press", DEFAULTS["toggle"]))
            return ""

        with patch.object(app.filedialog, "asksaveasfilename", side_effect=choose), \
                patch.object(app, "write_config_file") as write:
            self.ui.export_config()
        self.assertFalse(self.ui.macro_enabled)
        self.assertFalse(self.ui.profile_dialog_active)
        self.assertEqual(self.ui.hook._state.toggle, DEFAULTS["toggle"])
        self.assertTrue(self.ui.events.empty())
        write.assert_not_called()

    def test_import_failure_restores_toggle_and_keeps_load_protection(self):
        self.ui.config_load_failed = True

        def show_error(*args, **kwargs):
            self.assertTrue(self.ui.profile_dialog_active)
            self.assertEqual(self.ui.hook._state.toggle, "")
            self.ui.toggle_macro()
            self.ui.events.put(("press", DEFAULTS["toggle"]))

        self.error.side_effect = show_error
        with patch.object(app.filedialog, "askopenfilename", return_value="profile.ini"), \
                patch.object(app, "read_config_file", side_effect=OSError("cannot read")):
            self.ui.import_config()
        self.assertTrue(self.ui.config_load_failed)
        self.assertFalse(self.ui.profile_dialog_active)
        self.assertEqual(self.ui.hook._state.toggle, DEFAULTS["toggle"])
        self.assertIsNone(self.ui.engine)
        self.assertTrue(self.ui.events.empty())
        self.error.assert_called_once()

    def test_save_error_dialog_also_suspends_hotkey(self):
        self.save.side_effect = OSError("disk full")

        def show_error(*args, **kwargs):
            self.assertTrue(self.ui.profile_dialog_active)
            self.ui.toggle_macro()

        self.error.side_effect = show_error
        self.ui.save_current_config()
        self.assertIsNone(self.ui.engine)
        self.assertFalse(self.ui.profile_dialog_active)

    def test_explicit_save_clears_load_failure_protection(self):
        self.ui.config_load_failed = True
        self.ui.save_current_config()
        self.assertFalse(self.ui.config_load_failed)
        self.ui.on_close()
        self.assertEqual(self.save.call_count, 2)

    def test_successful_import_clears_load_failure_protection(self):
        self.ui.config_load_failed = True
        with patch.object(app.filedialog, "askopenfilename", return_value="profile.ini"), \
                patch.object(app, "read_config_file", return_value=dict(DEFAULTS)):
            self.ui.import_config()
        self.assertFalse(self.ui.config_load_failed)

    def test_driver_close_failure_retries_without_destroying_window(self):
        self.driver.close.side_effect = [app.DDError("key up failed"), None]
        with patch.object(self.root, "after") as schedule:
            self.ui.on_close()
            self.assertFalse(self.ui.closed)
            self.assertTrue(self.root.winfo_exists())
            schedule.assert_called_once_with(250, self.ui.finish_close)
            self.assertIn("key up failed", self.ui.status_label.cget("text"))
        self.ui.finish_close()
        self.assertTrue(self.ui.closed)
        self.assertEqual(self.driver.close.call_count, 2)
        self.error.assert_not_called()

    def test_inflight_stop_locks_settings_and_blocks_restart_until_ack(self):
        fake_engine = MagicMock(ready=True, idle=False)
        fake_engine.stop.return_value = False
        with patch.object(app, "MacroEngine", return_value=fake_engine):
            self.ui.toggle_macro()
        self.ui.toggle_macro()
        self.assertFalse(self.ui.macro_enabled)
        self.assertTrue(self.ui.stopping)
        self.assertEqual(str(self.ui.cb_sy1.cget("state")), "disabled")
        self.ui.toggle_macro()
        fake_engine.recover.assert_not_called()
        self.ui.events.put(("stopped", ""))
        self.drain()
        self.assertTrue(self.ui.stopping)
        fake_engine.idle = True
        self.ui.events.put(("stopped", ""))
        self.drain()
        self.assertFalse(self.ui.stopping)
        self.assertEqual(str(self.ui.cb_sy1.cget("state")), "readonly")

    def test_faulted_engine_waits_for_recovery_before_enabling(self):
        fake_engine = MagicMock(ready=False)
        self.ui.engine = fake_engine
        self.ui.toggle_macro()
        fake_engine.recover.assert_called_once()
        self.assertFalse(self.ui.macro_enabled)
        self.assertEqual(self.ui.pending_enable_config, {**DEFAULTS, **yun_flow_settings(DEFAULTS)})
        self.assertEqual(str(self.ui.cb_sy1.cget("state")), "disabled")
        fake_engine.ready = True
        self.ui.events.put(("recovered", ""))
        self.drain()
        self.assertTrue(self.ui.macro_enabled)
        self.assertIsNone(self.ui.pending_enable_config)

    def test_canceled_recovery_ignores_late_notification(self):
        self.ui.engine = MagicMock(ready=False)
        self.ui.toggle_macro()
        self.ui.toggle_macro()
        self.ui.events.put(("recovered", ""))
        self.drain()
        self.assertFalse(self.ui.macro_enabled)
        self.assertIsNone(self.ui.pending_enable_config)

    def test_stale_recovered_event_cannot_enable_an_unready_engine(self):
        fake_engine = MagicMock(ready=False)
        self.ui.engine = fake_engine
        self.ui.toggle_macro()
        self.ui.events.put(("recovered", ""))
        self.drain()
        self.assertFalse(self.ui.macro_enabled)
        self.assertIsNotNone(self.ui.pending_enable_config)
        fake_engine.ready = True
        self.ui.events.put(("recovered", ""))
        self.drain()
        self.assertTrue(self.ui.macro_enabled)

    def test_focus_loss_cancels_pending_recovery(self):
        self.ui.apply_config({**DEFAULTS, "foreground_guard": "1"})
        guard = MagicMock()
        guard.allows_output.return_value = True
        self.ui.foreground_guard = guard
        self.ui.engine = MagicMock(ready=False)
        self.ui.toggle_macro()
        self.assertIsNotNone(self.ui.pending_enable_config)
        guard.allows_output.return_value = False
        self.drain()
        self.assertIsNone(self.ui.pending_enable_config)
        self.ui.engine.ready = True
        self.ui.events.put(("recovered", ""))
        self.drain()
        self.assertFalse(self.ui.macro_enabled)

    def test_foreground_protection_roundtrip_and_focus_loss_stops_output(self):
        cfg = {**DEFAULTS, "foreground_guard": "1"}
        self.ui.apply_config(cfg)
        self.assertEqual(self.ui.collect_config(), {**cfg, **yun_flow_settings(cfg)})
        guard = MagicMock()
        guard.allows_output.return_value = True
        self.ui.foreground_guard = guard
        fake_engine = MagicMock(ready=True)
        with patch.object(app, "MacroEngine", return_value=fake_engine) as factory:
            self.ui.toggle_macro()
        guard.capture.assert_called_once()
        factory.assert_called_once_with(self.driver, self.ui.events, output_allowed=guard.allows_output,
                                            skip_key=self.ui.skip_target_key)
        self.assertTrue(self.ui.macro_enabled)
        guard.allows_output.return_value = False
        self.ui.events.put(("press", DEFAULTS["sy1"]))
        self.drain()
        self.assertFalse(self.ui.macro_enabled)
        fake_engine.submit.assert_not_called()
        fake_engine.stop.assert_called_once()

    def test_foreground_capture_failure_does_not_initialize_driver(self):
        self.ui.apply_config({**DEFAULTS, "foreground_guard": "1"})
        self.ui.dd = None
        with patch.object(self.ui.foreground_guard, "capture", side_effect=ValueError("select game window")), \
                patch.object(app, "PyDD") as factory:
            self.ui.toggle_macro()
        factory.assert_not_called()
        self.assertFalse(self.ui.macro_enabled)
        self.error.assert_called_once()


class ConfigurationLoadFailureTests(unittest.TestCase):
    def test_legacy_profile_gains_missing_fields_and_defaults_to_yanzi(self):
        with TemporaryDirectory(prefix="yanzi-config-test-") as folder:
            bundle, profile = Path(folder) / "bundle.ini", Path(folder) / "config.ini"
            app.write_config_file(bundle, {**DEFAULTS})
            with patch.object(app, "BUNDLED_CONFIG_FILE", bundle), patch.object(app, "CONFIG_FILE", profile):
                self.assertEqual(app.load_config()["advanced_open"], "0")
                self.assertEqual(app.read_config_file(profile), app.load_config())
                profile.write_text("[SETTINGS]\ntarget_mode = lowest\ntarget_low_key = f5\n", encoding="utf-8")
                cfg = app.load_config()
                self.assertEqual(cfg, app.read_config_file(profile))
                self.assertEqual(cfg["school"], "yunchang")
                self.assertNotIn("low_timing", cfg)
                self.assertEqual(app.action_for(cfg, "e")[0], (("f5", 0), ("f10", 0.04), ("f11", 0.04)))

    def test_valid_external_profile_survives_malformed_bundled_defaults(self):
        with TemporaryDirectory(prefix="yanzi-config-test-") as folder:
            bundle, profile = Path(folder) / "bundle.ini", Path(folder) / "config.ini"
            bundle.write_text("[SETTINGS]\ninvalid line\n", encoding="utf-8")
            expected = {**DEFAULTS, "sy1": "z", "delay_ms": "350"}
            app.write_config_file(profile, expected)
            with patch.object(app, "BUNDLED_CONFIG_FILE", bundle), patch.object(app, "CONFIG_FILE", profile):
                self.assertEqual(app.load_config(), {**expected, **yun_flow_settings(expected)})

    def test_malformed_bundle_without_valid_profile_is_not_silently_ignored(self):
        with TemporaryDirectory(prefix="yanzi-config-test-") as folder:
            bundle, profile = Path(folder) / "bundle.ini", Path(folder) / "config.ini"
            bundle.write_text("[SETTINGS]\ninvalid line\n", encoding="utf-8")
            with patch.object(app, "BUNDLED_CONFIG_FILE", bundle), patch.object(app, "CONFIG_FILE", profile):
                with self.assertRaises(configparser.Error):
                    app.load_config()
                self.assertFalse(profile.exists())

    def test_opening_and_closing_malformed_profile_preserves_original_bytes(self):
        with TemporaryDirectory(prefix="yanzi-config-test-") as folder:
            profile = Path(folder) / "config.ini"
            original = b"[SETTINGS]\nsy1 = z\ninvalid line without equals\n"
            profile.write_bytes(original)
            root = tk.Tk()
            root.withdraw()
            ui = None
            try:
                with patch.object(app, "CONFIG_FILE", profile), \
                        patch.object(app, "BUNDLED_CONFIG_FILE", Path(folder) / "missing.ini"), \
                        patch("winsound.PlaySound"), patch.object(app.messagebox, "showerror"):
                    ui = app.YanziHelper(root, MagicMock(), start_listener=False)
                    self.assertTrue(ui.config_load_failed)
                    self.assertIn("读取配置失败", ui.status_label.cget("text"))
                    ui.on_close()
                    self.assertTrue(ui.closed)
                self.assertEqual(profile.read_bytes(), original)
            finally:
                if ui is not None:
                    ui.hook.close()
                if ui is None or not ui.closed:
                    root.destroy()


class MainShutdownTests(unittest.TestCase):
    def test_opening_window_does_not_create_guardian_or_ask_to_install(self):
        root, ui = MagicMock(), MagicMock()
        ui.closed = True
        with patch.object(app.sys, "argv", ["YanziHelper.exe"]), \
                patch.object(app, "ensure_administrator", return_value=True), \
                patch.object(app, "ProcessHandles") as handles, \
                patch.object(app.tk, "Tk", return_value=root), \
                patch.object(app.messagebox, "askyesno", return_value=False) as confirm, \
                patch.object(app, "DDDriverSession") as guardian, \
                patch.object(app, "YanziHelper", return_value=ui) as factory:
            app.main()
        confirm.assert_not_called()
        guardian.assert_not_called()
        factory.assert_called_once_with(root, manage_dd=True)
        root.deiconify.assert_called_once_with()
        root.mainloop.assert_called_once_with()
        lock = handles.return_value.acquire
        lock.assert_called_once_with(app.APP_MUTEX)
        handles.return_value.release.assert_called_once_with(lock.return_value)

    def test_packaged_app_dispatches_guardian_and_checks_without_gui(self):
        for args, target, expected in (
                (["--dd-guardian", "1", "2", "session", "report"], "YanziHelper.run_guardian",
                 (1, 2, Path("session"), Path("report"))),
                (["--dd-guardian", "1", "2", "session", "report", "driver"], "YanziHelper.run_guardian",
                 (1, 2, Path("session"), Path("report"), Path("driver"))),
                (["--dd-lifecycle-check", "report"], "dd_lifecycle_check.run", (Path("report"),)),
                (["--self-test", "report"], "app_selftest.run", (Path("report"),))):
            with self.subTest(args=args), patch.object(app.sys, "argv", ["YanziHelper.exe", *args]), \
                    patch.object(app.sys, "frozen", True, create=True), \
                    patch(target, return_value=7) as run, patch.object(app.tk, "Tk") as root, \
                    patch.object(app, "ensure_administrator") as elevate, \
                    patch.object(app, "DDDriverSession") as session:
                with self.assertRaises(SystemExit) as caught:
                    app.main()
                self.assertEqual(caught.exception.code, 7)
                run.assert_called_once_with(*expected)
                elevate.assert_not_called()
                session.assert_not_called()
                root.assert_not_called()

    def test_main_requests_stop_for_existing_session_on_early_mainloop_exit(self):
        for mainloop_error in (None, RuntimeError("original mainloop failure")):
            with self.subTest(mainloop_error=mainloop_error):
                root, session, ui = MagicMock(), MagicMock(), MagicMock()
                root.mainloop.side_effect = mainloop_error
                session.request_stop.side_effect = app.StopRequestError("IPC unavailable")
                ui.closed = False
                ui.dd_binding = None
                ui.device_session = session
                ui.hook.close.return_value = True
                ui.engine.close.return_value = True
                with patch.object(app.sys, "argv", ["YanziHelper.py"]), \
                        patch.object(app, "ensure_administrator", return_value=True) as elevate, \
                        patch.object(app, "ProcessHandles"), \
                        patch.object(app, "DDDriverSession") as guardian, \
                        patch.object(app.tk, "Tk", return_value=root), \
                        patch.object(app, "YanziHelper", return_value=ui) as factory:
                    if mainloop_error is None:
                        app.main()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "original mainloop failure"):
                            app.main()
                elevate.assert_called_once_with()
                guardian.assert_not_called()
                factory.assert_called_once_with(root, manage_dd=True)
                session.request_stop.assert_called_once_with()
                ui.hook.close.assert_called_once()
                ui.engine.close.assert_called_once()
                ui.dd.close.assert_called_once()

    def test_existing_instance_prevents_a_second_hook_and_macro_worker(self):
        with patch.object(app.sys, "argv", ["YanziHelper.py"]), \
                patch.object(app, "ensure_administrator", return_value=True), \
                patch.object(app, "ProcessHandles") as handles, \
                patch.object(app.tk, "Tk") as root, \
                patch.object(app.messagebox, "showerror") as error, \
                patch.object(app, "YanziHelper") as factory:
            handles.return_value.acquire.side_effect = app.DDError("another instance is active")
            app.main()
        factory.assert_not_called()
        root.assert_not_called()
        error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
