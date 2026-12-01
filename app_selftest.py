"""Hidden, driver-free smoke checks usable by the packaged executable."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
import traceback
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace


HID_DLL_SHA256 = "01e8db6893cf79e9e7aa3afbee76bea6c4220c4d1a2c63bc2e5b7c109fdb831e"


class _RecordedKeys:
    """Record DD_key calls at the native DLL boundary without sending input."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[str] = []
        self.worker_ids: set[int] = set()
        self.held: set[str] = set()
        self.loaded: list[Path] = []
        self.freed: list[int] = []

    def load(self, path: str):
        from pydd import KEY_CODES
        names = {code: name for name, code in KEY_CODES.items()}
        self.loaded.append(Path(path))

        def button(flag):
            if flag != 0:
                raise AssertionError("unexpected mouse button output")
            return 1

        def key(code, direction):
            self.send(names[code], direction)
            return 1

        def unexpected(*args):
            raise AssertionError("unexpected DD operation")

        return SimpleNamespace(_handle=1, DD_btn=button, DD_key=key, DD_mov=unexpected,
                               DD_movR=unexpected, DD_whl=unexpected, DD_str=unexpected)

    def send(self, key: str, direction: int) -> None:
        with self._lock:
            self.worker_ids.add(threading.get_ident())
            if direction == 2:
                self.held.remove(key)
                self.calls.append(key)
            elif direction == 1:
                if key in self.held:
                    raise RuntimeError("duplicate key down: " + key)
                self.held.add(key)
            else:
                raise AssertionError(f"unexpected DD key direction {direction}")

    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self.calls)


