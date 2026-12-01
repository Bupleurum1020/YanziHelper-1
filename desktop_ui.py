"""Illustrated settings pages with native, keyboard-accessible form controls."""

import math
import sys
import time
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageTk

from app_config import (CW_FIELDS, FEITIAN_GROUPS, KEY_FIELDS, SKILLS, TARGET_MODES,
                        YUN_FLOW_IDS, YUN_FLOW_LABELS, enabled_yun_flows, key_label, key_options,
                        yun_flow_settings, yun_target_slots)
from desktop_art import Backdrops, rounded_fill
from switch_style import switch_style


PAGES = {"yunchang": "妍姿助手", "feitian": "飞天助手", "advanced": "高级设置"}
PALETTES = {
    "yunchang": ("#8f385a", "#f6dce5", "#fff3f6", "#b46c80", "#f1cedc"),
    "feitian": ("#604790", "#e5def6", "#f6f3ff", "#927bb5", "#ded0f1"),
}
SHIMMER_COLORS = {
    "yunchang": ("#b46c80", "#cc879f", "#e7a8be", "#f1c1d0", "#fbe0e7", "#fff4f7"),
    "feitian": ("#927bb5", "#a993ca", "#c7b1e0", "#d9c6ed", "#eadefa", "#f7edff"),
}
INK, MUTED = "#242637", "#545666"
TITLE_INK = {"yunchang": "#45273c", "feitian": "#372849"}
DIVIDERS = {"yunchang": "#dfd3da", "feitian": "#dad4e4"}
FLOW_TARGETS = {**TARGET_MODES, "none": "沿用目标"}
DEFAULT_SIZE = (1160, 716)
MIN_CONTENT = (930, 674)
FONT = "Microsoft YaHei UI"
PAGE_TITLE, SECTION_TITLE, BODY, COLUMN_LABEL, CAPTION = 23, 18, 14, 13, 12
CARD_PAD = 18
FIELD_HEIGHT = 30


@dataclass
class PageLayout:
    page: str
    school: str
    backdrop: ImageTk.PhotoImage
    portrait_box: tuple
    tag: str
    body_backdrop: ImageTk.PhotoImage = None
    body_bounds: tuple = ()
    controls: dict = field(default_factory=dict)
    rail_tiles: dict = field(default_factory=dict)
    badge_tiles: dict = field(default_factory=dict)
    wraplength: int = 0
    slider_width: int = 0


def configure_display():
    # Tk 8.6 measures fonts in the startup display's DPI. Request the matching
    # Windows coordinate space before Tk creates any handles, for crisp artwork.
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()


def startup_work_area(root):
    """Return the desktop work rectangle and the space used by the native frame."""
    screen = (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    if sys.platform != "win32":
        return screen, (16, 60)
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    work = wintypes.RECT()
    if user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0):  # SPI_GETWORKAREA
        screen = (work.left, work.top, work.right, work.bottom)
    metrics = user32.GetSystemMetrics
    padding = metrics(92)  # SM_CXPADDEDBORDER
    frame_x = metrics(32) + padding  # SM_CXSIZEFRAME
    frame_y = metrics(33) + padding  # SM_CYSIZEFRAME
    return screen, (2 * frame_x, 2 * frame_y + metrics(4))  # SM_CYCAPTION


class EdgeShimmer:
    """Move a short, tapered highlight along the two edges of a control."""
    COLORS = ("#cb829d", "#e5a0ae", "#f0b7ac", "#ffd4ab", "#ffebcc", "#fff5da")

    def __init__(self, canvas, *, width=2, segment=3, track_color=None):
        self.canvas = canvas
        self.width = width
        self.segment = segment
        self.track_color = track_color
        self.track = None
        self.items = []
        self.timer = None
        self.bounds = None
        self.colors = self.COLORS

    def start(self, bounds, radius):
        if self.bounds == bounds:
            return
        self.stop()
        self.bounds = bounds
        self.radius = radius
        self.items = [self.canvas.create_line(0, 0, 0, 0, width=self.width, capstyle="round", fill=color)
                      for color in self.colors]
        self.started = time.monotonic()
        self._frame()

    def _frame(self):
        left, top, right, bottom = self.bounds
        radius = self.radius
        straight = right - left - 2 * radius
        vertical = bottom - top - 2 * radius
        quarter = math.pi * radius / 2
        perimeter = 2 * (straight + vertical) + 4 * quarter

        def point(offset):
            d = offset % perimeter
            for side, (cx, cy, length, dx, dy) in enumerate((
                    (right - radius, top + radius, straight, 1, 0),
                    (right - radius, bottom - radius, vertical, 0, 1),
                    (left + radius, bottom - radius, straight, -1, 0),
                    (left + radius, top + radius, vertical, 0, -1))):
                if d < length:
                    return cx + dy * radius - dx * (length - d), cy - dx * radius - dy * (length - d)
                d -= length
                if d <= quarter or side == 3:
                    angle = (side - 1) * math.pi / 2 + d / radius
                    return cx + radius * math.cos(angle), cy + radius * math.sin(angle)
                d -= quarter

        if self.track_color and self.track is None:
            count = math.ceil(perimeter / 2)
            outline = [v for i in range(count + 1) for v in point(i * perimeter / count)]
            self.track = self.canvas.create_line(*outline, fill=self.track_color, width=self.width,
                                                 joinstyle="round", capstyle="round")
            self.canvas.tag_lower(self.track, self.items[0])
        head = (time.monotonic() - self.started) * perimeter / 1.5
        for i, item in enumerate(self.items):
            d = head - (len(self.items) - i) * self.segment
            self.canvas.coords(item, *point(d), *point(d + self.segment / 2), *point(d + self.segment))
        self.timer = self.canvas.after(33, self._frame)

    def stop(self):
        if self.timer is not None:
            self.canvas.after_cancel(self.timer)
            self.timer = None
        if self.items and self.canvas.winfo_exists():
            for item in self.items:
                self.canvas.delete(item)
            if self.track is not None:
                self.canvas.delete(self.track)
        self.track = None
        self.items.clear()
        self.bounds = None


