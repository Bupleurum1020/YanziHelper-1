from __future__ import annotations

# YH-ORIGIN: Yukki / ssyb | UI-01 | publication trace; see NOTICE.md.
import configparser
import os
import queue
import sys
import threading
import time
import tkinter as tk
from contextlib import contextmanager
from pathlib import Path
from tkinter import filedialog, messagebox

from app_config import (DEFAULTS, FEITIAN_GROUPS, TARGET_MODES, YUN_FLOW_DEFAULTS, YUN_FLOW_LABELS,
                        action_for, cw_finisher, disable_exit_reminder, enabled_yun_flows, exit_reminder_disabled,
                        feitian_steps, hotkey_sets, key_label,
                        next_yun_flow, normalize_key, read_config_file, validate_config, write_config_file,
                        yun_flow_settings, yun_target_keys, yun_target_slots)
from exit_reminder import ask_exit_restart_reminder
from key_capture import KeyCapture
from keyboard_hook import InputEvents, KeyboardHook, WHEEL_KEYS
from desktop_ui import PALETTES, DesktopUI, StatusOverlay, configure_display
from macro_engine import FlowTargets, MacroEngine, PeriodicKey
from pydd import DDError, DDInitializationError, PyDD
from foreground_guard import ForegroundGuard
from dd_lifecycle import APP_MUTEX, DDDriverSession, ProcessHandles, StopRequestError, ensure_administrator, run_guardian
from dd_device import (SERVICE, SERVICE_RUNNING, SERVICE_STOPPED, EnableRestartRequired,
                       InstallationRestartRequired, RestartRequired)

APP_VERSION = "v2.02.5"
BASE_DIR = Path(__file__).resolve().parent
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BASE_DIR
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
CONFIG_FILE = APP_DIR / "config.ini"
LOCAL_PREFERENCES_FILE = (Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
                          / "YanziHelper" / "preferences.ini")
BUNDLED_CONFIG_FILE = RESOURCE_DIR / "config.example.ini"
DD_DLL = RESOURCE_DIR / "ddhid.63340.dll"
COLOR_TITLE, COLOR_STOP, COLOR_RUN = "#654470", "#8b424d", "#246452"
FEITIAN_OVERLAY_STATUS = {1: "常态刷血", 2: "召宠", 3: "献祭并召蝶", 4: "橙武特效与圣手", "game_macro": "游戏宏爆发"}


def load_config():
    if CONFIG_FILE.exists():
        external = read_config_file(CONFIG_FILE)
        cfg = {**DEFAULTS, **external, **yun_flow_settings(external)}
        if cfg.keys() - external.keys():
            write_config_file(CONFIG_FILE, cfg, preserve=True)
        return cfg
    cfg = validate_config(read_config_file(BUNDLED_CONFIG_FILE))
    write_config_file(CONFIG_FILE, cfg)
    return cfg


def save_config(data):
    try:
        write_config_file(CONFIG_FILE, data, preserve=True)
    except (configparser.Error, UnicodeError):
        # A failed load disables autosave; an explicit save/import can repair it.
        write_config_file(CONFIG_FILE, data)


def play_sound(filename):
    path = RESOURCE_DIR / filename
    if path.exists():
        try:
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
        except (RuntimeError, OSError):
            pass