def run(report_path: Path) -> int:
    """Write a UTF-8 JSON PASS/FAIL report and return the process exit code.

    The executable's entry module is preferred so these checks exercise its
    actual class and resources. The static fallback also supports importing
    this function from source and lets the packager discover dependencies.
    Only the bundled/default configuration is read; user profiles are untouched.
    No global hook is installed. PyDD delivers its native calls to an
    in-memory recorder instead of loading a library or changing any device.
    """
    started = time.monotonic()
    deadline = started + 20
    report = {
        "status": "FAIL",
        "frozen": bool(getattr(sys, "frozen", False)),
        "real_driver_loaded": False,
        "real_input_sent": False,
        "global_hook_started": False,
        "checks": [],
    }
    root = ui = None
    recorder = _RecordedKeys()
    patches = []
    dialogs: list[str] = []
    callbacks: list[str] = []
    saved_configs: list[dict] = []

    def patch(owner, name, replacement):
        patches.append((owner, name, getattr(owner, name)))
        setattr(owner, name, replacement)

    def require(condition, message):
        if not condition:
            raise AssertionError(message)

    def check(name, **details):
        report["checks"].append({"name": name, "status": "PASS", **details})

    def forbid_driver(*args, **kwargs):
        raise AssertionError("self-test must not initialize the real DD driver")

    def pump_until(predicate, message):
        while True:
            root.update()
            require(not dialogs, "unexpected error dialog: " + "; ".join(dialogs))
            require(not callbacks, "Tk callback failed: " + "\n".join(callbacks))
            if predicate():
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(message)
            time.sleep(0.002)

    def tap(trigger):
        ui.events.put(("press", trigger))
        ui.events.put(("release", trigger))

    def trace(trigger, expected, label):
        offset = len(recorder.snapshot())
        # Queue a complete tap before the worker can depend on key hold time.
        tap(trigger)
        pump_until(lambda: len(recorder.snapshot()) >= offset + len(expected), label + " timed out")
        actual = recorder.snapshot()[offset:]
        require(actual == expected, f"{label}: expected {expected}, received {actual}")
        check(label, trigger=trigger, keys=actual)

    def overlay_mode():
        return ui.overlay.surface.itemcget(ui.overlay.mode_text, "text")

    def switch_mode(expected):
        tap("v")
        pump_until(lambda: overlay_mode() == expected, "could not switch to " + expected)

    try:
        module = sys.modules.get("__main__")
        if module is None or not hasattr(module, "YanziHelper"):
            import YanziHelper as module
        import tkinter as tk
        import pydd
        from app_config import YUN_FLOW_DEFAULTS, enabled_yun_flows, key_label, yun_flow_settings
        from keyboard_hook import WheelPulse

        config_path = (module.BUNDLED_CONFIG_FILE if report["frozen"]
                       else module.BASE_DIR / "config.example.ini")
        require(config_path.is_file(), "bundled/default configuration missing")
        bundled_config = module.read_config_file(config_path)
        require(bool(bundled_config), "bundled/default configuration has no usable [SETTINGS]")
        bundled_config = module.validate_config(bundled_config)
        with config_path.open("rb") as stream:
            report["bundled_config_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        if report["frozen"]:
            with Path(sys.executable).open("rb") as stream:
                report["executable_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        check("bundled_configuration_valid")
        require(module.DD_DLL == module.RESOURCE_DIR / "ddhid.63340.dll" and module.DD_DLL.is_file(),
                "matching ddhid.63340.dll missing")
        with module.DD_DLL.open("rb") as stream:
            dll_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        require(dll_hash == HID_DLL_SHA256, "incorrect ddhid.63340.dll SHA-256")
        check("matching_hid_dll_bundled_without_loading", sha256=dll_hash)

        patch(module, "load_config", lambda: dict(bundled_config))
        patch(module, "save_config", lambda data: saved_configs.append(dict(data)))
        patch(module, "play_sound", lambda *args, **kwargs: None)
        patch(module, "DDDriverSession", forbid_driver)
        # Replace only PyDD's bindings, leaving ctypes used by Tk and Pillow intact.
        patch(pydd, "ctypes", SimpleNamespace(WinDLL=recorder.load, c_int=pydd.ctypes.c_int,
                                              c_char_p=pydd.ctypes.c_char_p))
        patch(pydd, "_ctypes", SimpleNamespace(FreeLibrary=recorder.freed.append))
        patch(module.messagebox, "showerror", lambda title, message, **kwargs: dialogs.append(f"{title}: {message}"))
        # The normal close path stops asynchronous sounds; keep QA fully quiet.
        try:
            import winsound
        except ImportError:
            winsound = None
        if winsound is not None:
            patch(winsound, "PlaySound", lambda *args, **kwargs: None)

        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = lambda kind, value, tb: callbacks.append(
            "".join(traceback.format_exception(kind, value, tb))
        )
        ui = module.YanziHelper(root, start_listener=False)
        # The production overlay still maps so Tk can check its native surface.
        # Keep those simulated frames outside the visible desktop.
        patch(ui.overlay, "_restore_position", lambda: ui.overlay.window.geometry("+30000+30000"))
        root.update_idletasks()
        require(root.state() == "withdrawn", "self-test unexpectedly displayed its window")
        require(ui.hook._thread is None, "self-test unexpectedly started a keyboard listener")
        from desktop_ui import DEFAULT_SIZE, FLOW_TARGETS
        # A withdrawn root can temporarily request scrollbars before the window
        # manager allocates its client area. Check the requested design viewport.
        width, height = ui.view.canvas.winfo_reqwidth(), ui.view.canvas.winfo_reqheight()
        min_width, min_height = root.minsize()
        max_width = min(round(ui.view.display_scale * DEFAULT_SIZE[0]), root.winfo_screenwidth())
        max_height = min(round(ui.view.display_scale * DEFAULT_SIZE[1]), root.winfo_screenheight())
        require(min_width <= width <= max_width and min_height <= height <= max_height,
                f"requested layout does not fit this display: {width}x{height}")
        require({"sy_low", "xl_low"} <= set(ui.key_combos), "missing dedicated lowest-health controls")
        require("overlay_settings" in ui.view.widgets, "missing overlay settings shortcut")
        require(key_label("wheel_up") in ui.key_combos["sy1"].cget("values")
                and key_label("wheel_up") not in ui.key_combos["sy2"].cget("values"),
                "wheel appeared outside its supported trigger controls")
        require(root.title() == f"妍姿助手 {module.APP_VERSION}", "main window version is missing")
        check("hidden_ui_and_layout", version=module.APP_VERSION, requested_width=width, requested_height=height)

        # Tk must allocate the canvas before the first layout can be drawn.
        root.attributes("-alpha", 0)
        root.deiconify()
        root.update()
        if sys.platform == "win32":
            from ctypes import WinDLL, wintypes

            send_message = WinDLL("user32").SendMessageW
            send_message.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            send_message.restype = wintypes.LPARAM
            window = int(root.wm_frame(), 16)
            wm_geticon = 0x007F
            require(all(send_message(window, wm_geticon, size, 0) for size in (0, 1)),
                    "main window is missing its small or large icon")
            check("main_window_icon")
        flow_canvas = ui.view.bodies["yunchang"]
        flow_steps = ("选人", "使用 GCD 技能", "选人", "回雪")
        for flow, targets in (
            ("whack", (FLOW_TARGETS["lowest"], FLOW_TARGETS["lowest"])),
            ("hot", (FLOW_TARGETS["ally"], FLOW_TARGETS["none"])),
            ("manual", ("手动选人", FLOW_TARGETS["none"])),
        ):
            ui.view.widgets[f"flow_tab_{flow}"].invoke()
            root.update_idletasks()
            require(tuple(flow_canvas.itemcget(item, "text") for item in flow_canvas.find_withtag("yun-flow-path")
                          if flow_canvas.type(item) == "text") == flow_steps, "missing four-step path in " + flow)
            require(tuple(ui.view.widgets[f"target_{stage}"].get() for stage in ("before", "after")) == targets,
                    "unexpected timeline targets in " + flow)
        root.withdraw()
        check("three_tabs_display_four_flow_steps", steps=flow_steps)

        from PIL import ImageTk
        from desktop_ui import PALETTES
        backgrounds = {}
        for school, palette in PALETTES.items():
            scene = ui.view.art.render(school, (180, 120), 40, [(50, 8, 165, 107, 4, .82)], palette[0])
            painted = ImageTk.PhotoImage(scene, master=root)
            require((painted.width(), painted.height()) == scene.size, "Tk could not paint " + school)
            backgrounds[school] = hashlib.sha256(scene.tobytes()).hexdigest()
        require(len(set(backgrounds.values())) == 2, "the two schools painted identical backgrounds")
        check("bundled_page_backgrounds", rendered_sha256=backgrounds)

        for filename in ("start.wav", "stop.wav"):
            with wave.open(str(module.RESOURCE_DIR / filename), "rb") as sound:
                require(sound.getcomptype() == "NONE", filename + " is not PCM audio")
                require(sound.getnframes() > 0 and sound.getnchannels() > 0,
                        filename + " contains no audio frames")
        check("bundled_pcm_sounds_without_playback")
        require(ui.collect_config() == bundled_config, "first-run settings differ from the bundled template")
        require(ui.view.collect_yun_flow_settings() == YUN_FLOW_DEFAULTS, "first-run flow defaults changed")
        require(ui.dd is None and ui.engine is None and not recorder.loaded,
                "opening settings unexpectedly initialized keyboard output")
        check("first_run_uses_manual_target")
        with ui.profile_dialog():
            require(ui.hook._state.toggle == "", "file dialog did not suspend the hotkey")
            ui.toggle_macro()
            ui.events.put(("press", module.DEFAULTS["toggle"]))
        require(not ui.macro_enabled and ui.engine is None, "file dialog enabled macro output")
        require(ui.events.empty(), "file dialog left a delayed enable event")
        check("profile_dialog_blocks_hotkey_reentry")
        ui.toggle_macro()
        require(ui.macro_enabled, "first-run settings failed to enable")
        require(type(ui.dd) is pydd.PyDD and recorder.loaded == [module.DD_DLL],
                "normal entry point did not open the HID 63340 library through PyDD")
        dd = ui.dd
        report["input_backend"] = type(ui.dd).__name__
        check("dd_keyboard_backend")
        trace("e", ["f10", "f11"], "first_run_upper_hot_without_selection")
        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "first-run macro did not finish stopping")

        configured = {
            **module.DEFAULTS,
            "overlay_toggle": "v",
            "sy_low": "z",
            "xl_low": "x",
            "target_mode": "ally",
            "target_low_key": "f5",
            "target_ally_key": "tab",
            "ally_hx_low": "1",
            "wanqing": "1",
            "delay_ms": "5",
            "target_delay_ms": "5",
            "loop_interval_s": ".08",
        }
        ui.apply_config(configured)
        require(ui.collect_config() == {**configured, **yun_flow_settings(configured)}, "legacy settings failed UI roundtrip")
        require(enabled_yun_flows(ui.collect_config()) == ("hot", "manual"), "legacy profile lost its automatic flow")
        ui.view.widgets["flow_tab_hot"].invoke()
        require(ui.view.widgets["target_after"].get() == FLOW_TARGETS["lowest"], "legacy targeting migration failed")
        check("legacy_targeting_migrates_to_hot_and_manual")
        ui.toggle_macro()
        require(ui.macro_enabled, "new settings failed to enable")
        trace("z", ["f5", "f10", "f11"], "lowest_upper_hot_overrides_ally_mode")
        trace("x", ["f5", "f9", "f11"], "lowest_dance_hot_overrides_ally_mode")
        trace("e", ["tab", "f10", "f5", "f11"], "ally_upper_hot_then_lowest_hx")
        trace("3", ["tab", "f9", "f5", "f11"], "ally_dance_hot_then_lowest_hx")
        trace("2", ["f7", "f11"], "wanqing_keeps_current_target")
        pump_until(lambda: ui.overlay.last_flow[0] == "保留目标", "overlay did not show actual late-target selection")
        require("已提交 F7 → F11" in ui.status_label.cget("text"), "late-target flow status included unsent selection keys")
        check("wanqing_status_matches_dispatched_keys")
        trace("2", ["tab", "f7", "f5", "f11"], "next_fengxiu_resumes_selection")
        require(ui.overlay.window.state() != "withdrawn", "running overlay hidden")
        require(ui.overlay.heading.cget("text").startswith("妍姿助手"), "wrong Yunchang overlay title")
        require(ui.overlay.surface.itemcget(ui.overlay.keycap_text, "text") == "V", "Yunchang overlay keycap mismatch")
        switch_mode("手动目标")
        trace("e", ["f10", "f11"], "manual_target_skips_both_slots")
        trace("r", ["f8", "f11"], "manual_wangmu_then_hx")
        switch_mode("铺 HoT")
        trace("e", ["tab", "f10", "f5", "f11"], "automatic_target_restored")
        trace("r", ["tab", "f8", "f5", "f11"], "wangmu_then_hx")
        suppressed, watched = module.hotkey_sets(ui.active_config)
        require("q" not in suppressed | watched, "direct HX was intercepted")
        require("r" in suppressed and "r" not in watched, "ordinary skill was not intercepted")
        check("mapped_skill_bindings")

        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "Yunchang macro did not finish stopping")
        require(ui.overlay.window.state() != "withdrawn" and "助手已停止" in ui.overlay.heading.cget("text"),
                "stopped overlay should retain its visible status")
        require(ui.overlay.active_step is None, "stopped overlay kept a step highlighted")
        check("overlay_shows_binding_and_stopped_state")
        configured.update(target_before="none", target_after="lowest")
        ui.apply_config(configured)
        ui.toggle_macro()
        trace("e", ["f10", "f5", "f11"], "ordinary_upper_hot_then_lowest_hx")
        trace("x", ["f5", "f9", "f11"], "dedicated_dance_selects_lowest_before_hot")
        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "late targeting did not finish stopping")

        configured.update(target_before="lowest", target_after="lowest")
        ui.apply_config(configured)
        ui.toggle_macro()
        trace("e", ["f5", "f10", "f5", "f11"], "independent_slots_both_lowest")
        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "two-slot targeting did not finish stopping")

        wheel_config = {**configured, "target_before": "none", "target_after": "none",
                        "sy1": "wheel_up", "xl1": "wheel_down", "wm1": "x1", "loop_interval_s": ".25"}
        ui.apply_config(wheel_config)
        require(ui.collect_config() == {**wheel_config, **yun_flow_settings(wheel_config)}, "mouse triggers failed UI roundtrip")
        ui.toggle_macro()
        require(ui.macro_enabled, "mouse trigger settings failed to enable")
        offset = len(recorder.snapshot())
        ui.events.put(("wheel", WheelPulse("wheel_up", time.monotonic(), 1)))
        pump_until(lambda: len(recorder.snapshot()) >= offset + 2 and ui.waiting_hx, "wheel tap did not protect 回雪")
        ui.events.put(("wheel", WheelPulse("wheel_up", time.monotonic(), 1)))
        ui.events.put(("wheel", WheelPulse("wheel_down", time.monotonic(), 1)))
        pump_until(lambda: ui.queued_trigger == "wheel_down", "latest wheel detent did not replace the queued request")
        require(recorder.snapshot()[offset:] == ["f10", "f11"], "queued wheel effect ran before 回雪 protection ended")
        pump_until(lambda: len(recorder.snapshot()) >= offset + 4, "latest wheel detent was not dispatched")
        require(recorder.snapshot()[offset:] == ["f10", "f11", "f9", "f11"], "wheel ran an extra queued round")
        check("wheel_one_shot_latest_handoff", keys=recorder.snapshot()[offset:])
        trace("x1", ["f8", "f11"], "side_button_uses_keyboard_outputs")
        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "mouse trigger checks did not finish stopping")

        three_flows = {**configured, **YUN_FLOW_DEFAULTS,
                       "yun_whack_enabled": "1", "yun_hot_enabled": "1", "yun_manual_enabled": "0",
                       "delay_ms": "300"}
        ui.apply_config(three_flows)
        ui.view.widgets["flow_tab_manual"].invoke()
        ui.view.widgets["yun_flow_enabled"].invoke()
        require(enabled_yun_flows(ui.collect_config()) == ("whack", "hot", "manual"),
                "flow settings did not retain all three switch values")
        require(overlay_mode() == "打地鼠", "stopped flow indicator did not follow the edited profile")
        require(tuple(ui.overlay.surface.itemcget(item, "text") for item in ui.overlay.mode_segments)
                == ("打地鼠", "铺 HoT", "手动目标"), "Yunchang overlay did not show all enabled flows")
        ui.toggle_macro()
        require(ui.macro_enabled, "three-flow Yunchang profile failed to enable")
        trace("e", ["f5", "f10", "f5", "f11"], "whack_preset_selects_lowest_twice")
        offset = len(recorder.snapshot())
        tap("e")
        pump_until(lambda: len(recorder.snapshot()) >= offset + 2, "Yunchang did not reach the GCD step")
        switch_mode("铺 HoT")
        pump_until(lambda: len(recorder.snapshot()) >= offset + 3, "Yunchang did not complete after switching")
        require(recorder.snapshot()[offset:] == ["f5", "f10", "f11"],
                "switching flows did not update the pending selection step")
        check("switch_flow_after_gcd_updates_only_pending_selection", keys=recorder.snapshot()[offset:])
        trace("e", ["tab", "f10", "f11"], "hot_preset_selects_ally_before_gcd")
        switch_mode("手动目标")
        trace("z", ["f10", "f11"], "manual_flow_keeps_target_even_for_dedicated_key")
        switch_mode("打地鼠")
        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "three-flow Yunchang did not finish stopping")

        for flow, next_mode in (("whack", "铺 HoT"), ("hot", "手动目标")):
            ui.view.widgets[f"flow_tab_{flow}"].invoke()
            ui.view.widgets["yun_flow_enabled"].invoke()
            require(overlay_mode() == next_mode, "stopped flow did not advance after disabling " + flow)
        require(ui.overlay.keycap_text is None, "single-flow Yunchang showed a switch-key hint")
        ui.toggle_macro()
        require(ui.macro_enabled and "v" not in ui.hook._state.suppressed,
                "single-flow Yunchang intercepted the configured switch key")
        tap("v")
        trace("e", ["f10", "f11"], "single_flow_does_not_switch")
        require(overlay_mode() == "手动目标", "single-flow mode changed")
        ui.stop_macro()
        pump_until(lambda: not ui.stopping, "single-flow Yunchang did not finish stopping")
        check("single_flow_hides_switch_key_while_stopped")

        configured = {**configured, "school": "feitian", "ft_loop_ms": "50"}
        ui.apply_config(configured)
        offset = len(recorder.snapshot())
        ui.toggle_macro()
        require(ui.macro_enabled, "Feitian settings failed to enable")
        pump_until(lambda: len(recorder.snapshot()) >= offset + 3, "Feitian loop timed out")
        loop_keys = recorder.snapshot()[offset:offset + 3]
        require(loop_keys == ["f10", "f11", "f12"], f"unexpected Feitian loop: {loop_keys}")
        require("飞天助手" in ui.overlay.heading.cget("text") and "常态刷血" in ui.overlay.heading.cget("text"),
                "Feitian overlay title or phase mismatch")
        check("feitian_healing_loop", keys=loop_keys)
        require(tuple(ui.overlay.surface.itemcget(item, "text") for item in ui.overlay.mode_segments)
                == ("自动目标", "手动目标"), "Feitian overlay showed Yunchang flows")
        switch_mode("手动目标")
        offset = len(recorder.snapshot())
        pump_until(lambda: len(recorder.snapshot()) >= offset + 5, "manual Feitian loop timed out")
        require("f12" not in recorder.snapshot()[offset + 1:], "manual Feitian still sent target-selection keys")
        switch_mode("自动目标")
        offset = len(recorder.snapshot())
        pump_until(lambda: "f12" in recorder.snapshot()[offset:], "automatic Feitian did not restore target selection")
        check("feitian_retains_two_target_modes")
        require(len(recorder.worker_ids) == 1, "macro output used more than one worker")
        require(threading.get_ident() not in recorder.worker_ids, "output ran on the Tk thread")
        check("single_output_worker")

        with TemporaryDirectory(prefix="yanzi-selftest-") as folder:
            preferences = Path(folder) / "preferences.ini"
            reminders = []

            def acknowledge_reminder(parent, message, *, accent, soft):
                require(parent is root, "exit reminder did not use the application's window")
                require((accent, soft) == module.PALETTES["feitian"][:2], "exit reminder did not use the current school palette")
                reminders.append(message)
                return True

            patch(module, "LOCAL_PREFERENCES_FILE", preferences)
            patch(module, "ask_exit_restart_reminder", acknowledge_reminder)
            error = module.RestartRequired("模拟 DD 停用需重启")
            ui.show_exit_restart_reminder(error)
            require(preferences.is_file(), "acknowledgement did not save the local preference")
            ui.show_exit_restart_reminder(error)
            require(len(reminders) == 1 and str(error) in reminders[0],
                    "exit reminder no longer shows once before acknowledgement")
        check("exit_restart_reminder_persists_acknowledgement")

        ui.on_close()
        if not ui.closed:
            pump_until(lambda: ui.closed, "application cleanup timed out")
        require(dd.closed and not recorder.held and recorder.freed == [1],
                "application did not finish DD keyboard and library cleanup")
        require(ui.engine.close(timeout=0), "macro worker remains alive after application close")
        require(ui.hook._thread is None, "a global keyboard hook was started")
        require(saved_configs == [{**configured, **yun_flow_settings(configured)}],
                "close did not save the expected in-memory settings")
        require(not dialogs and not callbacks, "unexpected error during close")
        check("clean_exit_without_profile_writes")
        report["status"] = "PASS"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()
    finally:
        try:
            if ui is not None:
                ui.closing = True
                if ui.engine is not None:
                    require(ui.engine.close(timeout=0.2), "self-test worker failed to exit")
                require(ui.hook.close(timeout=0.2), "self-test listener failed to exit")
                if not ui.closed and ui.poll_id is not None:
                    root.after_cancel(ui.poll_id)
            if ui is not None and ui.dd is not None:
                ui.dd.close()
            if root is not None and (ui is None or not ui.closed):
                root.destroy()
        except Exception as exc:
            report["status"] = "FAIL"
            report["cleanup_error"] = f"{type(exc).__name__}: {exc}"
            report["cleanup_traceback"] = traceback.format_exc()
        for owner, name, original in reversed(patches):
            setattr(owner, name, original)

    report["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    report_path = Path(report_path)
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return 1
    return 0 if report["status"] == "PASS" else 1