class DesktopUI:
    def __init__(self, app, resource_dir):
        self.app = app
        self.school = app.cfg.get("school", "yunchang")
        if self.school not in PALETTES:
            self.school = "yunchang"
        root = app.root
        self.display_scale = max(.85, float(root.tk.call("tk", "scaling")) * .75)
        (left, top, right, bottom), (frame_w, frame_h) = startup_work_area(root)
        available = (max(1, right - left - frame_w - 12), max(1, bottom - top - frame_h - 12))
        width, height = [min(round(self.display_scale * size), limit) for size, limit in zip(DEFAULT_SIZE, available)]
        # Keep the full form in the startup viewport on short, high-DPI displays.
        # Very small viewports still scroll while retaining readable type.
        self.scale = min(self.display_scale, max(.85, height / MIN_CONTENT[1]))
        x = left + (right - left - width - frame_w) // 2
        y = top + (bottom - top - height - frame_h) // 2
        root.geometry(f"{width}x{height}")
        root.geometry(f"{x:+d}{y:+d}")
        root.minsize(min(self.px(800), width), min(self.px(490), height))
        root.rowconfigure(0, weight=1)
        root.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(root, bg="#f2ecf0", highlightthickness=0, bd=0,
                                width=width, height=height, takefocus=False)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        # The active body covers the warmed bodies. Switching leaves their
        # native input controls in place and keeps the sidebar and footer shared.
        self.bodies = {page: tk.Canvas(self.canvas, highlightthickness=0, bd=0, takefocus=False) for page in PAGES}
        self.body_images = {page: surface.create_image(0, 0, anchor="nw") for page, surface in self.bodies.items()}
        self.body_windows = {page: self.canvas.create_window(0, 0, window=surface, anchor="nw", state="hidden")
                             for page, surface in self.bodies.items()}
        self.body_placements = {}
        self.mounted_bodies = {}
        for surface in self.bodies.values():
            surface.bind("<MouseWheel>", self._wheel)
        self.vertical = ttk.Scrollbar(root, orient="vertical", command=self.canvas.yview)
        self.horizontal = ttk.Scrollbar(root, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=self.horizontal.set, yscrollcommand=self.vertical.set)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.guide_path = resource_dir / "assets" / "keybinding-guide.png"
        self.help_bubble = None
        self.art = Backdrops(resource_dir / "assets")
        icon_size = self.px(36)
        with Image.open(resource_dir / "assets" / "brand.png") as image:
            mask = Image.new("L", image.size)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, image.width - 1, image.height - 1),
                                                    radius=image.width // 6, fill=255)
            image.putalpha(mask)
            self.brand_icon = ImageTk.PhotoImage(image.resize((icon_size, icon_size), Image.Resampling.LANCZOS),
                                                 master=self.canvas)
        self.widgets = {}
        self.windows = {}
        self.control_surfaces = {}
        self.control_names = {}
        self.visible = set()
        self.tab_order = []
        self.pending_draw = None
        self.pending_warm = None
        self.pending_overlay = None
        self.pending_focus = None
        self.last_layout = None
        self.layouts = {}
        self.layout_size = None
        self.displayed_layout = None
        self.building = None
        self.save_dirty = False
        self.save_bounds = None
        self.pending_save_glow = None
        self.background = self.canvas.create_image(0, 0, anchor="nw")
        self.save_shimmer = EdgeShimmer(self.canvas, width=self.px(4), segment=self.px(8))
        self.canvas.bind("<Unmap>", lambda event: self._pause_save_shimmer())
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.button_frames = {}
        self.rail_frames = {}
        self.rail_source = {}
        self.rail_tiles = {}
        self.shell_backdrops = {}
        self.form_frames = {}
        self.slider_frames = {}
        self.slider_stamp = None
        self.palette_school = None
        self.prepared_themes = set()
        self.switch_styles = {}
        for school, (accent, soft, paper, _, _) in PALETTES.items():
            self.switch_styles[school] = switch_style(
                self.canvas, accent=accent, soft=soft, background=paper,
                foreground=INK, scale=self.scale, font=self.font(BODY))
        self.edited_flow = "whack"
        self.settings_locked = False
        self._build_controls()
        self.select("advanced" if app.cfg["advanced_open"] == "1" else self.school)
        self.canvas.bind("<Configure>", self._queue_draw)
        self.canvas.bind("<Map>", self._queue_draw)
        self.canvas.bind("<Destroy>", self._on_destroy)
        root.bind("<Tab>", self._tab)
        root.bind("<Shift-Tab>", lambda event: self._tab(event, -1))
        if root.tk.call("tk", "windowingsystem") == "x11":
            root.bind("<ISO_Left_Tab>", lambda event: self._tab(event, -1))
        root.update_idletasks()

    def px(self, logical):
        return round(logical * self.scale)

    def font(self, size, bold=False):
        return (FONT, -self.px(size), "bold" if bold else "normal")

    def _build_controls(self):
        app, canvas = self.app, self.canvas
        yun, ft, advanced = (self.bodies[name] for name in PAGES)
        for school, name in PAGES.items():
            self.widgets[school] = ttk.Button(canvas, text=name, command=lambda s=school: app.select_school(s))
        self.widgets["overlay_settings"] = ttk.Button(canvas, text="悬浮窗设置  ›", command=self._open_overlay_settings)
        self.widgets["status"] = app.status_label = tk.Label(
            canvas, text="● 已停止", fg=MUTED, font=self.font(COLUMN_LABEL), anchor="w", justify="left",
            bd=0, highlightthickness=0, padx=self.px(7))
        hints = {
            "capture_help": "双击键位框后按键录入。按 Esc 取消，按退格或 Delete 清空。也可以打开下拉列表选择。",
            "wanqing_help": "助手上一招发出翔舞时，紧接的那次风袖和回雪沿用当前目标。\n如需风袖留在翔舞的目标，请在回雪前选「沿用目标」。",
            "timing_help": "如果2段回雪卡不准，请调节这里的各项时间延迟",
            "keybinding_help": "快捷键设置方式",
            "target_low_key_help": "快捷键设置-剑心插件集-选择最低血量队友",
            "target_ally_key_help": "快捷键设置-目标选择-选择盟友",
            "burst_help": "使用手动爆发时，见圣蝎和碧蝶后分别确认。使用游戏内爆发宏时，见碧蝶后按通用确认键。",
            "ft_timing_help": "刷血间隔用于常态发键，爆发间隔用于手动爆发。",
            "overlay_opacity_help": "不透明度范围为 30% 至 100%，调整时即时应用。",
            "overlay_toggle_help": "在游戏中按这个键切换。妍姿助手在启用的流程间轮换，飞天助手在自动目标与手动目标间切换。留空时不设切换键。",
        }
        hints["ft_capture_help"] = hints["advanced_capture_help"] = hints["capture_help"]
        for key, hint in hints.items():
            if key.startswith(("burst_", "ft_")):
                owner = ft
            elif key.startswith(("advanced_", "overlay_")):
                owner = advanced
            else:
                owner = yun
            badge = tk.Canvas(owner, highlightthickness=0, bd=0, takefocus=True, cursor="question_arrow")
            self.widgets[key] = badge
            for event in ("<Enter>", "<FocusIn>"):
                badge.bind(event, lambda e, text=hint, image=key == "keybinding_help":
                           self.show_hint(e.widget, text, image))
            badge.bind("<ButtonPress-1>", lambda e: e.widget.focus_set())
            for event in ("<FocusIn>", "<FocusOut>"):
                badge.bind(event, lambda e, name=key: self._draw_help_badge(name), add="+")
            for event in ("<Leave>", "<FocusOut>", "<Escape>", "<Unmap>"):
                badge.bind(event, lambda e: self.hide_hint())
        fields = [*KEY_FIELDS, *(key for group in FEITIAN_GROUPS for key, _, _ in group),
                  *(key for key, _ in CW_FIELDS), "ft_plant", "ft_macro_key"]
        for key in fields:
            if key in ("toggle", "ft_toggle"):
                owner = canvas
            elif key.startswith("ft_"):
                owner = ft
            elif key in ("sy_low", "xl_low", "overlay_toggle"):
                owner = advanced
            else:
                owner = yun
            cb = ttk.Combobox(owner, values=[key_label(option) for option in key_options(key)],
                              state="readonly", font=self.font(BODY))
            cb.set(key_label(app.cfg[key]))
            cb.bind("<<ComboboxSelected>>", lambda event: app.refresh_hotkey_cache())
            self.widgets[key] = app.key_combos[key] = cb
            setattr(app, f"cb_{key}", cb)
            app.all_combos.append(cb)
        self.widgets["overlay_opacity"] = ttk.Scale(advanced, orient="horizontal", from_=30, to=100,
                                                    variable=app.overlay.opacity, command=app.overlay.set_opacity,
                                                    takefocus=True, style="Overlay.Horizontal.TScale")
        self.widgets["overlay_opacity"].bind("<Button-1>", lambda e: e.widget.focus_set())
        self.opacity_text = tk.StringVar(canvas)
        self._update_opacity_text()
        self.opacity_trace = app.overlay.opacity.trace_add("write", self._update_opacity_text)
        self.widgets["overlay_opacity_value"] = tk.Label(advanced, textvariable=self.opacity_text,
                                                          font=self.font(BODY, True), anchor="w", bd=0)
        for flow in YUN_FLOW_IDS:
            self.widgets[f"flow_tab_{flow}"] = ttk.Button(
                yun, text=YUN_FLOW_LABELS[flow], command=lambda name=flow: self.select_flow(name))
        self.flow_enabled = tk.BooleanVar(canvas)
        self.widgets["yun_flow_enabled"] = ttk.Checkbutton(
            yun, text="启用此流程", variable=self.flow_enabled, command=self._toggle_flow,
            style=self.switch_styles["yunchang"])
        for field in ("target_before", "target_after"):
            combo = ttk.Combobox(yun, state="readonly", values=list(FLOW_TARGETS.values()), font=self.font(BODY))
            combo.bind("<<ComboboxSelected>>", self._change_flow_target)
            self.widgets[field] = combo
        self.apply_yun_flow_settings(app.cfg)
        self.entry_values = {}
        for key in ("delay_ms", "loop_interval_s", "target_delay_ms", "ft_loop_ms", "ft_burst_ms"):
            self.entry_values[key] = tk.StringVar(canvas, value=app.cfg[key])
            entry = ttk.Entry(ft if key.startswith("ft_") else yun, font=self.font(BODY), textvariable=self.entry_values[key])
            self.widgets[key] = app.entries[key] = entry
            app.all_entries.append(entry)
        # Keep the BooleanVars on the controller so imported profiles use the same controls.
        app.use_game_macro = tk.BooleanVar(canvas, app.cfg["ft_use_macro"] == "1")
        app.wanqing = tk.BooleanVar(canvas, app.cfg["wanqing"] == "1")
        app.foreground_guard_enabled = tk.BooleanVar(canvas, app.cfg["foreground_guard"] == "1")
        for field, owner, label, var, command, school in (
                ("wanqing", yun, "适配晚晴", app.wanqing, None, "yunchang"),
                ("ft_use_macro", ft, "使用游戏内爆发宏", app.use_game_macro, app.update_macro_fields, "feitian"),
                ("foreground_guard", canvas, "前台保护", app.foreground_guard_enabled, None, self.school)):
            check = ttk.Checkbutton(owner, text=label, variable=var, command=command,
                                    style=self.switch_styles[school])
            self.widgets[field] = check
            app.config_buttons.append(check)
        app.foreground_check = self.widgets["foreground_guard"]
        for key, label, command in (("import", "导入配置", app.import_config),
                                     ("export", "导出配置", app.export_config),
                                     ("save", "保存当前", app.save_current_config)):
            btn = ttk.Button(canvas, text=label, command=command,
                             style="Primary.TButton" if key == "save" else "Action.TButton")
            self.widgets[key] = btn
            app.config_buttons.append(btn)
        app.update_macro_fields()
        for key, widget in self.widgets.items():
            owner = self.control_surfaces[key] = widget.master
            self.windows[key] = owner.create_window(0, 0, window=widget, anchor="w", state="hidden")
            self.control_names[widget] = key
            widget.bind("<FocusIn>", self._reveal_focus, add="+")

    def select(self, page):
        self.hide_hint()
        self._pause_save_shimmer()
        self.page = page
        if page != "advanced":
            self.school = page
        self._cancel_warm()
        self._queue_draw()

    def select_flow(self, flow):
        if flow != self.edited_flow:
            self._store_flow_targets()
            self.edited_flow = flow
            self._update_flow_controls()

    def _store_flow_targets(self):
        if self.edited_flow == "manual":
            return
        labels = {label: mode for mode, label in FLOW_TARGETS.items()}
        for stage in ("before", "after"):
            value = self.widgets[f"target_{stage}"].get()
            if value in labels:
                self.flow_settings[f"yun_{self.edited_flow}_{stage}"] = labels[value]

    def _change_flow_target(self, event):
        self._store_flow_targets()
        self.app.refresh_hotkey_cache()

    def _toggle_flow(self):
        self._store_flow_targets()
        field = f"yun_{self.edited_flow}_enabled"
        if not self.flow_enabled.get() and enabled_yun_flows(self.flow_settings) == (self.edited_flow,):
            self.flow_enabled.set(True)
            self.app.status_label.configure(text="● 至少启用一个流程", fg=PALETTES["yunchang"][0])
            return
        self.flow_settings[field] = "1" if self.flow_enabled.get() else "0"
        self._update_flow_controls()
        self.app.refresh_hotkey_cache()

    def _update_flow_controls(self):
        selected = self.edited_flow
        self.flow_enabled.set(self.flow_settings[f"yun_{selected}_enabled"] == "1")
        for flow in YUN_FLOW_IDS:
            role = "FlowSelected" if flow == selected else "FlowTab"
            self._set_style(f"flow_tab_{flow}", f"yunchang.{role}.TButton")
        for stage, mode in zip(("before", "after"), yun_target_slots(self.flow_settings, selected)):
            combo = self.widgets[f"target_{stage}"]
            label = "手动选人" if selected == "manual" and stage == "before" else FLOW_TARGETS.get(mode, mode)
            combo.set(label)
            combo.configure(state="disabled" if self.settings_locked or selected == "manual" else "readonly")

    def collect_yun_flow_settings(self):
        self._store_flow_targets()
        return self.flow_settings.copy()

    def apply_yun_flow_settings(self, cfg):
        self.flow_settings = yun_flow_settings(cfg)
        self._update_flow_controls()

    def _apply_palette(self):
        school = self.school
        accent, _, paper, self.rule, _ = PALETTES[school]
        self.accent = accent
        self.paper = paper
        self.save_shimmer.track_color = self.rule
        self.save_shimmer.colors = SHIMMER_COLORS[school]
        self._prepare_palette(school)
        self.app.root.option_add("*TCombobox*Listbox.font", self.font(BODY))
        self.app.root.option_add("*TCombobox*Listbox.selectBackground", accent)
        self.widgets["overlay_opacity_value"].configure(bg=paper, fg=accent)
        self.app.status_label.configure(bg=paper)
        self._style_save_button(school)

    def _button_roles(self, school):
        accent, soft, paper, rule, dirty = PALETTES[school]
        title = TITLE_INK[school]
        return (
                ("Nav", paper, title, soft, "w", self.font(15)),
                ("Selected", soft, accent, soft, "w", self.font(15, True)),
                ("FlowTab", "#fffdfd", title, soft, "center", self.font(BODY)),
                ("FlowSelected", soft, accent, soft, "center", self.font(BODY, True)),
                ("Link", paper, accent, soft, "w", self.font(BODY, True)),
                ("Action", "#fffdfd", INK, paper, "center", self.font(BODY)),
                ("Primary", accent, "#ffffff", rule, "center", self.font(BODY, True)),
                ("Unsaved", dirty, accent, soft, "center", self.font(BODY, True)))

    def _prepare_palette(self, school):
        if school in self.prepared_themes:
            return
        self.prepared_themes.add(school)
        accent, soft, paper, rule, _ = PALETTES[school]
        st = self.style
        neutral = "#fffdfd"
        edge = "#bdacb9" if school == "yunchang" else "#b9afc5"
        for control in ("TCombobox", "TEntry"):
            style = f"{school}.{control}"
            st.configure(style, padding=(self.px(2), 0), insertwidth=1, foreground=TITLE_INK[school],
                         fieldbackground=neutral, background=paper)
            st.map(style, fieldbackground=[("disabled", "#ebe8ed"), ("readonly", neutral)],
                   foreground=[("disabled", "#676371"), ("!disabled", INK)],
                   bordercolor=[("focus", accent), ("active", rule)],
                   selectbackground=[("readonly", soft)], selectforeground=[("readonly", INK)])
            self._form_field(control, neutral, edge, school=school)
        self._form_field("Capture.TCombobox", soft, accent, school=school)
        st.map(f"{school}.Capture.TCombobox", fieldbackground=[("readonly", soft), ("!disabled", soft)],
               bordercolor=[("!disabled", accent)])
        for name, fill, fg, hover, anchor, font in self._button_roles(school):
            style = f"{school}.{name}.TButton"
            background = paper if name.startswith("Flow") else fill
            st.configure(style, background=background, foreground=fg, font=font, anchor=anchor, width=0,
                         padding=(self.px(6 if anchor == "center" else 13), 0), relief="flat",
                         borderwidth=int(anchor == "center"),
                         bordercolor=edge if name == "Action" else fill, lightcolor=fill, darkcolor=fill,
                         focusthickness=1, focuscolor=rule if name != "Primary" else neutral)
            st.map(style, background=[("disabled", "#e5e2e8"), ("pressed", hover), ("active", hover)],
                   foreground=[("disabled", "#6a6570")])
            self._rounded_button(name, fill, hover, edge if name == "Action" else None, school=school)
        self._style_opacity_slider(school=school)
        for name in (*PAGES, "overlay_settings"):
            self._prepare_rail_button(name, school)

    def lock_navigation(self, locked):
        self._store_flow_targets()
        self.settings_locked = locked
        self._update_flow_controls()
        self.widgets["yun_flow_enabled"].configure(state="disabled" if locked else "normal")
        if locked:
            self._cancel_warm()
        else:
            self._schedule_warm()
        for name in PAGES:
            self.widgets[name].configure(state="disabled" if locked and name not in (self.school, "advanced") else "normal")

    def _rounded_button(self, role, fill, hover, outline, *, school):
        name = f"{school}.{role}.border"
        if name not in self.button_frames:
            radius = self.px(9 if role in ("Nav", "Selected", "Link", "FlowTab", "FlowSelected") else 6)
            size = (2 * radius + 3,) * 2
            frames = [ImageTk.PhotoImage(rounded_fill(size, radius, color, outline), master=self.canvas)
                      for color in (fill, hover, "#e5e2e8")]
            self.button_frames[name] = frames
            self.style.element_create(name, "image", frames[0], ("disabled", frames[2]), ("active", frames[1]),
                                      border=(radius, self.px(4), radius, self.px(4)), sticky="nsew")
        children = self.style.layout("TButton")[0][1]["children"]
        self.style.layout(f"{school}.{role}.TButton", [(name, {"sticky": "nsew", "children": children})])

    def _form_field(self, style_name, fill, outline, *, school):
        combo = style_name.endswith("TCombobox")
        control = "Combobox" if combo else "Entry"
        prefix = f"{school}.{style_name}"
        accent, title_ink = PALETTES[school][0], TITLE_INK[school]
        field, arrow = prefix + ".field", prefix + ".downarrow"
        p = self.px
        if field not in self.form_frames:
            size = (p(17), p(17))
            plates = [ImageTk.PhotoImage(rounded_fill(size, p(6), color, stroke), master=self.canvas)
                      for color, stroke in ((fill, outline), (fill, accent), ("#ebe8ed", "#c8c1ca"))]
            self.style.element_create(field, "image", plates[0], ("disabled", plates[2]), ("focus", plates[1]),
                                      border=(p(5), p(3), p(5), p(3)), sticky="nsew")
            if combo:
                for stroke in (title_ink, "#777180"):
                    chevron = Image.new("RGBA", (p(18), p(10)))
                    ImageDraw.Draw(chevron).line(((p(4), p(3)), (p(8), p(7)), (p(12), p(3))),
                                                 fill=stroke, width=max(1, p(1.5)), joint="curve")
                    plates.append(ImageTk.PhotoImage(chevron, master=self.canvas))
                self.style.element_create(arrow, "image", plates[3], ("disabled", plates[4]), sticky="")
            self.form_frames[field] = plates
        contents = [(control + ".padding", {"sticky": "nsew", "children": [
            (control + ".textarea", {"sticky": "nsew"})]})]
        if combo:
            contents.insert(0, (arrow, {"side": "right", "sticky": "ns"}))
        self.style.layout(prefix, [(field, {"sticky": "nsew", "children": contents})])

    def _rail_button(self, name, x, y, width, height, role):
        self.control(name, x, y, width, height)
        school, bounds = self.building.school, self._control_box(name)
        key = school, bounds, role
        if key not in self.rail_tiles:
            _, soft, paper, _, dirty = PALETTES[school]
            underlay = self.build_composite.crop(bounds).convert("RGBA")
            frames = []
            for color in (soft if role == "Selected" else paper, dirty, "#e5e2e8"):
                surface = underlay.copy()
                surface.alpha_composite(rounded_fill(surface.size, self.px(9), color, "#fffafa"))
                frames.append(ImageTk.PhotoImage(surface, master=self.canvas))
            self.rail_tiles[key] = frames
        self.building.rail_tiles[name] = role, self.rail_tiles[key]

    def _prepare_rail_button(self, name, school):
        element = name + ".rail.border"
        style = self.style
        if name not in self.rail_frames:
            frames = [tk.PhotoImage(master=self.canvas, width=1, height=1) for _ in range(3)]
            self.rail_frames[name] = frames
            style.element_create(element, "image", frames[0], ("disabled", frames[2]), ("active", frames[1]),
                                 border=(self.px(9), self.px(4), self.px(9), self.px(4)), sticky="nsew")
        children = style.layout("TButton")[0][1]["children"]
        for variant in ("Nav", "Selected", "Link"):
            style.layout(f"{name}.{school}.{variant}.TButton", [(element, {"sticky": "nsew", "children": children})])

    def _apply_rail_button(self, name, role, tiles):
        if self.rail_source.get(name) is not tiles:
            for target, source in zip(self.rail_frames[name], tiles):
                target.configure(width=source.width(), height=source.height())
                target.tk.call(str(target), "copy", str(source))
            self.rail_source[name] = tiles
        self._set_style(name, f"{name}.{self.school}.{role}.TButton")

    def _set_style(self, name, style):
        widget = self.widgets[name]
        if str(widget.cget("style")) != style:
            widget.configure(style=style)

    def _copy_to_photo(self, target, tile):
        photo = ImageTk.PhotoImage(tile, master=self.canvas)
        target.configure(width=tile.width, height=tile.height)
        target.blank()
        target.tk.call(str(target), "copy", str(photo))

    def _update_opacity_text(self, *args):
        self.opacity_text.set(f"{self.app.overlay.opacity.get()}%")
        if "overlay_opacity" in self.visible:
            x1, _, x2, _ = self.control_bbox("overlay_opacity")
            self._draw_slider_track(x2 - x1)

    def _style_opacity_slider(self, *, school):
        prefix = f"{school}.opacity"
        accent, _, paper, _, _ = PALETTES[school]
        if school not in self.slider_frames:
            size = (self.px(18),) * 2
            track = tk.PhotoImage(master=self.canvas, width=1, height=self.px(28))
            normal = ImageTk.PhotoImage(rounded_fill(size, size[0] // 2, paper, accent), master=self.canvas)
            focus = ImageTk.PhotoImage(rounded_fill(size, size[0] // 2, accent, "white"), master=self.canvas)
            self.slider_frames[school] = track, normal, focus
            self.style.element_create(prefix + ".trough", "image", track, sticky="nsew")
            self.style.element_create(prefix + ".slider", "image", normal, ("focus", focus))
        style = f"{school}.Horizontal.TScale"
        self.style.configure(style, background=paper)
        self.style.layout(style, [(prefix + ".trough", {"sticky": "nsew", "children": [
            (prefix + ".slider", {"side": "left", "sticky": ""})]})])

    def _draw_slider_track(self, width):
        percent = self.app.overlay.opacity.get()
        stamp = self.school, width, percent
        if self.slider_stamp == stamp:
            return
        self.slider_stamp = stamp
        height, knob = self.px(28), self.px(18)
        left, right = knob // 2, width - knob // 2
        track_width, track_height = right - left, self.px(7)
        progress = round(track_width * (percent - 30) / 70)
        track = rounded_fill((track_width, track_height), self.px(4), PALETTES[self.school][1])
        if progress > 0:
            fill = rounded_fill((max(track_height, progress), track_height), self.px(4), self.rule)
            track.alpha_composite(fill)
        tile = Image.new("RGBA", (width, height))
        tile.alpha_composite(track, (left, (height - track_height) // 2))
        self._copy_to_photo(self.slider_frames[self.school][0], tile)

    def _open_overlay_settings(self):
        if self.page != "advanced":
            self.app.select_school("advanced")
        if self.page == "advanced":
            if self.displayed_layout and self.displayed_layout.page == "advanced":
                self._focus("overlay_opacity")
            else:
                self.pending_focus = "overlay_opacity"

    def _queue_draw(self, event=None):
        if self.pending_draw is None:
            self.pending_draw = self.canvas.after_idle(self.draw)

    def _on_destroy(self, event):
        self._pause_save_shimmer()
        self._cancel_warm()
        if self.pending_overlay is not None:
            self.canvas.after_cancel(self.pending_overlay)
            self.pending_overlay = None
        self.app.overlay.opacity.trace_remove("write", self.opacity_trace)
        if self.pending_draw is not None:
            self.canvas.after_cancel(self.pending_draw)
            self.pending_draw = None

    def _wheel(self, event):
        if self.vertical.winfo_ismapped():
            self.canvas.yview_scroll(-int(event.delta / 120), "units")
            return "break"

    def _reveal_focus(self, event):
        name = self.control_names.get(event.widget)
        if name in self.visible:
            self._reveal(name)

    def _tab(self, event, offset=1):
        names = [name for name in self.tab_order if str(self.widgets[name].cget("state")) != "disabled"]
        if not names:
            return
        name = self.control_names.get(event.widget)
        i = names.index(name) + offset if name in names else (0 if offset == 1 else -1)
        self._focus(names[i % len(names)])
        return "break"

    def _focus(self, name):
        self._reveal(name)
        self.canvas.update_idletasks()
        self.widgets[name].focus_set()

    def _reveal(self, name):
        canvas = self.canvas
        if not self.last_layout or name not in self.visible:
            return
        x1, y1, x2, y2 = self.control_bbox(name)
        for start, end, available, view, total, move in (
                (x1, x2, canvas.winfo_width(), canvas.canvasx(0), self.last_layout[1], canvas.xview_moveto),
                (y1, y2, canvas.winfo_height(), canvas.canvasy(0), self.last_layout[2], canvas.yview_moveto)):
            if start < view:
                move(max(0, (start - 4) / total))
            elif end > view + available:
                move(min(1, (end + 4 - available) / total))

    def control_bbox(self, name):
        owner = self.control_surfaces[name]
        bounds = owner.bbox(self.windows[name])
        if owner == self.canvas:
            return bounds
        ox, oy, _, _ = self.displayed_layout.body_bounds
        x1, y1, x2, y2 = bounds
        return x1 + ox, y1 + oy, x2 + ox, y2 + oy

    def text(self, x, y, value, size=BODY, *, bold=False, color=None, anchor="w"):
        return self.ink.create_text(self.ink_x(x), self.ink_y(y), text=value,
                                    fill=color or TITLE_INK[self.building.school], anchor=anchor,
                                    font=self.font(size, bold), tags=self.building.tag)

    def ink_x(self, x):
        return self.px(x) - self.ink_origin[0]

    def ink_y(self, y):
        return self.px(y) - self.ink_origin[1]

    def line(self, x, y, right):
        self.ink.create_line(self.ink_x(x), self.ink_y(y), self.ink_x(right), self.ink_y(y),
                             fill=DIVIDERS[self.building.school], tags=self.building.tag)

    def control(self, name, x, y, width, height=FIELD_HEIGHT):
        self.building.controls[name] = tuple(self.px(n) for n in (x, y, width, height))
        if name.endswith("_help"):
            self._make_help_badge(name)

    def _switch_control(self, name, x, y):
        widget = self.widgets[name]
        width = widget.winfo_reqwidth() / self.scale
        self.control(name, x, y, width, widget.winfo_reqheight() / self.scale)
        return x + width

    def _control_box(self, name):
        x, y, width, height = self.building.controls[name]
        top = y - height // 2
        return x, top, x + width, top + height

    def _make_help_badge(self, name):
        accent, _, paper, _, _ = PALETTES[self.building.school]
        underlay = self.build_composite.crop(self._control_box(name)).convert("RGBA")
        frames = []
        for fill in (paper, accent):
            patch = underlay.copy()
            patch.alpha_composite(rounded_fill(patch.size, patch.width // 2, fill, accent))
            frames.append(ImageTk.PhotoImage(patch, master=self.canvas))
        self.building.badge_tiles[name] = frames

    def _draw_help_badge(self, name):
        if name not in self.visible:
            return
        badge = self.widgets[name]
        focused = badge.focus_get() == badge
        photo = self.displayed_layout.badge_tiles[name][focused]
        badge.delete("all")
        badge.create_image(0, 0, anchor="nw", image=photo)
        badge.create_text(photo.width() / 2, photo.height() / 2, text="?", font=self.font(CAPTION, True),
                          fill="white" if focused else self.accent)

    def draw(self):
        self.pending_draw = None
        canvas = self.canvas
        avail_w, avail_h = canvas.winfo_width(), canvas.winfo_height()
        if avail_w < 2 or avail_h < 2:
            return
        width = max(self.px(MIN_CONTENT[0]), avail_w)
        height = max(self.px(MIN_CONTENT[1]), avail_h)
        root = self.app.root
        if root.winfo_height() < self.px(MIN_CONTENT[1]) + (self.horizontal.winfo_reqheight() if width > avail_w else 0):
            self.vertical.grid(row=0, column=1, sticky="ns")
        else:
            self.vertical.grid_remove()
        if root.winfo_width() < self.px(MIN_CONTENT[0]) + (self.vertical.winfo_reqwidth() if height > avail_h else 0):
            self.horizontal.grid(row=1, column=0, sticky="ew")
        else:
            self.horizontal.grid_remove()
        key = self.page, self.school
        stamp = key, width, height
        if stamp == self.last_layout:
            self._schedule_save_shimmer()
            self._schedule_warm()
            return
        self.hide_hint()
        self._pause_save_shimmer()
        size = self.scale, width, height
        new_size = size != self.layout_size
        if new_size:
            self._cancel_warm()
            self.art.clear_scenes()
            self.rail_source.clear()
            self.rail_tiles.clear()
            self.shell_backdrops.clear()
            old_layouts = tuple(self.layouts.values())
            self.layouts.clear()
            for page in self.mounted_bodies.keys() - {self.page}:
                canvas.itemconfigure(self.body_windows[page], state="hidden")
                self.mounted_bodies.pop(page)
            self.layout_size = size
            canvas.configure(scrollregion=(0, 0, width, height))
        if self.palette_school != self.school:
            self._apply_palette()
            self.palette_school = self.school
        if key not in self.layouts:
            self.layouts[key] = self._build_layout(key)
        self._display_layout(self.layouts[key])
        self.last_layout = stamp
        self._schedule_save_shimmer()
        if new_size:
            for layout in old_layouts:
                canvas.delete(layout.tag)
                self.bodies[layout.page].delete(layout.tag)
        name, self.pending_focus = self.pending_focus, None
        if name in self.visible:
            self._reveal(name)
            self.widgets[name].focus_set()
        self._schedule_warm()

    def _build_layout(self, key):
        canvas = self.canvas
        page, school = key
        _, width, height = self.layout_size
        w, h = width / self.scale, height / self.scale
        rail = min(310, max(181, w * .205))
        tabs = [(name, 81 + i * 40, max(33, self.widgets[name].winfo_reqheight() / self.scale))
                for i, name in enumerate(PAGES)]
        nav_bottom = self.px(tabs[-1][1]) + (self.px(tabs[-1][2]) + 1) // 2
        left, right = rail + 20, w - 20
        mid = (left + right) / 2
        foot, bottom = h - 60, h - 75
        split = bottom - min(221, max(177, h * .279))
        if page == "feitian":
            split -= 13
        top = 77
        # The illustration is strongest in the rail and gutters. Denser input areas
        # get a stronger veil. These opacities apply only to the background layer.
        sections = [(left, 10, right, top - 10, 12, .88),
                    (left, top, right, split - 12, 12, .87),
                    (left, split, mid - 6, bottom, 12, .85),
                    (mid + 6, split, right, bottom, 12, .86),
                    (left, foot, right, h - 10, 12, .92)]
        if page == "advanced":
            sections = [sections[0], (left, top, right, top + 139, 12, .87),
                        (left, top + 150, right, top + 286, 12, .87), sections[-1]]
        panels = [(*[self.px(n) for n in box[:5]], box[5]) for box in sections]
        self.build_composite = self.art.render(school, (width, height), self.px(rail), panels, PALETTES[school][0],
                                               navigation_bottom=nav_bottom)
        if school not in self.shell_backdrops:
            # The body covers all page-specific panels inside this shared image.
            self.shell_backdrops[school] = ImageTk.PhotoImage(self.build_composite, master=canvas)
        backdrop = self.shell_backdrops[school]
        layout = self.building = PageLayout(page, school, backdrop, self.art.portrait_box,
                                            f"page:{page}:{school}:{self.scale}:{width}:{height}")
        body = self.bodies[page]
        layout.body_bounds = tuple(self.px(n) for n in (left, top, right, bottom))
        layout.body_backdrop = ImageTk.PhotoImage(self.build_composite.crop(layout.body_bounds), master=body)
        self.ink, self.ink_origin = canvas, (0, 0)
        self._navigation(rail, h, tabs)
        self._header(left, right)
        self.ink, self.ink_origin = body, layout.body_bounds[:2]
        if page == "advanced":
            self._advanced(left, right, top)
        else:
            self._capture_title(left, top, "快捷键设置", "capture_help" if page == "yunchang" else "ft_capture_help")
            if school == "yunchang":
                self._yunchang(left, right, top, split - 12)
            else:
                self._feitian(left, right, top, split - 12)
            self._settings(left, right, split, bottom)
        self.ink, self.ink_origin = canvas, (0, 0)
        self._footer(left, right, foot, h)
        canvas.itemconfigure(layout.tag, state="hidden")
        body.itemconfigure(layout.tag, state="hidden")
        self.building = self.build_composite = None
        return layout

    def _place_body_controls(self, layout):
        body = self.bodies[layout.page]
        previous = self.body_placements.get(layout.page, {})
        ox, oy, _, _ = layout.body_bounds
        placement = {}
        for name, (x, y, width, height) in layout.controls.items():
            if self.control_surfaces[name] != body:
                continue
            dimensions = x - ox, y - oy, width, height
            placement[name] = dimensions
            if previous.get(name) != dimensions:
                ix, iy, iw, ih = dimensions
                body.coords(self.windows[name], ix, iy)
                body.itemconfigure(self.windows[name], width=iw, height=ih, state="normal")
            if layout.page != "advanced":
                self._style_form_control(name, layout.school)
        self.body_placements[layout.page] = placement

    def _style_form_control(self, name, school):
        widget = self.widgets[name]
        widget_class = widget.winfo_class()
        if widget_class in ("TCombobox", "TEntry"):
            if not str(widget.cget("style")).endswith("Capture.TCombobox"):
                self._set_style(name, f"{school}.{widget_class}")
        elif widget_class == "TCheckbutton":
            self._set_style(name, self.switch_styles[school])
        elif name in ("import", "export"):
            self._set_style(name, f"{school}.Action.TButton")
        elif name == "overlay_opacity":
            self._set_style(name, f"{school}.Horizontal.TScale")

    def _mount_body(self, layout):
        page = layout.page
        previous = self.mounted_bodies.get(page)
        if previous is layout:
            return
        body = self.bodies[page]
        self._place_body_controls(layout)
        if previous is not None:
            body.itemconfigure(previous.tag, state="hidden")
            body.dtag(previous.tag, "ink")
        body.itemconfigure(self.body_images[page], image=layout.body_backdrop)
        body.addtag_withtag("ink", layout.tag)
        body.itemconfigure(layout.tag, state="normal")
        if previous is None or previous.body_bounds != layout.body_bounds:
            x1, y1, x2, y2 = layout.body_bounds
            item = self.body_windows[page]
            self.canvas.coords(item, x1, y1)
            self.canvas.itemconfigure(item, width=x2 - x1, height=y2 - y1, state="normal")
        self.mounted_bodies[page] = layout

    def _display_layout(self, layout):
        canvas = self.canvas
        previous = self.displayed_layout
        if previous is not None:
            canvas.itemconfigure(previous.tag, state="hidden")
            canvas.dtag(previous.tag, "ink")
            focused = str(canvas.tk.call("focus"))
            if previous.page != layout.page and focused.startswith(f"{self.bodies[previous.page]}."):
                self.widgets[layout.page].focus_set()
        self.displayed_layout = layout
        self._mount_body(layout)
        if previous is None or previous.page != layout.page:
            tk.Misc.tkraise(self.bodies[layout.page])
        if previous is None or previous.backdrop is not layout.backdrop:
            canvas.itemconfigure(self.background, image=layout.backdrop)
        canvas.addtag_withtag("ink", layout.tag)
        canvas.itemconfigure(layout.tag, state="normal")
        self.art.portrait_box = layout.portrait_box
        old, self.visible = self.visible, set(layout.controls)
        self.tab_order = [name for name in layout.controls if name not in ("status", "overlay_opacity_value")]
        for name in old - self.visible:
            if self.control_surfaces[name] == canvas:
                canvas.itemconfigure(self.windows[name], state="hidden")
        for name, dimensions in layout.controls.items():
            root_control = self.control_surfaces[name] == canvas
            if root_control or layout.page == "advanced":
                self._style_form_control(name, layout.school)
            if root_control and (previous is None or previous.controls.get(name) != dimensions):
                x, y, width, height = dimensions
                canvas.coords(self.windows[name], x, y)
                canvas.itemconfigure(self.windows[name], width=width, height=height, state="normal")
            if name in layout.rail_tiles:
                self._apply_rail_button(name, *layout.rail_tiles[name])
            if name in layout.badge_tiles:
                self._draw_help_badge(name)
        if previous is None or previous.wraplength != layout.wraplength:
            self.app.status_label.configure(wraplength=layout.wraplength)
        x1, y1, x2, y2 = self.control_bbox("save")
        p = self.px
        self.save_bounds = x1 - p(3), y1 - p(3), x2 + p(3), y2 + p(3)
        if layout.slider_width:
            self._draw_slider_track(layout.slider_width)

    def _cancel_warm(self):
        if self.pending_warm is not None:
            self.canvas.after_cancel(self.pending_warm)
            self.pending_warm = None

    def _schedule_warm(self):
        if (len(self.layouts) < 4 and self.pending_warm is None and not self.settings_locked
                and self.canvas.winfo_ismapped()):
            self.pending_warm = self.canvas.after(65, self._queue_warm)

    def _queue_warm(self):
        self.pending_warm = self.canvas.after_idle(self._warm_page)

    def request_overlay_warm(self):
        if self.pending_overlay is None:
            self.pending_overlay = self.canvas.after(50, self._queue_overlay_warm)

    def _queue_overlay_warm(self):
        self.pending_overlay = self.canvas.after_idle(self._warm_overlay)

    def _warm_overlay(self):
        self.pending_overlay = None
        app = self.app
        if not (app.closing or app.macro_enabled or app.device_starting or app.stopping
                or app.pending_enable_config is not None):
            app.prepare_overlay()

    def _warm_page(self):
        self.pending_warm = None
        app = self.app
        if app.closing or not self.canvas.winfo_ismapped():
            return
        if (self.pending_draw is None and not app.macro_enabled and not app.device_starting
                and not app.stopping and app.pending_enable_config is None and self.help_bubble is None
                and app.key_capture.box is None):
            current, other = ("yunchang", "feitian") if self.school == "yunchang" else ("feitian", "yunchang")
            for key in ((other, other), ("advanced", current), ("advanced", other), (current, current)):
                if key not in self.layouts:
                    self._prepare_palette(key[1])
                    layout = self.layouts[key] = self._build_layout(key)
                    if layout.page not in self.mounted_bodies:
                        self.canvas.tk.call("lower", self.bodies[layout.page], self.bodies[self.displayed_layout.page])
                        self._mount_body(layout)
                    self.art.portrait_box = self.displayed_layout.portrait_box
                    break
        self._schedule_warm()

    def _navigation(self, rail, h, tabs):
        p = self.px
        layout = self.building
        self.canvas.create_image(p(18), p(33), image=self.brand_icon, anchor="w", tags=(layout.tag, "brand"))
        self.text(62, 33, "妍姿助手", 21, bold=True)
        for name, y, height in tabs:
            self._rail_button(name, 18, y, rail - 33, height, "Selected" if layout.page == name else "Nav")
            if layout.page == name:
                self.canvas.create_rectangle(p(13), p(y - height / 2 + 2), p(16), p(y + height / 2 - 2),
                                             fill=PALETTES[layout.school][0], width=0, tags=layout.tag)
        height = max(33, self.widgets["overlay_settings"].winfo_reqheight() / self.scale)
        self._rail_button("overlay_settings", 18, h - 99, rail - 33, height, "Link")
        self.text(20, h - 63, "原作  @小柴胡", 12, color=MUTED)
        self.text(20, h - 43, "优化  @汜水月白", 12, color=MUTED)
        self.text(20, h - 23, "问题反馈临时群1137676197", 12, color=MUTED)

    def _header(self, left, right):
        layout = self.building
        heading = PAGES[layout.page]
        title = self.text(left + CARD_PAD, 38, heading, PAGE_TITLE, bold=True)
        start = self.canvas.bbox(title)[2] / self.scale + 22
        end = right - (CARD_PAD if layout.page == "advanced" else 237)
        layout.wraplength = self.px(end - start - 14)
        # Native requested width keeps short status messages compact, while
        # wraplength gives long running sequences the rest of the header.
        self.control("status", start, 38, 0, 0)
        if layout.page == "advanced":
            return
        self.text(right - 218, 38, "助手开关快捷键")
        self.control("toggle" if layout.school == "yunchang" else "ft_toggle", right - 100, 38, 82)

    def _section_title(self, left, top, title):
        return self.text(left + CARD_PAD, top + 24, title, SECTION_TITLE, bold=True)

    def _help(self, name, label):
        x = (self.ink.bbox(label)[2] + self.ink_origin[0]) / self.scale + 6
        y = (self.ink.coords(label)[1] + self.ink_origin[1]) / self.scale
        self.control(name, x, y, 19, 19)
        return x + 19

    def _capture_title(self, left, top, title, help_badge):
        help_right = self._help(help_badge, self._section_title(left, top, title))
        self.text(help_right + 9, top + 24, "双击键位框录入", COLUMN_LABEL, color=MUTED)

    def _advanced(self, left, right, top):
        self._capture_title(left, top, "最低血量专用触发按键", "advanced_capture_help")
        x = left + CARD_PAD
        for i, (label, key) in enumerate((("上元点鬟", "sy_low"), ("翔鸾舞柳", "xl_low"))):
            y = top + 65 + 41 * i
            self.text(x, y, label)
            self.control(key, x + 132, y, 154)
        top += 150
        self._section_title(left, top, "悬浮窗设置")
        y = top + 64
        width = min(420, right - x - 260)
        self._help("overlay_opacity_help", self.text(x, y, "不透明度"))
        self.control("overlay_opacity", x + 200, y, width, 29)
        self.building.slider_width = self.px(width)
        self.control("overlay_opacity_value", x + 211 + width, y, 45, 24)
        y += 38
        label = "助手流程切换键" if self.building.school == "yunchang" else "自动／手动目标切换键"
        self._help("overlay_toggle_help", self.text(x, y, label))
        self.control("overlay_toggle", x + 200, y, 188)

    def _column_headers(self, left, right, top, columns):
        self.ink.create_rectangle(self.ink_x(left + 10), self.ink_y(top + 43), self.ink_x(right - 10), self.ink_y(top + 69),
                                  fill=PALETTES[self.building.school][2], width=0, tags=self.building.tag)
        return [self.text(x, top + 56, title, COLUMN_LABEL, bold=True, color=MUTED) for x, title in columns]

    def _yunchang(self, left, right, top, bottom):
        x = left + CARD_PAD
        inner = right - left - 2 * CARD_PAD
        columns = [x + inner * fraction for fraction in (0, .32, .66)]
        titles = ("技能", "游戏第1快捷键", "游戏第2快捷键")
        headers = self._column_headers(left, right, top, zip(columns, titles))
        self._help("keybinding_help", headers[2])
        start = top + 69
        step = (bottom - 8 - start) / (len(SKILLS) + 2)
        width = min(150, inner * .20)
        for i, (label, prefix) in enumerate(SKILLS):
            y = start + (i + .5) * step
            if i:
                self.line(x, start + i * step, right - CARD_PAD)
            self.text(x, y, label)
            self.control(prefix + "1", columns[1], y, width)
            self.control(prefix + "2", columns[2], y, width)
        for i, (label, key) in enumerate((("选择最低血量", "target_low_key"), ("选择盟友", "target_ally_key")), len(SKILLS)):
            self.line(x, start + i * step, right - CARD_PAD)
            y = start + (i + .5) * step
            self._help(key + "_help", self.text(x, y, label))
            self.control(key, columns[1], y, width)

    def hide_hint(self):
        if self.help_bubble is not None:
            self.help_bubble.destroy()
            self.help_bubble = None

    def show_hint(self, badge, text, with_image):
        self.hide_hint()
        canvas = self.canvas
        margin = self.px(5)
        top = badge.winfo_rooty() - canvas.winfo_rooty()
        below = top + badge.winfo_height() + margin
        space_below = canvas.winfo_height() - below
        bubble = self.help_bubble = tk.Frame(canvas, bg=self.paper, highlightthickness=1,
                                              highlightbackground=self.rule, padx=self.px(9), pady=self.px(7))
        label = tk.Label(bubble, text=text, bg=self.paper, fg=INK, font=self.font(BODY, with_image),
                         justify="left", wraplength=min(self.px(448), canvas.winfo_width() - self.px(30)))
        label.pack(anchor="w")
        above = space_below < (self.px(160) if with_image else label.winfo_reqheight() + self.px(16)) and top > space_below
        available = top - margin if above else space_below
        if with_image:
            with Image.open(self.guide_path) as picture:
                picture.thumbnail((max(1, canvas.winfo_width() - 30), max(1, available - self.px(48))),
                                  Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(picture, master=canvas)
            illustration = tk.Label(bubble, image=photo, bg=self.paper, bd=0)
            illustration.image = photo
            illustration.pack(pady=(4, 0))
        bubble.update_idletasks()
        if self.help_bubble is not bubble:
            return
        left = badge.winfo_rootx() - canvas.winfo_rootx()
        x = max(0, min(left, canvas.winfo_width() - bubble.winfo_reqwidth() - margin))
        y = max(0, top - margin - bubble.winfo_reqheight()) if above else below
        bubble.place(x=x, y=y)
        bubble.lift()

    def _feitian(self, left, right, top, bottom):
        # These are display rows. The engine's phase groups remain the source of
        # truth for the two confirmation points and the six ordered bindings.
        rows = (
            ("助手热键", (("ft_begin", "非橙武爆发"), ("ft_cw_begin", "橙武爆发"), ("ft_confirm", "确认／恢复"))),
            ("常态刷血", tuple((key, label) for key, label, _ in FEITIAN_GROUPS[1])),
            ("召宠", tuple((key, label) for key, label, _ in FEITIAN_GROUPS[2])),
            ("献祭召蝶", tuple((key, label) for key, label, _ in FEITIAN_GROUPS[3])),
            ("橙武收尾", tuple((key, label.removeprefix("游戏：")) for key, label in CW_FIELDS if key != "ft_cw_begin")),
        )
        x, end = left + CARD_PAD, right - CARD_PAD
        category_width = min(162, max(133, (end - x) * .19))
        fields_x = x + category_width
        cell = (end - fields_x) / 3
        width = max(87, min(107, cell * .39 + 6))
        start = top + 69
        step = (bottom - 8 - start) / len(rows)
        self._column_headers(left, right, top, ((x, "分类"), (fields_x, "动作与键位")))
        for i, (title, fields) in enumerate(rows):
            y = start + (i + .5) * step
            if i:
                self.line(fields_x if i == 3 else x, start + i * step, end)
            if i == 2:
                self.text(x, y + step / 2, "爆发流程", bold=True)
            if i in (2, 3):
                self.text(fields_x - 12, y, title, CAPTION, color=PALETTES[self.building.school][0], anchor="e")
            else:
                self.text(x, y, title, bold=True)
            for j, (key, label) in enumerate(fields):
                field_left = fields_x + cell * j
                field_end = fields_x + cell * (j + 1) - (12 if j < 2 else 0)
                if key == "ft_pet":
                    label = "宠物栏蝶鸾"
                elif key == "ft_target_key":
                    label = "最低血量队友"
                self.text(field_left, y, label)
                self.control(key, field_end - width, y, width)

    def _yun_flow_timeline(self, left, top, card, value_offset):
        x = left + CARD_PAD
        tab_width = (card - 2 * CARD_PAD - 12) / 3
        for index, flow in enumerate(YUN_FLOW_IDS):
            self.control(f"flow_tab_{flow}", x + index * (tab_width + 6), top + 55, tab_width)

        value_x = left + value_offset
        self._switch_control("yun_flow_enabled", value_x - 4, top + 24)
        accent, _, paper, _, _ = PALETTES["yunchang"]
        steps = (("选人", "target_before"), ("使用 GCD 技能", None),
                 ("选人", "target_after"), ("回雪", None))
        first, gap = top + 86, 29
        last = first + gap * (len(steps) - 1)
        center = self.ink_x(x + 7)
        tags = self.building.tag, "yun-flow-path"
        self.ink.create_line(center, self.ink_y(first), center, self.ink_y(last),
                             fill=accent, width=self.px(2), tags=tags)
        radius = self.px(5)
        for index, (label, field) in enumerate(steps):
            y = first + index * gap
            cy = self.ink_y(y)
            self.ink.create_oval(center - radius, cy - radius, center + radius, cy + radius,
                                 fill=accent if index == 0 else paper, outline=accent, width=self.px(2), tags=tags)
            self.ink.addtag_withtag("yun-flow-path", self.text(x + 22, y, label, bold=True))
            if field:
                self.control(field, value_x, y, min(186, card - value_offset - CARD_PAD))

        switch_end = self._switch_control("wanqing", value_x - 4, last)
        self.control("wanqing_help", switch_end + 5, last, 19, 19)

    def _settings(self, left, right, top, bottom):
        yun = self.building.school == "yunchang"
        mid = (left + right) / 2
        card = mid - left - 6
        other = mid + 6
        flow_title = self._section_title(left, top, "助手流程设置" if yun else "爆发设置")
        timing_title = self._section_title(other, top, "时间设置")
        if not yun:
            self._help("burst_help", flow_title)
        self._help("timing_help" if yun else "ft_timing_help", timing_title)
        first = top + 56
        gap = (bottom - 20 - first) / 3
        value_offset = max(118, card * .47)
        # All four settings cards use the same label column, value column and
        # baseline grid. Leave space after each value for its unit.
        field_width = min(186, card - value_offset - 52)
        if yun:
            self._yun_flow_timeline(left, top, card, value_offset)
            right_fields = (("接回雪延迟", "delay_ms", "ms"),
                            ("二段回雪时间", "loop_interval_s", "s"),
                            ("选人后等待", "target_delay_ms", "ms"))
        else:
            self._switch_control("ft_use_macro", left + CARD_PAD - 4, first)
            self.text(left + CARD_PAD, first + gap, "游戏内宏按键")
            self.control("ft_macro_key", left + value_offset, first + gap, field_width)
            self.text(left + CARD_PAD, first + 2 * gap, "手动爆发时，见圣蝎、碧蝶后依次确认。", CAPTION, color=MUTED)
            self.text(left + CARD_PAD, first + 3 * gap, "使用游戏宏时，见碧蝶后按通用确认键。", CAPTION, color=MUTED)
            right_fields = (("刷血按键间隔", "ft_loop_ms", "ms"), ("爆发按键间隔", "ft_burst_ms", "ms"),
                            ("迷仙引梦", "ft_plant", ""))
            self.text(other + CARD_PAD, first + 3 * gap, "迷仙引梦每 20 秒补放，留空关闭。", CAPTION, color=MUTED)
        for i, (label, key, unit) in enumerate(right_fields):
            y = first + i * gap
            self.text(other + CARD_PAD, y, label)
            self.control(key, other + value_offset, y, field_width)
            if unit:
                self.text(other + value_offset + field_width + 9, y, unit, COLUMN_LABEL, color=MUTED)

    def mark_settings_changed(self, dirty):
        if dirty != self.save_dirty:
            self.save_dirty = dirty
            self._style_save_button()
            self._pause_save_shimmer()
            if self.pending_draw is None:
                self._sync_save_shimmer()

    def _pause_save_shimmer(self):
        if self.pending_save_glow is not None:
            self.canvas.after_cancel(self.pending_save_glow)
            self.pending_save_glow = None
        self.save_shimmer.stop()

    def _schedule_save_shimmer(self):
        if self.save_dirty and self.pending_save_glow is None and self.save_shimmer.timer is None:
            self.pending_save_glow = self.canvas.after(120, self._sync_save_shimmer)

    def _sync_save_shimmer(self):
        self.pending_save_glow = None
        if self.save_dirty and self.save_bounds and self.canvas.winfo_ismapped():
            self.save_shimmer.start(self.save_bounds, self.px(5))
        else:
            self.save_shimmer.stop()

    def _style_save_button(self, school=None):
        role = "Unsaved" if self.save_dirty else "Primary"
        self._set_style("save", f"{school or self.palette_school or self.school}.{role}.TButton")

    def _footer(self, left, right, foot, h):
        y = (foot + h - 10) / 2
        switch_end = self._switch_control("foreground_guard", left + 14, y)
        self.text(switch_end + 8, y, "请在游戏窗口启停助手", 12, color=MUTED)
        for name, offset, width in (("import", 310, 85), ("export", 215, 85), ("save", 120, 104)):
            height = max(32, self.widgets[name].winfo_reqheight() / self.scale)
            self.control(name, right - offset, y, width, height)

OVERLAY_COLORS = {
    "yunchang": ("#302532", "#ba6582", "#f1acc3", "#fff0f5"),
    "feitian": ("#2b2537", "#9f80c9", "#dcc1f5", "#faf0ff"),
}
FEITIAN_TARGET_LABELS = ("自动目标", "手动目标")


class StatusOverlay:
    """A topmost, draggable display for the active flow and targeting mode."""

    def __init__(self, root):
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.geometry("+24+80")
        self.scale = max(.85, float(root.tk.call("tk", "scaling")) * .75)
        self.pad = self.px(14)
        self.radius = self.px(11)
        self.school = "yunchang"
        self.fill, self.outline, self.active_fill, self.active_rim = OVERLAY_COLORS[self.school]
        self.position = ""
        self.drag_offset = (0, 0)
        self.surface = tk.Canvas(self.window, bg=self.fill, bd=0, highlightthickness=0)
        self.surface.pack()
        self.plate = self.surface.create_image(0, 0, anchor="nw")
        self.heading = tk.Label(self.surface, bg=self.fill, fg="#fff7fb", anchor="w", bd=0,
                                font=(FONT, -self.px(16), "bold"), cursor="fleur")
        self.heading_item = self.surface.create_window(self.pad, self.px(9), window=self.heading, anchor="nw")
        self.heading.bind("<ButtonPress-1>", self._start_drag)
        self.heading.bind("<B1-Motion>", self._drag)
        self.flow_width = self.mode_width = 0
        self.protection_glow = EdgeShimmer(self.surface)
        self.step_font = tkfont.Font(root=self.window, family=FONT, size=-self.px(13), weight="bold")
        self.last_flow = None
        self.active_step = None
        self.last_mode = None
        self.stopped = False
        self.animation = None
        self.chips = []
        self.opacity = tk.IntVar(self.window, 100)
        self.plate_key = None
        self.window_shape = None
        self.window.bind("<Configure>", self._round_window)
        self.window.bind("<Map>", self._round_window)
        self.surface.bind("<Destroy>", lambda event: self._cancel_glow())

    def px(self, logical):
        return round(logical * self.scale)

    def _round_window(self, event):
        if event.widget != self.window or sys.platform != "win32":
            return
        width, height = self.window.winfo_width(), self.window.winfo_height()
        size = width, height
        if self.window_shape == size or min(size) <= 2 * self.radius:
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
        gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        gdi32.CreateRoundRectRgn.restype = wintypes.HANDLE
        gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
        # Tk exposes its client HWND; the native outer shell owns the region.
        hwnd = user32.GetAncestor(self.window.winfo_id(), 2)  # GA_ROOT
        region = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, 2 * self.radius, 2 * self.radius)
        if region:
            if user32.SetWindowRgn(hwnd, region, True):
                self.window_shape = size  # Windows now owns the region.
            else:
                gdi32.DeleteObject(region)

    def _resize_surface(self):
        inner = max(self.heading.winfo_reqwidth(), self.flow_width, self.mode_width)
        size = inner + 2 * self.pad, self.px(113)
        key = size, self.school, self.stopped
        if key != self.plate_key:
            border = "#837683" if self.stopped else self.outline
            self.plate_image = ImageTk.PhotoImage(rounded_fill(size, self.radius, self.fill, border), master=self.surface)
            self.surface.itemconfigure(self.plate, image=self.plate_image)
            self.surface.configure(width=size[0], height=size[1])
            self.plate_key = key
        self.surface.itemconfigure(self.heading_item, width=inner)

    def _work_areas(self):
        """Return individual work rectangles, primary first, in Tk's desktop coordinates."""
        fallback = [(0, 0, self.window.winfo_screenwidth(), self.window.winfo_screenheight())]
        if sys.platform != "win32":
            return fallback
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                            ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                               callback_type, wintypes.LPARAM]
        areas = []

        @callback_type
        def collect(handle, dc, rect, data):
            info = MonitorInfo()
            info.size = ctypes.sizeof(info)
            if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
                r = info.work
                if r.right > r.left and r.bottom > r.top:
                    areas.append((bool(info.flags & 1), (r.left, r.top, r.right, r.bottom)))
            return True

        if user32.EnumDisplayMonitors(None, None, collect, 0) and any(primary for primary, _ in areas):
            return [rect for _, rect in sorted(areas, reverse=True)]
        return fallback

    def _restore_position(self):
        areas = self._work_areas()
        self.window.update_idletasks()
        title_width = self.window.winfo_reqwidth() - 2 * self.pad
        title_height = self.heading.winfo_reqheight()
        try:
            x, y = map(int, self.position.split(","))
        except ValueError:
            pass
        else:
            tx, ty = x + self.pad, y + self.px(9)
            # A reachable handle needs a continuous patch on one actual screen.
            for left, top, right, bottom in areas:
                visible_w = min(tx + title_width, right) - max(tx, left)
                visible_h = min(ty + title_height, bottom) - max(ty, top)
                if visible_w >= min(self.px(64), title_width) and visible_h >= min(self.px(14), title_height):
                    self.window.geometry(f"+{x}+{y}")
                    return
        left, top, _, _ = areas[0]
        self.position = ""
        self.window.geometry(f"+{left + 24}+{top + 80}")

    def _start_drag(self, event):
        self.drag_offset = (event.x_root - self.window.winfo_x(), event.y_root - self.window.winfo_y())

    def _drag(self, event):
        self._place(event.x_root - self.drag_offset[0], event.y_root - self.drag_offset[1])

    def _place(self, x, y):
        import ctypes
        metrics = ctypes.windll.user32.GetSystemMetrics
        left, top, width, height = (metrics(i) for i in (76, 77, 78, 79))
        x = max(left, min(x, left + width - max(100, self.window.winfo_reqwidth())))
        y = max(top, min(y, top + height - max(40, self.window.winfo_reqheight())))
        self.position = f"{x},{y}"
        self.window.geometry(f"+{x}+{y}")

    def set_opacity(self, value):
        percent = max(30, min(100, round(float(value))))
        if self.opacity.get() != percent:
            self.opacity.set(percent)
        self.window.attributes("-alpha", percent / 100)

    def settings(self):
        return {"overlay_opacity": str(self.opacity.get()), "overlay_position": self.position}

    def apply_settings(self, cfg):
        try:
            opacity = int(cfg["overlay_opacity"])
        except ValueError:
            opacity = 100
        self.set_opacity(opacity)
        self.position = cfg["overlay_position"]
        if self.window.state() != "withdrawn":
            self._restore_position()

    def _layout_flow(self, slots):
        surface = self.surface
        surface.delete("flow")
        self.chips.clear()
        p = self.px
        x, y = self.pad + p(2), p(55)
        for label in slots:
            if self.chips:
                surface.create_line(x, y, x + p(11), y, fill="#88758a", width=p(2), tags="flow")
                x += p(11)
            width = max(p(54), self.step_font.measure(label) + p(26))
            left, right = x + p(15), x + width - p(15)
            rim = surface.create_line(left, y, right, y, width=p(32), capstyle="round", tags="flow")
            fill = surface.create_line(left, y, right, y, width=p(29), capstyle="round", tags="flow")
            text = surface.create_text(x + width / 2, y, text=label, font=self.step_font, tags="flow")
            self.chips.append((rim, fill, text))
            x += width
        self.flow_width = x + p(2) - self.pad

    def _paint_step(self, index, colors):
        for item, color in zip(self.chips[index], colors):
            self.surface.itemconfigure(item, fill=color)

    def _cancel_glow(self):
        self.protection_glow.stop()
        if self.animation is not None:
            self.surface.after_cancel(self.animation)
            self.animation = None

    def _settle_highlight(self):
        self.animation = None
        self._paint_step(self.active_step, (self.outline, self.active_fill, self.fill))

    def _layout_mode(self, labels, selected, hotkey, switchable):
        surface, p = self.surface, self.px
        surface.delete("mode")
        y, height = p(92), p(25)
        widths = [max(p(53), self.step_font.measure(label) + p(22)) for label in labels]
        plate = rounded_fill((sum(widths), height), height // 2, "#46394a", "#776579")
        inset = max(1, p(1.5))
        index = labels.index(selected)
        selected_plate = rounded_fill((widths[index] - 2 * inset, height - 2 * inset),
                                      height // 2 - inset, self.active_fill, self.active_rim)
        plate.alpha_composite(selected_plate, (sum(widths[:index]) + inset, inset))
        self.mode_plate = ImageTk.PhotoImage(plate, master=surface)
        surface.create_image(self.pad, y, image=self.mode_plate, anchor="w", tags="mode")
        left = self.pad
        self.mode_segments = []
        for label, width in zip(labels, widths):
            is_current = label == selected
            item = surface.create_text(left + width / 2, y, text=label, font=self.step_font,
                                       fill=self.fill if is_current else "#eee4ee", tags="mode")
            self.mode_segments.append(item)
            if is_current:
                self.mode_text = item
            left += width
        self.mode_caption = self.keycap_text = None
        if switchable:
            left += p(12)
            label = "切换键"
            self.mode_caption = surface.create_text(left, y, text=label, font=self.step_font, anchor="w",
                                                    fill="#e0d1e1", tags="mode")
            left += self.step_font.measure(label) + p(7)
            key = key_label(hotkey) if hotkey else "未绑定"
            width = max(p(24), self.step_font.measure(key) + p(14)) if hotkey else self.step_font.measure(key)
            if hotkey:
                keycap = rounded_fill((width, p(22)), p(5), "#46394a", "#b5a4b6")
                self.keycap_image = ImageTk.PhotoImage(keycap, master=surface)
                surface.create_image(left, y, anchor="w", image=self.keycap_image, tags="mode")
            self.keycap_text = surface.create_text(left + width / 2, y, text=key, font=self.step_font,
                                                  fill="#fff7fb" if hotkey else "#e0d1e1", tags="mode")
            left += width
        self.mode_width = left + p(2) - self.pad

    def show(self, slots, manual, status, active=None, *, school="yunchang", hotkey="", protecting=False,
             stopped=False, flow_label="", flow_labels=(), switchable=True):
        is_hidden = self.window.state() == "withdrawn"
        if is_hidden and stopped:
            return
        self._render(slots, manual, status, active, school, hotkey, protecting, stopped, flow_label,
                     flow_labels, switchable)
        if is_hidden:
            self._restore_position()
            self.window.deiconify()

    def prepare(self, slots, manual, *, school="yunchang", hotkey="", flow_label="", flow_labels=(), switchable=True):
        if self.window.state() == "withdrawn":
            status = "等待触发" if school == "yunchang" else "常态刷血"
            self._render(slots, manual, status, None, school, hotkey, False, False, flow_label,
                         flow_labels, switchable)

    def _render(self, slots, manual, status, active, school, hotkey, protecting, stopped, flow_label,
                flow_labels, switchable):
        recolor = school != self.school
        self.school, self.stopped = school, stopped
        self.fill, self.outline, self.active_fill, self.active_rim = OVERLAY_COLORS[school]
        if recolor:
            for widget in (self.surface, self.heading):
                widget.configure(bg=self.fill)
        self.heading.configure(text=f"{PAGES[school]}  ·  {status}", fg="#ddd3de" if stopped else "#fff7fb")
        slots = tuple(slots)
        changed = slots != self.last_flow or recolor
        protecting = protecting and active is not None
        if changed or active != self.active_step or protecting != bool(self.protection_glow.items):
            self._cancel_glow()
            if changed:
                self.last_flow = slots
                self._layout_flow(slots)
            self.active_step = active
            for i in range(len(self.chips)):
                self._paint_step(i, ("#857284", "#403544", "#e8dfe8"))
            if protecting:
                self._paint_step(active, (self.active_rim, self.active_fill, self.fill))
                left, y, right, _ = self.surface.coords(self.chips[active][0])
                radius = self.px(15)
                self.protection_glow.start((left - radius, y - radius, right + radius, y + radius), radius)
            elif active is not None:
                self._paint_step(active, (self.active_rim, self.active_fill, self.fill))
                self.animation = self.surface.after(140, self._settle_highlight)
        if school == "feitian":
            labels, selected = FEITIAN_TARGET_LABELS, FEITIAN_TARGET_LABELS[bool(manual)]
            switchable = True
        else:
            labels = tuple(flow_labels) or (flow_label or "手动目标",)
            selected = flow_label if flow_label in labels else labels[0]
            switchable = switchable and len(labels) > 1
        mode = labels, selected, hotkey if switchable else "", switchable
        self.last_mode_args = manual, hotkey, flow_label, flow_labels, switchable
        if self.last_mode != mode or recolor:
            self.last_mode = mode
            self._layout_mode(*mode)
        self._resize_surface()

    def show_stopped(self):
        if self.last_flow is not None:
            manual, hotkey, flow_label, flow_labels, switchable = self.last_mode_args
            self.show(self.last_flow, manual, "助手已停止", school=self.school, hotkey=hotkey, stopped=True,
                      flow_label=flow_label, flow_labels=flow_labels, switchable=switchable)

    def hide(self):
        self._cancel_glow()
        self.last_flow = self.active_step = None
        self.window.withdraw()