class YanziHelper:
    def __init__(self, root: tk.Tk, dd=None, *, start_listener=True, device_session=None, manage_dd=False):
        self.root, self.dd = root, dd
        self.device_session = device_session
        self.manage_dd = manage_dd
        self.device_starting = False
        self.device_cleanup = False
        self.device_rearm = False
        self.dd_binding = None
        self.device_close_deadline = None
        self.engine = None
        self._feitian_manual_target = False
        self.yun_flow_id = None
        self.yun_progress = None
        self.applying_config = False
        self.prepared_overlay = None
        self.selection_keys = ()
        self.flow_steps = ()
        self.overlay_step = None
        self.waiting_hx = False
        self.overlay_snapshot = None
        self.yun_trigger = None
        self.queued_trigger = None
        self.events = InputEvents()
        self.hook = KeyboardHook(self.events)
        self.foreground_guard = ForegroundGuard()
        self.macro_enabled = self.closing = self.closed = False
        self.profile_dialog_active = False
        self.config_load_failed = False
        self.pending_enable_config = None
        self.stopping = False
        self.stop_error = ""
        self.close_retry_ms = 250
        self.poll_id = None
        self.active_config = dict(DEFAULTS)
        self.all_combos, self.all_entries, self.config_buttons = [], [], []
        self.key_combos, self.entries = {}, {}
        self.cfg = {**DEFAULTS, **YUN_FLOW_DEFAULTS}
        config_error = ""
        try:
            self.cfg = load_config()
        except (OSError, configparser.Error, UnicodeError, ValueError) as exc:
            self.config_load_failed = True
            config_error = f"读取配置失败：{exc}"
        self.overlay = StatusOverlay(root)
        self.overlay.apply_settings(self.cfg)
        root.title(f"妍姿助手 {APP_VERSION}")
        self.view = DesktopUI(self, RESOURCE_DIR)
        # Set the startup geometry before iconbitmap creates the native window.
        root.iconbitmap(str(RESOURCE_DIR / "assets" / "app-icon.ico"))
        self.key_capture = KeyCapture(self)
        for field, box in self.key_combos.items():
            self.key_capture.bind(box, field)
        self.saved_settings = self.collect_config()
        for var in (*self.view.entry_values.values(), self.use_game_macro, self.wanqing, self.foreground_guard_enabled,
                    self.overlay.opacity):
            var.trace_add("write", lambda *_: self.refresh_save_reminder())
        self.overlay.heading.bind("<ButtonRelease-1>", lambda event: self.refresh_save_reminder(), add="+")
        self.refresh_hotkey_cache()
        if start_listener:
            try:
                self.hook.start()
            except OSError as exc:
                self.status_label.config(text=f"● 键鼠钩子启动失败：{exc}", fg=COLOR_STOP)
        if config_error:
            self.status_label.config(text=config_error, fg=COLOR_STOP)
        self.poll_events()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    def select_school(self, school):
        if (school == self.view.page or self.stopping or self.closing or self.profile_dialog_active
                or self.pending_enable_config is not None
                or (self.macro_enabled and school not in ("advanced", self.view.school))):
            return
        self.key_capture.cancel()
        self.view.select(school)
        self.refresh_hotkey_cache(clear_inputs=not self.macro_enabled)

    def update_macro_fields(self):
        macro = self.use_game_macro.get()
        self.cb_ft_macro_key.config(state="readonly" if macro else "disabled")
        for group in FEITIAN_GROUPS[2:]:
            for field, _, _ in group:
                if field != "ft_self":
                    self.key_combos[field].config(state="disabled" if macro else "readonly")

    def set_all_state(self, enable):
        if not enable:
            self.key_capture.cancel()
        self.view.lock_navigation(not enable)
        for combo in self.all_combos:
            combo.config(state="readonly" if enable else "disabled")
        for widget in self.all_entries + self.config_buttons:
            widget.config(state="normal" if enable else "disabled")
        if enable:
            self.update_macro_fields()

    def collect_config(self):
        data = {key: normalize_key(cb.get()) for key, cb in self.key_combos.items()}
        data.update({key: value.get().strip() for key, value in self.view.entry_values.items()})
        data.update(self.overlay.settings())
        data.update(self.view.collect_yun_flow_settings())
        for field in ("target_mode", "ally_hx_low", "target_before", "target_after"):
            data[field] = self.cfg.get(field, DEFAULTS[field])
        data["foreground_guard"] = "1" if self.foreground_guard_enabled.get() else "0"
        data["school"] = self.view.school
        data["wanqing"] = "1" if self.wanqing.get() else "0"
        data["advanced_open"] = "1" if self.view.page == "advanced" else "0"
        data["ft_use_macro"] = "1" if self.use_game_macro.get() else "0"
        return data

    def apply_config(self, data, *, prefer_legacy_auto=False):
        self.key_capture.cancel()
        merged = {**DEFAULTS, **data, **yun_flow_settings(data)}
        self.cfg = merged
        if not self.macro_enabled and (prefer_legacy_auto or not (YUN_FLOW_DEFAULTS.keys() & data.keys())):
            self.yun_flow_id = None
        self.applying_config = True
        try:
            self.overlay.apply_settings(merged)
            self.view.select(merged["school"])
            if merged["advanced_open"] == "1":
                self.view.select("advanced")
            self.use_game_macro.set(merged["ft_use_macro"] == "1")
            self.wanqing.set(merged["wanqing"] == "1")
            self.update_macro_fields()
            for key, cb in self.key_combos.items():
                cb.set(key_label(merged[key]))
            for key, entry in self.entries.items():
                entry.delete(0, tk.END)
                entry.insert(0, merged[key])
            self.view.apply_yun_flow_settings(merged)
            self.foreground_guard_enabled.set(merged["foreground_guard"] == "1")
        finally:
            self.applying_config = False
        self.saved_settings = self.collect_config()
        self.refresh_hotkey_cache(clear_inputs=True)

    def save_current_config(self):
        if self.macro_enabled or self.stopping or self.pending_enable_config is not None or self.closing or self.profile_dialog_active:
            return
        with self.profile_dialog():
            try:
                data = validate_config(self.collect_config())
                save_config(data)
                self.cfg = data
                self.saved_settings = self.collect_config()
                self.config_load_failed = False
            except (ValueError, OSError) as exc:
                messagebox.showerror("保存配置", str(exc), parent=self.root)
                return
            self.status_label.config(text="● 配置已保存", fg=COLOR_TITLE)

    def export_config(self):
        if self.macro_enabled or self.stopping or self.pending_enable_config is not None or self.closing or self.profile_dialog_active:
            return
        with self.profile_dialog():
            try:
                data = validate_config(self.collect_config())
                path = filedialog.asksaveasfilename(title="导出配置", initialdir=str(APP_DIR), initialfile="YanziHelper_profile.ini",
                                                   defaultextension=".ini", filetypes=[("INI 配置文件", "*.ini")], parent=self.root)
                if not path:
                    return
                write_config_file(Path(path), data)
            except (ValueError, OSError) as exc:
                messagebox.showerror("导出配置", str(exc), parent=self.root)
                return
            self.status_label.config(text="● 配置已导出", fg=COLOR_TITLE)

    def import_config(self):
        if self.macro_enabled or self.stopping or self.pending_enable_config is not None or self.closing or self.profile_dialog_active:
            return
        with self.profile_dialog():
            try:
                path = filedialog.askopenfilename(title="导入配置", initialdir=str(APP_DIR), filetypes=[("INI 配置文件", "*.ini")], parent=self.root)
                if not path:
                    return
                data = read_config_file(Path(path))
                if not data:
                    raise ValueError("这个 INI 文件里没有可用的 [SETTINGS] 配置。")
                legacy = not (YUN_FLOW_DEFAULTS.keys() & data.keys())
                data = validate_config(data)
                save_config(data)
                self.apply_config(data, prefer_legacy_auto=legacy)
                self.config_load_failed = False
            except (ValueError, OSError, configparser.Error, UnicodeError) as exc:
                messagebox.showerror("导入配置", str(exc), parent=self.root)
                return
            self.status_label.config(text="● 配置已导入", fg=COLOR_TITLE)

    @contextmanager
    def profile_dialog(self):
        # Yukki / ssyb [UI-02]: suspend toggles while profile dialogs own input.
        # Native file dialogs run a nested event loop. Suspend the global toggle
        # too, so typing a filename cannot enable output or queue a later enable.
        self.profile_dialog_active = True
        self.key_capture.cancel()
        self.refresh_hotkey_cache(clear_inputs=True)
        try:
            yield
        finally:
            self.profile_dialog_active = False
            self.refresh_hotkey_cache(clear_inputs=True)

    def refresh_save_reminder(self):
        current = self.collect_config()
        self.view.mark_settings_changed(not self.closing and current != self.saved_settings)
        self.refresh_stopped_overlay(current)
        return current

    def refresh_hotkey_cache(self, *, clear_inputs=False, clear_wheel=False):
        current = self.refresh_save_reminder()
        cfg = self.active_config if self.macro_enabled else current
        switch_key = self.flow_switch_key(cfg)
        wheel_controls = {switch_key}
        if cfg["school"] == "feitian":
            toggle = cfg["ft_toggle"]
            suppressed, watched = {cfg["ft_begin"], cfg["ft_confirm"]}, set()
            if cfg["ft_cw_begin"]:
                suppressed.add(cfg["ft_cw_begin"])
            wheel_controls.update(suppressed)
        else:
            toggle = cfg["toggle"]
            suppressed, watched = hotkey_sets(cfg)
        if switch_key:
            suppressed.add(switch_key)
        capture = self.key_capture.active
        suspended = self.profile_dialog_active or capture or self.closing
        self.hook.configure("" if suspended else toggle, suppressed, watched,
                            self.macro_enabled and not suspended,
                            capture_mouse=capture and not self.closing and not self.profile_dialog_active,
                            wheel_controls=wheel_controls & WHEEL_KEYS,
                            clear_inputs=clear_inputs, clear_wheel=clear_wheel)

    def stop_macro(self, error=""):
        self.key_capture.cancel()
        self.macro_enabled = False
        if self.closing:
            self.overlay.hide()
        self.pending_enable_config = None
        self.device_rearm = False
        self.stop_error = error
        self.refresh_hotkey_cache(clear_inputs=True)
        self.stopping = self.engine is not None and not self.engine.stop()
        if self.stopping:
            self.set_all_state(False)
            self.status_label.config(text="● 正在停止，等待当前按键释放…", fg=COLOR_TITLE)
            return
        self.finish_stop()

    def finish_stop(self):
        self.stopping = False
        self.foreground_guard.clear()
        self.set_all_state(not self.closing)
        self.status_label.config(text=f"● 错误：{self.stop_error}" if self.stop_error else "● 已停止", fg=COLOR_STOP)

    def cancel_device_start(self):
        if self.device_starting:
            self.device_starting = self.device_rearm = False
            self.device_cleanup = True
            try:
                self.device_session.request_stop()
            except StopRequestError:
                # The close path reports a failed IPC request and exits so
                # the guardian can fall back to watching the parent handle.
                pass

    def show_start_error(self, exc):
        title, status, message = "无法启动", "启动失败", str(exc)
        if isinstance(exc, InstallationRestartRequired):
            title = status = "DD 安装需要重启"
        elif isinstance(exc, RestartRequired):
            title = status = "DD 启用需要重启" if isinstance(exc, EnableRestartRequired) else "DD 停用待完成"
            if isinstance(exc.snapshot, dict) and "service_state" in exc.snapshot:
                snapshot = exc.snapshot
                state = snapshot["service_state"]
                service_status = {SERVICE_RUNNING: "正在运行", SERVICE_STOPPED: "已停止"}.get(state, "状态待确认")
                details = [f"Windows 只读检查显示，{snapshot.get('service', SERVICE)} 服务{service_status}（状态 {state}）。"]
                for device in snapshot.get("devices", ()):
                    runtime = "已启动" if device["started"] else "处于停止状态"
                    disabled = "已标记为禁用" if device["configured_disabled"] else "禁用标记为 0"
                    details.append(f"虚拟设备 {device['instance']} {runtime}，{disabled}（设备问题代码 {device['problem']}）。")
                message = "\n".join([message, *details])
            message += ("\n\n请保存工作，在 Windows 电源菜单选择「重新启动」，然后再次启用妍姿助手。"
                        "\n如果已经重启仍看到此提示，请查看程序目录中 dd-driver-status.json 的本次记录。")
        self.stop_macro(status)
        with self.profile_dialog():
            messagebox.showerror(title, message, parent=self.root)

    def toggle_macro(self):
        if self.closing or self.stopping or self.profile_dialog_active or self.key_capture.active:
            return
        if self.macro_enabled or self.pending_enable_config is not None:
            self.stop_macro()
            play_sound("stop.wav")
            return
        if self.device_cleanup:
            self.status_label.config(text="● 正在等待上一次 DD 启动任务结束…", fg=COLOR_TITLE)
            return
        try:
            cfg = validate_config(self.collect_config())
            if cfg["foreground_guard"] == "1":
                self.foreground_guard.capture()
            else:
                self.foreground_guard.clear()
            if self.manage_dd and self.dd is None:
                if not DD_DLL.is_file():
                    raise DDError(f"找不到 DD DLL: {DD_DLL}")
                self.pending_enable_config = cfg
                self.set_all_state(False)
                self.status_label.config(text="● 正在准备 DD 设备…", fg=COLOR_TITLE)
                if self.device_session is None:
                    session = DDDriverSession(Path(__file__), APP_DIR / "dd-driver-status.json", APP_DIR / "driver")
                    session.begin()
                    self.device_session = session
                    self.device_starting = True
                elif not self.device_starting and self.dd_binding is None:
                    self.device_session.check_alive()
                    self.bind_dd()
                return
            if self.dd is None:
                self.dd = PyDD(DD_DLL)
            self.start_engine(cfg)
        except (ValueError, DDError, OSError) as exc:
            self.show_start_error(exc)

    def start_engine(self, cfg):
        if self.engine is None:
            self.engine = MacroEngine(self.dd, self.events, output_allowed=self.foreground_guard.allows_output,
                                      skip_key=self.skip_target_key)
        if not self.engine.ready:
            self.pending_enable_config = cfg
            self.set_all_state(False)
            self.status_label.config(text="● 正在恢复按键状态…", fg=COLOR_TITLE)
            self.engine.recover()
        else:
            self.enable_config(cfg)

    def bind_dd(self):
        result = queue.SimpleQueue()

        def load():
            try:
                result.put((PyDD(DD_DLL), None))
            except Exception as exc:
                result.put((None, exc))

        threading.Thread(target=load, name="YanziDDInitialization", daemon=True).start()
        self.dd_binding = result

    def finish_dd_binding(self):
        if self.dd_binding is not None:
            try:
                self.dd, error = self.dd_binding.get_nowait()
            except queue.Empty:
                return False
            self.dd_binding = None
            if error is not None:
                if isinstance(error, DDInitializationError):
                    self.dd = error.cleanup_driver
                if not self.closing:
                    self.show_start_error(error)
                    if self.dd is not None:
                        self.on_close()
            elif not self.closing and self.pending_enable_config is not None:
                self.start_engine(self.pending_enable_config)
        return True

    def poll_device_start(self):
        session = self.device_session
        phase = session.poll_startup().get("phase")
        if phase == "confirm_install" and not session.install_requested:
            if not self.events.empty():
                return
            if self.pending_enable_config is None:
                self.cancel_device_start()
                return
            # The installer dialog takes focus from the guarded game window.
            guarded = self.pending_enable_config["foreground_guard"] == "1"
            with self.profile_dialog():
                approved = messagebox.askyesno(
                    "安装 DD 驱动",
                    "未检测到 DD HID 63340 驱动。是否安装随包附带的 DD 虚拟键盘驱动？",
                    default="no", parent=self.root)
            if self.closing:
                return
            if approved and self.pending_enable_config is not None:
                session.approve_install()
                self.device_rearm = guarded
                self.status_label.config(text="● 正在安装 DD 驱动…", fg=COLOR_TITLE)
            else:
                self.stop_macro()
                self.cancel_device_start()
        elif phase == "ready":
            self.device_starting = False
            if self.device_rearm:
                self.device_rearm = False
                self.stop_macro()
                self.status_label.config(text="● DD 驱动已准备，请切回游戏窗口重新启用。", fg=COLOR_TITLE)
            elif self.pending_enable_config is not None:
                self.bind_dd()
        elif phase == "cancelled":
            self.device_starting = False
            self.device_session = None
            self.stop_macro()

    @property
    def manual_target(self):
        school = self.active_config["school"] if self.macro_enabled else self.view.school
        return self._feitian_manual_target if school == "feitian" else self.yun_flow_id == "manual"

    @manual_target.setter
    def manual_target(self, manual):
        self._feitian_manual_target = manual

    def skip_target_key(self, key):
        return self._feitian_manual_target and key in self.selection_keys

    @staticmethod
    def flow_switch_key(cfg):
        return cfg["overlay_toggle"] if cfg["school"] == "feitian" or len(enabled_yun_flows(cfg)) > 1 else ""

    def select_yun_flow(self, enabled):
        if self.yun_flow_id not in enabled:
            self.yun_flow_id = next_yun_flow(enabled, self.yun_flow_id)

    def switch_target_mode(self):
        if not self.macro_enabled:
            return
        cfg = self.active_config
        if cfg["school"] == "feitian":
            self._feitian_manual_target = not self._feitian_manual_target
        else:
            enabled = enabled_yun_flows(cfg)
            if len(enabled) <= 1:
                return
            self.yun_flow_id = next_yun_flow(enabled, self.yun_flow_id)
            self.engine.set_flow(self.yun_flow_id)
        self.update_overlay()

    def refresh_stopped_overlay(self, cfg):
        if self.macro_enabled or self.closing or self.applying_config:
            return
        content = self.stopped_overlay_content(cfg)
        if content is None:
            return
        if self.overlay.window.state() == "withdrawn":
            if self.prepared_overlay != content:
                self.view.request_overlay_warm()
            return
        slots, manual, options = content
        self.overlay.show(slots, manual, "助手已停止", stopped=True, **options)

    def prepare_overlay(self):
        if self.macro_enabled or self.closing or self.applying_config or self.overlay.window.state() != "withdrawn":
            return
        content = self.stopped_overlay_content(self.collect_config())
        if content is not None and content != self.prepared_overlay:
            slots, manual, options = content
            self.overlay.prepare(slots, manual, **options)
            self.prepared_overlay = content

    def stopped_overlay_content(self, cfg):
        enabled = enabled_yun_flows(cfg)
        self.select_yun_flow(enabled)
        if cfg["school"] == "yunchang":
            if enabled:
                return self.yun_flow(cfg), self.yun_flow_id == "manual", self.yun_overlay_options(cfg)
            return None
        slots = [label for field, label, _ in FEITIAN_GROUPS[1]
                 if field != "ft_target_key" or not self._feitian_manual_target]
        if cfg["ft_plant"]:
            slots.append("迷仙引梦")
        return slots, self._feitian_manual_target, {"hotkey": cfg["overlay_toggle"], "school": "feitian"}

    def yun_overlay_options(self, cfg):
        enabled = enabled_yun_flows(cfg)
        return {"flow_label": YUN_FLOW_LABELS[self.yun_flow_id],
                "flow_labels": tuple(YUN_FLOW_LABELS[flow] for flow in enabled), "switchable": len(enabled) > 1,
                "hotkey": cfg["overlay_toggle"], "school": "yunchang"}

    def show_yun_overlay(self, cfg, status):
        progress = self.yun_progress
        slots = self.yun_flow(cfg, self.yun_trigger)
        if progress and len(progress) > 2:
            if progress[2]:
                slots[0] = slots[2] = "保留目标"
            elif progress[1] in (0, 2):
                selectors = {cfg["target_low_key"]: TARGET_MODES["lowest"],
                             cfg["target_ally_key"]: TARGET_MODES["ally"]}
                slots[progress[1]] = selectors.get(progress[3], slots[progress[1]])
        self.overlay.show(slots, self.yun_flow_id == "manual", status, self.overlay_step,
                          protecting=self.waiting_hx, **self.yun_overlay_options(cfg))

    def update_overlay(self):
        cfg = self.active_config
        if cfg["school"] == "yunchang":
            status = "回雪二段保护" if self.waiting_hx else "运行中" if self.yun_trigger else "等待触发"
            if self.queued_trigger:
                status += (" · 接" if self.waiting_hx else " · 二段后接") + self.yun_flow(cfg, self.queued_trigger)[1]
            self.show_yun_overlay(cfg, status)
        else:
            shown = [(i, label) for i, (key, label) in enumerate(self.flow_steps)
                     if not self.skip_target_key(key)]
            active = next((j for j, (i, _) in enumerate(shown) if i == self.overlay_step), None)
            status = FEITIAN_OVERLAY_STATUS[self.ft_phase]
            self.overlay.show([label for _, label in shown], self._feitian_manual_target, status, active,
                              hotkey=cfg["overlay_toggle"], school="feitian")

    def yun_flow(self, cfg, trigger=None):
        dedicated = bool(trigger and trigger in (cfg["sy_low"], cfg["xl_low"]))
        before, after = yun_target_slots(cfg, self.yun_flow_id, dedicated)
        skill = "GCD 技能"
        for prefix, label in (("sy", "上元"), ("xl", "翔舞"), ("fx", "风袖"), ("wm", "王母"), ("bl", "婆罗门")):
            if trigger and trigger in (cfg[prefix + "1"], cfg.get(prefix + "_low")):
                skill = label
                break
        targets = {**TARGET_MODES, "none": "手动选人" if self.yun_flow_id == "manual" else "沿用目标"}
        return [targets.get(before, targets["none"]), skill, targets.get(after, targets["none"]), "回雪"]

    def enable_config(self, cfg):
        if not self.foreground_guard.allows_output():
            self.stop_macro("目标窗口已离开前台，请回到目标窗口重新启用。")
            return
        self.pending_enable_config = None
        self.active_config = cfg
        self.overlay_step = self.overlay_snapshot = None
        self.waiting_hx = False
        if cfg["school"] == "yunchang":
            self.select_yun_flow(enabled_yun_flows(cfg))
            self.engine.set_flow(self.yun_flow_id)
        fields = ("ft_target_key", "ft_self") if cfg["school"] == "feitian" else ()
        self.selection_keys = tuple(cfg[field] for field in fields if cfg[field])
        self.macro_enabled = True
        self.refresh_hotkey_cache(clear_wheel=True)
        self.set_all_state(False)
        self.status_label.config(text="● 运行中", fg=COLOR_RUN)
        if cfg["school"] == "feitian":
            self.ft_plant_timer = PeriodicKey(cfg["ft_plant"], 20, time.monotonic()) if cfg["ft_plant"] else None
            self.start_feitian_phase(1)
        else:
            self.yun_trigger = self.queued_trigger = None
            self.yun_progress = None
            self.update_overlay()
        play_sound("start.wav")

    def start_feitian_phase(self, phase):
        cfg = self.active_config
        self.overlay_step = self.overlay_snapshot = None
        self.ft_phase = phase
        trigger = f"feitian-{phase}"
        steps = cw_finisher(cfg) if phase == 4 else feitian_steps(cfg, phase)
        self.engine.submit(trigger, steps, phase == 1, float(cfg["ft_loop_ms"]) / 1000,
                           periodic=self.ft_plant_timer if phase == 1 else None)
        if phase != 1:
            self.engine.release(trigger)
        status = {1: "常态刷血", 2: "召宠中 · 看到圣蝎后再按当前爆发键",
                  3: "献祭并召蝶 · 看到碧蝶后再按当前爆发键", 4: "橙武特效 · 圣手爆菜"}
        field_labels = {cfg[field]: label for group in FEITIAN_GROUPS for field, label, _ in group}
        field_labels.update({cfg["ft_weapon"]: "橙武特效", cfg["ft_shengshou"]: "圣手织天"})
        if phase == 4:
            self.flow_steps = [(cfg["ft_weapon"], "橙武特效"), (cfg["ft_target_key"], "血低"),
                               (cfg["ft_shengshou"], "圣手织天"), (cfg["ft_pet"], "蝶鸾"),
                               (cfg["ft_heal"], "醉舞九天"), (cfg["ft_target_key"], "血低")]
        else:
            self.flow_steps = [(key, field_labels[key]) for key, _ in steps]
            if phase == 1 and cfg["ft_plant"]:
                self.flow_steps.append((cfg["ft_plant"], "迷仙引梦"))
        self.update_overlay()
        self.status_label.config(text="● " + status[phase], fg=COLOR_RUN)

    def feitian_press(self, key):
        cfg = self.active_config
        if self.ft_phase == 1 and key and key in (cfg["ft_begin"], cfg["ft_cw_begin"]):
            self.ft_burst_key = key
            self.engine.release("feitian-1")
            if cfg["ft_use_macro"] == "1":
                self.send_game_macro()
            else:
                self.start_feitian_phase(2)
        elif self.ft_phase == "game_macro" and self.engine.idle:
            if key == self.ft_burst_key:
                self.send_game_macro()
            elif key == cfg["ft_confirm"]:
                self.start_feitian_phase(4 if self.ft_burst_key == cfg["ft_cw_begin"] else 1)
        elif self.ft_phase in (2, 3) and key in (cfg["ft_confirm"], self.ft_burst_key) and self.engine.idle:
            if self.ft_phase == 2:
                self.start_feitian_phase(3)
            elif self.ft_phase == 3:
                self.start_feitian_phase(4 if self.ft_burst_key == cfg["ft_cw_begin"] else 1)

    def send_game_macro(self):
        cfg = self.active_config
        self.overlay_step = self.overlay_snapshot = None
        self.ft_phase = "game_macro"
        self.flow_steps = [(cfg["ft_self"], "选择自己"), ("", "游戏内爆发宏")]
        self.update_overlay()
        # Key presses last 40 ms. Eleven taps spaced by 100 ms run for about 1.5 s.
        steps = ((cfg["ft_self"], 0),) + ((cfg["ft_macro_key"], 0.1),) * 11
        self.engine.submit("game_macro", steps)
        self.engine.release("game_macro")
        self.status_label.config(text="● 游戏宏爆发 · 看到碧蝶按通用确认键，未出蝶可重按爆发键", fg=COLOR_RUN)

    def show_submission(self, key, steps):
        status = f"● 运行中 · 已收到 {key_label(key)}"
        if steps:
            sequence = " → ".join(key_label(step) for step, _ in steps if not self.skip_target_key(step))
            status += f"，已提交 {sequence}"
        self.status_label.config(text=status, fg=COLOR_RUN)

    def submit_yun_action(self, trigger, wheel):
        cfg = self.active_config
        action = action_for(cfg, trigger, flow_id="manual")
        if action is None:
            return
        steps, repeat, interval = action
        keys = {flow: yun_target_keys(cfg, flow, trigger) for flow in enabled_yun_flows(cfg)}
        targets = FlowTargets(keys, float(cfg["target_delay_ms"]) / 1000)
        options = {}
        if cfg["wanqing"] == "1":
            options["skill_key"] = steps[0][0]
            if trigger == cfg["fx1"]:
                options["keep_after"] = cfg["xl2"]
                options["kept_steps"] = steps
        if self.engine.submit(trigger, steps, repeat and not wheel, interval, wait_for_hx=True,
                              flow_targets=targets, wheel=wheel, **options):
            submitted = () if "kept_steps" in options else action_for(cfg, trigger, flow_id=self.yun_flow_id)[0]
            self.show_submission(trigger, submitted)

    def refresh_overlay_progress(self):
        snapshot = self.engine.overlay_state()
        if not isinstance(snapshot, tuple) or snapshot == self.overlay_snapshot:
            return
        self.overlay_snapshot = snapshot
        current, queued, progress, self.waiting_hx = snapshot
        self.overlay_step = None
        if self.active_config["school"] == "yunchang":
            self.yun_trigger = progress[0] if progress else current
            self.queued_trigger = queued or (current if current != self.yun_trigger else None)
            self.yun_progress = progress
            if progress:
                cfg = self.active_config
                is_wanqing_fengxiu = cfg["wanqing"] == "1" and progress[0] == cfg["fx1"]
                if len(progress) > 2 and progress[2]:
                    self.overlay_step = (1, 3)[progress[1]]
                    self.show_submission(progress[0], ((cfg["fx2"], 0), (cfg["hx2"], 0)))
                else:
                    self.overlay_step = progress[1]
                    if is_wanqing_fengxiu:
                        self.show_submission(progress[0], action_for(cfg, progress[0], flow_id=self.yun_flow_id)[0])
        elif progress:
            trigger, index = progress
            phase = self.ft_phase
            if trigger == "game_macro" and phase == "game_macro":
                self.overlay_step = min(index, 1)
            elif trigger == f"feitian-{phase}":
                if index == -1:
                    self.overlay_step = len(self.flow_steps) - 1
                elif phase == 4 and index >= 2:
                    self.overlay_step = 2 + (index - 2) % 4
                else:
                    self.overlay_step = index
        self.update_overlay()

    def poll_events(self):
        if self.closing:
            return
        if ((self.macro_enabled or (self.pending_enable_config is not None and not self.device_rearm))
                and not self.foreground_guard.allows_output()):
            self.stop_macro("目标窗口已离开前台，请回到目标窗口重新启用。")
        if self.device_cleanup:
            try:
                finished = self.device_session.close()
            except StopRequestError:
                self.on_close()
                return
            except DDError as exc:
                finished = True
                self.show_start_error(exc)
            if finished:
                self.device_session = None
                self.device_cleanup = False
        elif not self.device_starting and self.device_session is not None:
            try:
                self.device_session.check_alive()
            except DDError as exc:
                self.stop_macro(str(exc))
                with self.profile_dialog():
                    messagebox.showerror("DD 设备监护中断", str(exc), parent=self.root)
                self.on_close()
                return
        # Tk is only accessed on this thread; the hook only enqueues events.
        for _ in range(200):
            try:
                event, value = self.events.get_nowait()
            except queue.Empty:
                break
            if event == "error":
                self.stop_macro(value)
            elif event == "stopped" and self.stopping and self.engine.idle:
                self.finish_stop()
            elif event == "recovered" and self.pending_enable_config is not None and self.engine.ready:
                self.enable_config(self.pending_enable_config)
            elif event == "capture":
                self.key_capture.mouse(value)
            elif event in ("press", "wheel_control", "wheel", "wheel_first"):
                if self.profile_dialog_active or self.key_capture.active:
                    continue
                wheel_skill = event in ("wheel", "wheel_first")
                if wheel_skill:
                    if not self.macro_enabled:
                        continue
                    if self.engine.wheel_is_protected_at(value.when):
                        if event == "wheel_first" or self.events.has_pending_press(hotkey_sets(self.active_config)[0]):
                            continue
                    value = value.key
                cfg = self.active_config if self.macro_enabled else self.collect_config()
                if value == cfg["ft_toggle" if cfg["school"] == "feitian" else "toggle"]:
                    self.toggle_macro()
                elif self.macro_enabled and value == self.flow_switch_key(cfg):
                    self.switch_target_mode()
                elif self.macro_enabled and cfg["school"] == "feitian":
                    self.feitian_press(value)
                elif self.macro_enabled:
                    self.submit_yun_action(value, wheel_skill)
            elif event == "release" and self.engine:
                self.engine.release(value)
        # A queued stop or focus loss must clear output authorization before
        # an asynchronous result can open a dialog or start the macro.
        if self.device_starting and self.events.empty():
            try:
                self.poll_device_start()
            except (DDError, OSError) as exc:
                session = self.device_session
                self.cancel_device_start()
                if session.finished:
                    self.device_session = None
                    self.device_cleanup = False
                if (self.pending_enable_config is not None or not session.finished
                        or (session.install_requested and isinstance(exc, InstallationRestartRequired))):
                    self.show_start_error(exc)
        if self.closing:
            return
        if self.events.empty():
            try:
                self.finish_dd_binding()
            except (ValueError, DDError, OSError) as exc:
                self.show_start_error(exc)
        if self.closing:
            return
        if self.macro_enabled:
            self.refresh_overlay_progress()
        if (self.macro_enabled and self.active_config["school"] == "feitian"
                and self.ft_phase == 4 and self.engine.idle and self.engine.ready):
            self.start_feitian_phase(1)
        self.poll_id = self.root.after(10, self.poll_events)

    def on_close(self):
        if self.closing:
            return
        self.closing = True
        self.hook.close(timeout=0)
        self.stop_macro()
        self.status_label.config(text="● 正在退出，释放按键与监听…", fg=COLOR_TITLE)
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
            self.poll_id = None
        try:
            if not self.config_load_failed:
                save_config(validate_config(self.collect_config()))
        except (OSError, ValueError) as exc:
            messagebox.showerror("配置保存失败", f"{exc}\n本次编辑未保存，已有配置文件会保留。程序将继续退出。", parent=self.root)
        self.finish_close()

    def show_exit_restart_reminder(self, error):
        if exit_reminder_disabled(LOCAL_PREFERENCES_FILE):
            return
        message = f"{error}\n如需游玩其他游戏，请先重启电脑，复核 DD 驱动是否已停止。"
        accent, soft, *_ = PALETTES[self.view.school]
        if ask_exit_restart_reminder(self.root, message, accent=accent, soft=soft):
            try:
                disable_exit_reminder(LOCAL_PREFERENCES_FILE)
            except (OSError, configparser.Error, UnicodeError) as exc:
                messagebox.showerror("保存退出提醒设置失败", str(exc), parent=self.root)

    def finish_close(self):
        hook_stopped = self.hook.close(timeout=0.1)
        engine_stopped = self.engine is None or self.engine.close(timeout=0.1)
        binding_finished = self.finish_dd_binding()
        if not (hook_stopped and engine_stopped and binding_finished):
            detail = self.hook.cleanup_error or "等待正在发送的按键抬起…"
            self.status_label.config(text=f"● 正在退出：{detail}", fg=COLOR_TITLE)
            self.root.after(100, self.finish_close)
            return
        if self.dd:
            try:
                self.dd.close()
            except (DDError, OSError) as exc:
                self.status_label.config(text=f"● 正在重试释放按键与 DD 驱动：{exc}", fg=COLOR_STOP)
                self.root.after(self.close_retry_ms, self.finish_close)
                self.close_retry_ms = min(self.close_retry_ms * 2, 2000)
                return
            self.dd = None
        if self.device_session is not None:
            try:
                if not self.device_session.close():
                    if self.device_close_deadline is None:
                        self.device_close_deadline = time.monotonic() + 12
                    if time.monotonic() < self.device_close_deadline:
                        self.status_label.config(text="● 正在退出，停用 DD 设备并确认驱动停止…", fg=COLOR_TITLE)
                        self.root.after(100, self.finish_close)
                        return
                    messagebox.showerror("DD 驱动尚未确认停止",
                                         "监护进程仍在后台清理 DD 设备。请稍后查看状态文件 dd-driver-status.json；"
                                         "如果仍未确认停止，请重启电脑后复核。", parent=self.root)
            except StopRequestError as exc:
                # Hook, worker and DLL are already closed. Exiting the parent
                # lets the independent guardian use its process-death fallback.
                messagebox.showerror("DD 停用请求未送达",
                                     f"{exc}\n程序将退出，由独立监护进程继续尝试停用。"
                                     "当前尚未确认驱动停止；请检查 dd-driver-status.json，必要时重启系统。",
                                     parent=self.root)
            except EnableRestartRequired as exc:
                messagebox.showerror("DD 启用需要重启", str(exc), parent=self.root)
            except RestartRequired as exc:
                self.show_exit_restart_reminder(exc)
            except InstallationRestartRequired as exc:
                messagebox.showerror("DD 安装需要重启", str(exc), parent=self.root)
            except DDError as exc:
                messagebox.showerror("DD 驱动尚未确认停止",
                                     f"{exc}\n请查看程序目录的 dd-driver-status.json，并在重启电脑后复核。",
                                     parent=self.root)
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except (OSError, RuntimeError):
            pass
        self.closed = True
        self.root.destroy()


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else None
    if len(sys.argv) in (6, 7) and mode == "--dd-guardian":
        options = [Path(sys.argv[6])] if len(sys.argv) == 7 else []
        raise SystemExit(run_guardian(int(sys.argv[2]), int(sys.argv[3]),
                                     Path(sys.argv[4]), Path(sys.argv[5]), *options))
    if len(sys.argv) == 3 and mode == "--self-test":
        from app_selftest import run
        configure_display()
        raise SystemExit(run(Path(sys.argv[2])))
    if len(sys.argv) == 3 and mode == "--dd-lifecycle-check":
        from dd_lifecycle_check import run
        raise SystemExit(run(Path(sys.argv[2])))
    try:
        if not ensure_administrator():
            return
        handles = ProcessHandles()
        instance = handles.acquire(APP_MUTEX)
    except (DDError, OSError) as exc:
        messagebox.showerror("无法启动", str(exc))
        return
    root = None
    app = None
    try:
        configure_display()
        root = tk.Tk()
        root.withdraw()
        app = YanziHelper(root, manage_dd=True)
        root.deiconify()
        root.mainloop()
    except (DDError, OSError) as exc:
        messagebox.showerror("助手启动或运行失败", str(exc), parent=root)
    finally:
        # Normal window closure waits for the guardian in finish_close(). If
        # mainloop exits early, release the sender before requesting shutdown.
        try:
            if app is None and root is not None:
                root.destroy()
            elif app is not None and not app.closed:
                hook_stopped = app.hook.close()
                engine_stopped = app.engine is None or app.engine.close()
                safe_to_stop = hook_stopped and engine_stopped and app.dd_binding is None
                try:
                    if safe_to_stop and app.dd is not None:
                        app.dd.close()
                    if safe_to_stop and app.device_session is not None:
                        app.device_session.request_stop()
                except (DDError, OSError):
                    # The guardian also watches the parent process handle.
                    pass
        finally:
            handles.release(instance)


if __name__ == "__main__":
    main()
