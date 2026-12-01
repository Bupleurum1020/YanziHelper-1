"""Illustrated settings pages with native, keyboard-accessible form controls."""

import math
import sys
import time
import tkinter as tk
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageTk

from app_config import CW_FIELDS, FEITIAN_GROUPS, KEY_FIELDS, SKILLS, TARGET_MODES, key_label, key_options, target_slots
from desktop_art import Backdrops, rounded_fill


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
DEFAULT_SIZE = (1160, 716)
MIN_CONTENT = (930, 674)
FONT = "Microsoft YaHei UI"
PAGE_TITLE, SECTION_TITLE, BODY, COLUMN_LABEL, CAPTION = 23, 18, 14, 13, 12
CARD_PAD = 18
FIELD_HEIGHT = 30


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
        self.control_names = {}
        self.visible = set()
        self.tab_order = []
        self.pending_draw = None
        self.last_layout = None
        self.save_shimmer = EdgeShimmer(self.canvas, width=self.px(4), segment=self.px(8), track_color="#8d4c68")
        self.save_dirty = False
        self.save_bounds = None
        self.background = self.canvas.create_image(0, 0, anchor="nw")
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.button_frames = {}
        self.rail_frames = {}
        self.rail_signatures = {}
        self.form_frames = {}
        self.slider_frames = {}
        self.slider_stamp = None
        self.palette_school = None
        self._build_controls()
        self.select("advanced" if app.cfg["advanced_open"] == "1" else self.school)
        self.canvas.bind("<Configure>", self._queue_draw)
        self.canvas.bind("<Destroy>", self._on_destroy)
        root.bind("<Tab>", self._tab)
        root.bind("<Shift-Tab>", lambda event: self._tab(event, -1))
        if root.tk.call("tk", "windowingsystem") == "x11":
            root.bind("<ISO_Left_Tab>", lambda event: self._tab(event, -1))

    def px(self, logical):
        return round(logical * self.scale)

    def font(self, size, bold=False):
        return (FONT, -self.px(size), "bold" if bold else "normal")

    def _build_controls(self):
        app, canvas = self.app, self.canvas
        for school, name in PAGES.items():
            self.widgets[school] = ttk.Button(canvas, text=name, command=lambda s=school: app.select_school(s))
        self.widgets["overlay_settings"] = ttk.Button(canvas, text="悬浮窗设置  ›", command=self._open_overlay_settings)
        self.widgets["status"] = app.status_label = tk.Label(
            canvas, text="● 已停止", fg=MUTED, font=self.font(COLUMN_LABEL), anchor="w", justify="left",
            bd=0, highlightthickness=0, padx=self.px(7))
        hints = {
            "capture_help": "双击键位框后按键录入。按 Esc 取消，按退格或 Delete 清空。也可以打开下拉列表选择。",
            "wanqing_help": "助手上一招发出翔舞时，紧接的那次风袖和回雪沿用当前目标。\n如需风袖留在翔舞的目标，请在回雪前选「助手不选人」。",
            "timing_help": "如果2段回雪卡不准，请调节这里的各项时间延迟",
            "keybinding_help": "快捷键设置方式",
            "target_low_key_help": "快捷键设置-剑心插件集-选择最低血量队友",
            "target_ally_key_help": "快捷键设置-目标选择-选择盟友",
            "burst_help": "使用手动爆发时，见圣蝎和碧蝶后分别确认。使用游戏内爆发宏时，见碧蝶后按通用确认键。",
            "ft_timing_help": "刷血间隔用于常态发键，爆发间隔用于手动爆发。",
            "overlay_opacity_help": "不透明度范围为 30% 至 100%，调整时即时应用。",
            "overlay_toggle_help": "在游戏中按这个键切换自动或手动选人。留空时不设切换键。",
        }
        for key, hint in hints.items():
            badge = tk.Canvas(canvas, highlightthickness=0, bd=0, takefocus=True, cursor="question_arrow")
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
            cb = ttk.Combobox(canvas, values=[key_label(option) for option in key_options(key)],
                              state="readonly", font=self.font(BODY))
            cb.set(key_label(app.cfg[key]))
            cb.bind("<<ComboboxSelected>>", lambda event: app.refresh_hotkey_cache())
            self.widgets[key] = app.key_combos[key] = cb
            setattr(app, f"cb_{key}", cb)
            app.all_combos.append(cb)
        self.widgets["overlay_opacity"] = ttk.Scale(canvas, orient="horizontal", from_=30, to=100,
                                                    variable=app.overlay.opacity, command=app.overlay.set_opacity,
                                                    takefocus=True, style="Overlay.Horizontal.TScale")
        self.widgets["overlay_opacity"].bind("<Button-1>", lambda e: e.widget.focus_set())
        self.opacity_text = tk.StringVar(canvas)
        self._update_opacity_text()
        self.opacity_trace = app.overlay.opacity.trace_add("write", self._update_opacity_text)
        self.widgets["overlay_opacity_value"] = tk.Label(canvas, textvariable=self.opacity_text,
                                                          font=self.font(BODY, True), anchor="w", bd=0)
        for field, value in zip(("target_before", "target_after"), target_slots(app.cfg)):
            combo = ttk.Combobox(canvas, state="readonly", values=list(TARGET_MODES.values()), font=self.font(BODY))
            combo.set(TARGET_MODES.get(value, value))
            combo.bind("<<ComboboxSelected>>", lambda event: app.refresh_save_reminder())
            self.widgets[field] = combo
            app.all_combos.append(combo)
        self.entry_values = {}
        for key in ("delay_ms", "loop_interval_s", "target_delay_ms", "ft_loop_ms", "ft_burst_ms"):
            self.entry_values[key] = tk.StringVar(canvas, value=app.cfg[key])
            entry = ttk.Entry(canvas, font=self.font(BODY), textvariable=self.entry_values[key])
            self.widgets[key] = app.entries[key] = entry
            app.all_entries.append(entry)
        # Keep the BooleanVars on the controller so imported profiles use the same controls.
        app.use_game_macro = tk.BooleanVar(canvas, app.cfg["ft_use_macro"] == "1")
        app.wanqing = tk.BooleanVar(canvas, app.cfg["wanqing"] == "1")
        app.foreground_guard_enabled = tk.BooleanVar(canvas, app.cfg["foreground_guard"] == "1")
        for field, label, var, command in (
                ("wanqing", "适配晚晴", app.wanqing, None),
                ("ft_use_macro", "使用游戏内爆发宏", app.use_game_macro, app.update_macro_fields),
                ("foreground_guard", "前台保护", app.foreground_guard_enabled, None)):
            check = tk.Checkbutton(canvas, text=label, variable=var, command=command,
                                   font=self.font(BODY), anchor="w", padx=3, bd=0, highlightthickness=1)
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
            self.windows[key] = canvas.create_window(0, 0, window=widget, anchor="w", state="hidden")
            self.control_names[widget] = key
            widget.bind("<FocusIn>", self._reveal_focus, add="+")

    def select(self, page):
        self.hide_hint()
        self.page = page
        if page != "advanced":
            self.school = page
        palette_changed = self.palette_school != self.school
        if palette_changed:
            self._apply_palette()
            self.palette_school = self.school
        for name in PAGES:
            self.widgets[name].configure(style="Selected.TButton" if name == page else "Nav.TButton")
        self.last_layout = None
        if self.canvas.winfo_ismapped():
            self.draw()
        elif palette_changed:
            self.canvas.update_idletasks()

    def _apply_palette(self):
        school = self.school
        accent, soft, paper, self.rule, dirty = PALETTES[school]
        self.accent = accent
        self.paper = paper
        self.title_ink = TITLE_INK[school]
        self.save_shimmer.stop()
        self.save_shimmer.track_color = self.rule
        self.save_shimmer.colors = SHIMMER_COLORS[school]
        self.divider = "#dfd3da" if school == "yunchang" else "#dad4e4"
        st = self.style
        neutral = "#fffdfd"
        edge = "#bdacb9" if school == "yunchang" else "#b9afc5"
        for control in ("TCombobox", "TEntry"):
            color = neutral
            st.configure(control, padding=(self.px(2), 0), insertwidth=1, foreground=self.title_ink,
                         fieldbackground=color, background=paper)
            st.map(control, fieldbackground=[("disabled", "#ebe8ed"), ("readonly", color)],
                   foreground=[("disabled", "#676371"), ("!disabled", INK)],
                   bordercolor=[("focus", accent), ("active", self.rule)],
                   selectbackground=[("readonly", soft)], selectforeground=[("readonly", INK)])
        self._form_field("TCombobox", neutral, edge)
        self._form_field("TEntry", neutral, edge)
        self._form_field("Capture.TCombobox", soft, accent)
        st.map("Capture.TCombobox", fieldbackground=[("readonly", soft), ("!disabled", soft)],
               bordercolor=[("!disabled", accent)])
        self.app.root.option_add("*TCombobox*Listbox.font", self.font(BODY))
        self.app.root.option_add("*TCombobox*Listbox.selectBackground", accent)
        for name, fill, fg, hover, anchor, font in (
                ("Nav", paper, self.title_ink, soft, "w", self.font(15)),
                ("Selected", soft, accent, soft, "w", self.font(15, True)),
                ("Link", paper, accent, soft, "w", self.font(BODY, True)),
                ("Action", neutral, INK, paper, "center", self.font(BODY)),
                ("Primary", accent, "#ffffff", self.rule, "center", self.font(BODY, True)),
                ("Unsaved", dirty, accent, soft, "center", self.font(BODY, True))):
            style = name + ".TButton"
            st.configure(style, background=fill, foreground=fg, font=font, anchor=anchor, width=0,
                         padding=(self.px(6 if anchor == "center" else 13), 0), relief="flat",
                         borderwidth=int(anchor == "center"),
                         bordercolor=edge if name == "Action" else fill, lightcolor=fill, darkcolor=fill,
                         focusthickness=1, focuscolor=self.rule if name != "Primary" else neutral)
            st.map(style, background=[("disabled", "#e5e2e8"), ("pressed", hover), ("active", hover)],
                   foreground=[("disabled", "#6a6570")])
            self._rounded_button(name, fill, hover, edge if name == "Action" else None)
        self.widgets["overlay_settings"].configure(style="Link.TButton")
        for name in ("ft_use_macro", "wanqing", "foreground_guard"):
            self.widgets[name].configure(bg=paper, fg=INK, activebackground=soft, activeforeground=INK,
                                         selectcolor=neutral, disabledforeground="#777180",
                                         highlightbackground=paper, highlightcolor=accent)
        self.widgets["overlay_opacity_value"].configure(bg=paper, fg=accent)
        self._style_opacity_slider()
        self.app.status_label.configure(bg=paper)

    def lock_navigation(self, locked):
        for name in PAGES:
            self.widgets[name].configure(state="disabled" if locked and name not in (self.school, "advanced") else "normal")

    def _rounded_button(self, role, fill, hover, outline):
        name = f"{self.school}.{role}.border"
        if name not in self.button_frames:
            radius = self.px(10 if role in ("Nav", "Selected", "Link") else 6)
            size = (2 * radius + 3,) * 2
            frames = [ImageTk.PhotoImage(rounded_fill(size, radius, color, outline), master=self.canvas)
                      for color in (fill, hover, "#e5e2e8")]
            self.button_frames[name] = frames
            self.style.element_create(name, "image", frames[0], ("disabled", frames[2]), ("active", frames[1]),
                                      border=(radius, self.px(4), radius, self.px(4)), sticky="nsew")
        children = self.style.layout("TButton")[0][1]["children"]
        self.style.layout(role + ".TButton", [(name, {"sticky": "nsew", "children": children})])

    def _form_field(self, style_name, fill, outline):
        combo = style_name.endswith("TCombobox")
        control = "Combobox" if combo else "Entry"
        prefix = f"{self.school}.{style_name}"
        field, arrow = prefix + ".field", prefix + ".downarrow"
        p = self.px
        if field not in self.form_frames:
            size = (p(17), p(17))
            plates = [ImageTk.PhotoImage(rounded_fill(size, p(6), color, stroke), master=self.canvas)
                      for color, stroke in ((fill, outline), (fill, self.accent), ("#ebe8ed", "#c8c1ca"))]
            self.style.element_create(field, "image", plates[0], ("disabled", plates[2]), ("focus", plates[1]),
                                      border=(p(5), p(3), p(5), p(3)), sticky="nsew")
            if combo:
                for stroke in (self.title_ink, "#777180"):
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
        self.style.layout(style_name, [(field, {"sticky": "nsew", "children": contents})])

    def _rail_button(self, name, x, y, width, height, role):
        self.control(name, x, y, width, height)
        bounds = self.canvas.bbox(self.windows[name])
        stamp = self.art.scene_key, bounds, role
        if name not in self.rail_frames:
            frames = [tk.PhotoImage(master=self.canvas, width=1, height=1) for _ in range(3)]
            self.rail_frames[name] = frames
            element = name + ".rail.border"
            style = self.style
            style.element_create(element, "image", frames[0], ("disabled", frames[2]), ("active", frames[1]),
                                 border=(self.px(9), self.px(4), self.px(9), self.px(4)), sticky="nsew")
            children = style.layout("TButton")[0][1]["children"]
            for variant in ("Nav", "Selected", "Link"):
                style.layout(f"{name}.{variant}.TButton", [(element, {"sticky": "nsew", "children": children})])
        if self.rail_signatures.get(name) != stamp:
            _, soft, paper, _, dirty = PALETTES[self.school]
            underlay = self.composite.crop(bounds).convert("RGBA")
            for target, color in zip(self.rail_frames[name], (soft if role == "Selected" else paper, dirty, "#e5e2e8")):
                surface = underlay.copy()
                surface.alpha_composite(rounded_fill(surface.size, self.px(9), color, "#fffafa"))
                self._copy_to_photo(target, surface)
            self.rail_signatures[name] = stamp
        self.widgets[name].configure(style=f"{name}.{role}.TButton")

    def _copy_to_photo(self, target, tile):
        photo = ImageTk.PhotoImage(tile, master=self.canvas)
        target.configure(width=tile.width, height=tile.height)
        target.blank()
        target.tk.call(str(target), "copy", str(photo))

    def _update_opacity_text(self, *args):
        self.opacity_text.set(f"{self.app.overlay.opacity.get()}%")
        if "overlay_opacity" in self.visible:
            x1, _, x2, _ = self.canvas.bbox(self.windows["overlay_opacity"])
            self._draw_slider_track(x2 - x1)

    def _style_opacity_slider(self):
        prefix = f"{self.school}.opacity"
        if self.school not in self.slider_frames:
            size = (self.px(18),) * 2
            track = tk.PhotoImage(master=self.canvas, width=1, height=self.px(28))
            normal = ImageTk.PhotoImage(rounded_fill(size, size[0] // 2, self.paper, self.accent), master=self.canvas)
            focus = ImageTk.PhotoImage(rounded_fill(size, size[0] // 2, self.accent, "white"), master=self.canvas)
            self.slider_frames[self.school] = track, normal, focus
            self.style.element_create(prefix + ".trough", "image", track, sticky="nsew")
            self.style.element_create(prefix + ".slider", "image", normal, ("focus", focus))
        self.style.configure("Overlay.Horizontal.TScale", background=self.paper)
        self.style.layout("Overlay.Horizontal.TScale", [(prefix + ".trough", {"sticky": "nsew", "children": [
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
            self._focus("overlay_opacity")

    def _queue_draw(self, event=None):
        if self.pending_draw is None:
            self.pending_draw = self.canvas.after_idle(self.draw)

    def _on_destroy(self, event):
        self.save_shimmer.stop()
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
        x1, y1, x2, y2 = canvas.bbox(self.windows[name])
        for start, end, available, view, total, move in (
                (x1, x2, canvas.winfo_width(), canvas.canvasx(0), self.last_layout[1], canvas.xview_moveto),
                (y1, y2, canvas.winfo_height(), canvas.canvasy(0), self.last_layout[2], canvas.yview_moveto)):
            if start < view:
                move(max(0, (start - 4) / total))
            elif end > view + available:
                move(min(1, (end + 4 - available) / total))

    def text(self, x, y, value, size=BODY, *, bold=False, color=None, anchor="w"):
        return self.canvas.create_text(self.px(x), self.px(y), text=value, fill=color or self.title_ink, anchor=anchor,
                                       font=self.font(size, bold), tags="ink")

    def line(self, x, y, right):
        self.canvas.create_line(self.px(x), self.px(y), self.px(right), self.px(y),
                                fill=self.divider, tags="ink")

    def control(self, name, x, y, width, height=FIELD_HEIGHT):
        item = self.windows[name]
        self.canvas.coords(item, self.px(x), self.px(y))
        self.canvas.itemconfigure(item, width=self.px(width), height=self.px(height), state="normal")
        self.visible.add(name)
        if name not in ("status", "overlay_opacity_value"):
            self.tab_order.append(name)
        if name.endswith("_help"):
            self._draw_help_badge(name)

    def _draw_help_badge(self, name):
        if name not in self.visible:
            return
        badge = self.widgets[name]
        bounds = self.canvas.bbox(self.windows[name])
        patch = self.composite.crop(bounds).convert("RGBA")
        focused = badge.focus_get() == badge
        icon = rounded_fill(patch.size, patch.width // 2, self.accent if focused else self.paper, self.accent)
        patch.alpha_composite(icon)
        badge.photo = ImageTk.PhotoImage(patch, master=badge)
        badge.delete("all")
        badge.create_image(0, 0, anchor="nw", image=badge.photo)
        badge.create_text(patch.width / 2, patch.height / 2, text="?", font=self.font(CAPTION, True),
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
        stamp = self.page, width, height
        if stamp == self.last_layout:
            return
        self.hide_hint()
        self.last_layout = stamp
        canvas.configure(scrollregion=(0, 0, width, height))
        w, h = width / self.scale, height / self.scale
        rail = min(310, max(181, w * .205))
        tabs = [(name, 81 + i * 40, max(33, self.widgets[name].winfo_reqheight() / self.scale))
                for i, name in enumerate(PAGES)]
        nav_bottom = self.px(tabs[-1][1]) + (self.px(tabs[-1][2]) + 1) // 2
        left, right = rail + 20, w - 20
        mid = (left + right) / 2
        foot, bottom = h - 60, h - 75
        split = bottom - min(221, max(177, h * .279))
        if self.page == "feitian":
            split -= 13
        top = 77
        # The illustration is strongest in the rail and gutters. Denser input areas
        # get a stronger veil. These opacities apply only to the background layer.
        sections = [(left, 10, right, top - 10, 12, .88),
                    (left, top, right, split - 12, 12, .87),
                    (left, split, mid - 6, bottom, 12, .85),
                    (mid + 6, split, right, bottom, 12, .86),
                    (left, foot, right, h - 10, 12, .92)]
        if self.page == "advanced":
            sections = [sections[0], (left, top, right, top + 139, 12, .87),
                        (left, top + 150, right, top + 286, 12, .87), sections[-1]]
        panels = [(*[self.px(n) for n in box[:5]], box[5]) for box in sections]
        self.composite = self.art.render(self.school, (width, height), self.px(rail), panels, self.accent,
                                         navigation_bottom=nav_bottom)
        self.backdrop = ImageTk.PhotoImage(self.composite, master=canvas)
        canvas.itemconfigure(self.background, image=self.backdrop)
        canvas.delete("ink")
        old, self.visible = self.visible, set()
        self.tab_order.clear()
        self._navigation(rail, h, tabs)
        self._header(left, right)
        if self.page == "advanced":
            self._advanced(left, right, top)
        else:
            self._capture_title(left, top, "快捷键设置")
            if self.school == "yunchang":
                self._yunchang(left, right, top, split - 12)
            else:
                self._feitian(left, right, top, split - 12)
            self._settings(left, right, split, bottom)
        self._footer(left, right, foot, h)
        for name in old - self.visible:
            canvas.itemconfigure(self.windows[name], state="hidden")

    def _navigation(self, rail, h, tabs):
        p = self.px
        self.canvas.create_image(p(18), p(33), image=self.brand_icon, anchor="w", tags=("ink", "brand"))
        self.text(62, 33, "妍姿助手", 21, bold=True)
        for name, y, height in tabs:
            self._rail_button(name, 18, y, rail - 33, height, "Selected" if self.page == name else "Nav")
            if self.page == name:
                self.canvas.create_rectangle(p(13), p(y - height / 2 + 2), p(16), p(y + height / 2 - 2),
                                             fill=self.accent, width=0, tags="ink")
        height = max(33, self.widgets["overlay_settings"].winfo_reqheight() / self.scale)
        self._rail_button("overlay_settings", 18, h - 99, rail - 33, height, "Link")
        self.text(20, h - 63, "原作  @小柴胡", 12, color=MUTED)
        self.text(20, h - 43, "优化  @汜水月白", 12, color=MUTED)
        self.text(20, h - 23, "问题反馈临时群1137676197", 12, color=MUTED)

    def _header(self, left, right):
        heading = PAGES[self.page]
        title = self.text(left + CARD_PAD, 38, heading, PAGE_TITLE, bold=True)
        start = self.canvas.bbox(title)[2] / self.scale + 22
        end = right - (CARD_PAD if self.page == "advanced" else 237)
        self.app.status_label.configure(wraplength=self.px(end - start - 14))
        # Native requested width keeps short status messages compact, while
        # wraplength gives long running sequences the rest of the header.
        self.control("status", start, 38, 0, 0)
        if self.page == "advanced":
            return
        self.text(right - 218, 38, "助手开关快捷键")
        self.control("toggle" if self.school == "yunchang" else "ft_toggle", right - 100, 38, 82)

    def _section_title(self, left, top, title):
        return self.text(left + CARD_PAD, top + 24, title, SECTION_TITLE, bold=True)

    def _help(self, name, label):
        x = self.canvas.bbox(label)[2] / self.scale + 6
        y = self.canvas.coords(label)[1] / self.scale
        self.control(name, x, y, 19, 19)
        return x + 19

    def _capture_title(self, left, top, title):
        help_right = self._help("capture_help", self._section_title(left, top, title))
        self.text(help_right + 9, top + 24, "双击键位框录入", COLUMN_LABEL, color=MUTED)

    def _advanced(self, left, right, top):
        self._capture_title(left, top, "最低血量专用触发按键")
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
        self._draw_slider_track(self.px(width))
        self.control("overlay_opacity_value", x + 211 + width, y, 45, 24)
        y += 38
        self._help("overlay_toggle_help", self.text(x, y, "自动／手动选人切换键"))
        self.control("overlay_toggle", x + 200, y, 188)

    def _column_headers(self, left, right, top, columns):
        p = self.px
        self.canvas.create_rectangle(p(left + 10), p(top + 43), p(right - 10), p(top + 69),
                                     fill=self.paper, width=0, tags="ink")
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
        top = badge.winfo_y()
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
        x = max(0, min(badge.winfo_x(), canvas.winfo_width() - bubble.winfo_reqwidth() - margin))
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
                self.text(fields_x - 12, y, title, CAPTION, color=self.accent, anchor="e")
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

    def _settings(self, left, right, top, bottom):
        yun = self.school == "yunchang"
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
            # Read down the timeline. The two editable steps sit beside the
            # skills they target, on the same grid as the timing controls.
            spine = left + CARD_PAD + 6
            flow_gap = (bottom - 20 - first) / 4
            p = self.px
            self.canvas.create_line(p(spine), p(first), p(spine), p(first + 3 * flow_gap),
                                    fill=self.rule, width=2, tags="ink")
            for i, (label, field) in enumerate((("选人", "target_before"), ("使用 GCD 技能", None),
                                                ("选人", "target_after"), ("回雪", None))):
                y = first + i * flow_gap
                self.canvas.create_oval(p(spine - 4), p(y - 4), p(spine + 4), p(y + 4),
                                        fill=self.accent if field else self.paper, outline=self.accent, tags="ink")
                self.text(spine + 13, y, label, bold=not field)
                if field:
                    self.control(field, left + value_offset, y, min(186, card - value_offset - CARD_PAD))
            check_x = left + CARD_PAD - 4
            check_width = self.widgets["wanqing"].winfo_reqwidth() / self.scale
            self.control("wanqing", check_x, bottom - 20, check_width, 24)
            self.control("wanqing_help", check_x + check_width + 5, bottom - 20, 19, 19)
            right_fields = (("接回雪延迟", "delay_ms", "ms"),
                            ("二段回雪时间", "loop_interval_s", "s"),
                            ("选人后等待", "target_delay_ms", "ms"))
        else:
            self.control("ft_use_macro", left + CARD_PAD - 4, first, 164, 26)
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
            self.widgets["save"].configure(style="Unsaved.TButton" if dirty else "Primary.TButton")
        self.save_dirty = dirty
        if dirty and self.save_bounds:
            self.save_shimmer.start(self.save_bounds, self.px(5))
        else:
            self.save_shimmer.stop()

    def _footer(self, left, right, foot, h):
        y = (foot + h - 10) / 2
        self.control("foreground_guard", left + 14, y, 92, 26)
        self.text(left + 112, y, "请在游戏窗口启停助手", 12, color=MUTED)
        for name, offset, width in (("import", 310, 85), ("export", 215, 85), ("save", 120, 104)):
            height = max(32, self.widgets[name].winfo_reqheight() / self.scale)
            self.control(name, right - offset, y, width, height)
        rim = height / 2 + 3
        self.save_bounds = tuple(self.px(v) for v in (right - 123, y - rim, right - 13, y + rim))
        self.mark_settings_changed(self.save_dirty)

OVERLAY_COLORS = {
    "yunchang": ("#302532", "#ba6582", "#f1acc3", "#fff0f5"),
    "feitian": ("#2b2537", "#9f80c9", "#dcc1f5", "#faf0ff"),
}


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

    def _settle_highlight(self):
        self.animation = None
        self._paint_step(self.active_step, (self.outline, self.active_fill, self.fill))

    def _cancel_glow(self):
        self.protection_glow.stop()
        if self.animation is not None:
            self.surface.after_cancel(self.animation)
            self.animation = None

    def _layout_mode(self, manual, hotkey):
        surface, p = self.surface, self.px
        surface.delete("mode")
        y = p(91)
        mode = "手动选人" if manual else "自动选人"
        self.mode_text = surface.create_text(self.pad, y, text=mode, font=self.step_font, anchor="w",
                                             fill="#fff7fb", tags="mode")
        left = self.pad + self.step_font.measure(mode) + p(11)
        if hotkey:
            label = key_label(hotkey)
            width = max(p(24), self.step_font.measure(label) + p(15))
            keycap = rounded_fill((width, p(22)), p(5), "#46394a", "#b5a4b6")
            self.keycap_image = ImageTk.PhotoImage(keycap, master=surface)
            surface.create_image(left, y - p(11), anchor="nw", image=self.keycap_image, tags="mode")
            self.keycap_text = surface.create_text(left + width / 2, y, text=label, font=self.step_font,
                                                   fill="#fff7fb", tags="mode")
            left += width + p(8)
        else:
            self.keycap_text = None
        label = "切换" if hotkey else "未绑定切换键"
        self.mode_caption = surface.create_text(left, y, text=label, font=self.step_font, anchor="w",
                                                fill="#e0d1e1", tags="mode")
        self.mode_width = left + self.step_font.measure(label) + p(2) - self.pad

    def show(self, slots, manual, status, active=None, *, school="yunchang", hotkey="", protecting=False, stopped=False):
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
        if self.last_mode != (manual, hotkey) or recolor:
            self.last_mode = (manual, hotkey)
            self._layout_mode(manual, hotkey)
        self._resize_surface()
        if self.window.state() == "withdrawn":
            self._restore_position()
            self.window.deiconify()

    def show_stopped(self):
        if self.last_flow is not None:
            manual, hotkey = self.last_mode
            self.show(self.last_flow, manual, "助手已停止", school=self.school, hotkey=hotkey, stopped=True)

    def hide(self):
        self._cancel_glow()
        self.last_flow = self.active_step = None
        self.window.withdraw()
