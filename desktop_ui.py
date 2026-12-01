"""Illustrated settings pages with native, keyboard-accessible form controls."""

import math
import time
import sys
import tkinter as tk
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageTk

from app_config import CW_FIELDS, FEITIAN_GROUPS, KEY_FIELDS, KEY_OPTIONS, SKILLS, TARGET_MODES, target_slots
from desktop_art import Backdrops


PAGES = {"yunchang": "妍姿助手", "feitian": "飞天助手", "advanced": "高级设置"}
PALETTES = {
    "yunchang": ("#8f385a", "#f6dce5", "#fff3f6", "#b46c80"),
    "feitian": ("#604790", "#e5def6", "#f6f3ff", "#927bb5"),
}
INK, MUTED = "#242637", "#545666"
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

    def start(self, bounds, radius):
        if self.bounds == bounds:
            return
        self.stop()
        self.bounds = bounds
        self.radius = radius
        self.items = [self.canvas.create_line(0, 0, 0, 0, width=self.width, capstyle="round", fill=color)
                      for color in self.COLORS]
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
        self.scale = max(.85, float(root.tk.call("tk", "scaling")) * .75)
        available = (max(400, root.winfo_screenwidth() - 24), max(360, root.winfo_screenheight() - 86))
        width, height = [min(self.px(size), limit) for size, limit in zip(DEFAULT_SIZE, available)]
        root.geometry(f"{width}x{height}")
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
        self.visible = set()
        self.pending_draw = None
        self.last_layout = None
        self.save_shimmer = EdgeShimmer(self.canvas, width=self.px(4), segment=self.px(8), track_color="#8d4c68")
        self.save_dirty = False
        self.save_bounds = None
        self.background = self.canvas.create_image(0, 0, anchor="nw")
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self._build_controls()
        self.select("advanced" if app.cfg["advanced_open"] == "1" else self.school)
        self.canvas.bind("<Configure>", self._queue_draw)
        self.canvas.bind("<Destroy>", self._on_destroy)

    def px(self, logical):
        return round(logical * self.scale)

    def font(self, size, bold=False):
        return (FONT, -self.px(size), "bold" if bold else "normal")

    def _build_controls(self):
        app, canvas = self.app, self.canvas
        for school, name in PAGES.items():
            self.widgets[school] = ttk.Button(canvas, text=name, command=lambda s=school: app.select_school(s))
        self.widgets["status"] = app.status_label = tk.Label(
            canvas, text="● 已停止", fg=MUTED, font=self.font(COLUMN_LABEL), anchor="w", justify="left",
            bd=0, highlightthickness=0, padx=self.px(7))
        hints = {
            "wanqing_help": "上一招是翔舞时，下次风袖和随后接的回雪都会保留当前目标。\n要让风袖落在翔舞的目标上，请将回雪前的选人设为「助手不选人」。",
            "timing_help": "如果2段回雪卡不准，请调节这里的各项时间延迟",
            "keybinding_help": "快捷键设置方式",
            "target_low_key_help": "快捷键设置-剑心插件集-选择最低血量队友",
            "target_ally_key_help": "快捷键设置-目标选择-选择盟友",
        }
        for key, hint in hints.items():
            badge = ttk.Label(canvas, text="?", style="Help.TLabel", takefocus=True, anchor="center")
            self.widgets[key] = badge
            for event in ("<Enter>", "<FocusIn>"):
                badge.bind(event, lambda e, text=hint, image=key == "keybinding_help":
                           self.show_hint(e.widget, text, image))
            for event in ("<Leave>", "<FocusOut>", "<Escape>", "<Unmap>"):
                badge.bind(event, lambda e: self.hide_hint())
        fields = [*KEY_FIELDS, *(key for group in FEITIAN_GROUPS for key, _, _ in group),
                  *(key for key, _ in CW_FIELDS), "ft_plant", "ft_macro_key"]
        options = [key.upper() for key in KEY_OPTIONS]
        for key in fields:
            cb = ttk.Combobox(canvas, values=options, state="readonly", font=self.font(BODY))
            cb.set(app.cfg[key].upper())
            cb.bind("<<ComboboxSelected>>", lambda event: app.refresh_hotkey_cache())
            self.widgets[key] = app.key_combos[key] = cb
            setattr(app, f"cb_{key}", cb)
            app.all_combos.append(cb)
        self.widgets["overlay_opacity"] = tk.Scale(
            canvas, orient="horizontal", from_=30, to=100, resolution=1,
            variable=app.overlay.opacity, command=app.overlay.set_opacity, font=self.font(CAPTION),
            bd=0, highlightthickness=0, sliderlength=self.px(15), takefocus=True)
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
            widget.bind("<FocusIn>", self._reveal_focus, add="+")

    def select(self, page):
        self.hide_hint()
        self.page = page
        if page != "advanced":
            self.school = page
        school = self.school
        accent, soft, paper, self.rule = PALETTES[school]
        self.accent = accent
        self.paper = paper
        self.divider = "#dfd3da" if school == "yunchang" else "#dad4e4"
        st = self.style
        neutral, edge = "#fffdfd", "#b9b5c0"
        for control in ("TCombobox", "TEntry"):
            color = neutral
            inset = 3 if control.endswith("TCombobox") else 6
            st.configure(control, padding=(self.px(inset), 0), borderwidth=1, arrowsize=self.px(12),
                         relief="flat", foreground=INK, arrowcolor=MUTED, fieldbackground=color,
                         background=color, bordercolor=edge, lightcolor=color, darkcolor=color)
            st.map(control, fieldbackground=[("disabled", "#ebe8ed"), ("readonly", color)],
                   foreground=[("disabled", "#676371"), ("!disabled", INK)],
                   bordercolor=[("focus", accent), ("active", self.rule)],
                   selectbackground=[("readonly", soft)], selectforeground=[("readonly", INK)])
        self.app.root.option_add("*TCombobox*Listbox.font", self.font(BODY))
        self.app.root.option_add("*TCombobox*Listbox.selectBackground", accent)
        for name, fill, fg, hover, anchor, font in (
                ("Nav", paper, INK, soft, "w", self.font(15)),
                ("Selected", soft, accent, soft, "w", self.font(15, True)),
                ("Action", neutral, INK, paper, "center", self.font(BODY)),
                ("Primary", accent, "#ffffff", self.rule, "center", self.font(BODY, True)),
                ("Unsaved", "#d99ab3", "#302233", "#efb8bf", "center", self.font(BODY, True))):
            style = name + ".TButton"
            st.configure(style, background=fill, foreground=fg, font=font, anchor=anchor,
                         padding=(self.px(13), 0), relief="flat", borderwidth=int(anchor == "center"),
                         bordercolor=edge if name == "Action" else fill, lightcolor=fill, darkcolor=fill,
                         focusthickness=1, focuscolor=self.rule if name != "Primary" else neutral)
            st.map(style, background=[("disabled", "#e5e2e8"), ("pressed", hover), ("active", hover)],
                   foreground=[("disabled", "#6a6570")])
        st.configure("Help.TLabel", font=self.font(CAPTION, True), foreground=accent,
                     background=soft, padding=0, anchor="center", borderwidth=1)
        for name in PAGES:
            self.widgets[name].configure(style="Selected.TButton" if name == page else "Nav.TButton")
        for name in ("ft_use_macro", "wanqing", "foreground_guard"):
            self.widgets[name].configure(bg=paper, fg=INK, activebackground=soft, activeforeground=INK,
                                         selectcolor=neutral, disabledforeground="#777180",
                                         highlightbackground=paper, highlightcolor=accent)
        self.widgets["overlay_opacity"].configure(bg=paper, fg=INK, troughcolor=soft, activebackground=self.rule)
        self.app.status_label.configure(bg=paper)
        self.last_layout = None
        if self.canvas.winfo_ismapped():
            self.draw()

    def lock_navigation(self, locked):
        for name in PAGES:
            self.widgets[name].configure(state="disabled" if locked and name != self.page else "normal")

    def _queue_draw(self, event=None):
        if self.pending_draw is None:
            self.pending_draw = self.canvas.after_idle(self.draw)

    def _on_destroy(self, event):
        self.save_shimmer.stop()
        if self.pending_draw is not None:
            self.canvas.after_cancel(self.pending_draw)
            self.pending_draw = None

    def _wheel(self, event):
        if self.vertical.winfo_ismapped():
            self.canvas.yview_scroll(-int(event.delta / 120), "units")
            return "break"

    def _reveal_focus(self, event):
        # Tab traversal must reach offscreen controls in small windows.
        if not self.last_layout:
            return
        widget = event.widget
        for axis, total in zip(("x", "y"), self.last_layout[1:]):
            if axis == "x":
                start, end = widget.winfo_x(), widget.winfo_x() + widget.winfo_width()
                available, view = self.canvas.winfo_width(), self.canvas.canvasx(0)
                move = self.canvas.xview_moveto
            else:
                start, end = widget.winfo_y(), widget.winfo_y() + widget.winfo_height()
                available, view = self.canvas.winfo_height(), self.canvas.canvasy(0)
                move = self.canvas.yview_moveto
            if start < 0:
                move(max(0, (start + view - 3) / total))
            elif end > available:
                move((end + view + 3 - available) / total)

    def text(self, x, y, value, size=BODY, *, bold=False, color=INK, anchor="w"):
        self.canvas.create_text(self.px(x), self.px(y), text=value, fill=color, anchor=anchor,
                                font=self.font(size, bold), tags="ink")

    def line(self, x, y, right):
        self.canvas.create_line(self.px(x), self.px(y), self.px(right), self.px(y),
                                fill=self.divider, tags="ink")

    def control(self, name, x, y, width, height=FIELD_HEIGHT):
        item = self.windows[name]
        self.canvas.coords(item, self.px(x), self.px(y))
        self.canvas.itemconfigure(item, width=self.px(width), height=self.px(height), state="normal")
        self.visible.add(name)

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
        rail = min(282, max(181, w * .213))
        left, right = rail + 20, w - 20
        mid = (left + right) / 2
        foot, bottom = h - 60, h - 75
        split = bottom - min(216, max(170, h * .265))
        top = 77
        # The illustration is strongest in the rail and gutters. Denser input areas
        # get a stronger veil. These opacities apply only to the background layer.
        sections = [(left, 10, right, top - 10, 10, .88),
                    (left, top, right, split - 12, 12, .87),
                    (left, split, mid - 6, bottom, 12, .83),
                    (mid + 6, split, right, bottom, 12, .86),
                    (left, foot, right, h - 10, 9, .92)]
        if self.page == "advanced":
            sections = [sections[0], (left, top, right, top + 160, 12, .87), sections[-1]]
        sections.append((12, 230, rail - 10, 430, 10, .92))
        panels = [(*[self.px(n) for n in box[:5]], box[5]) for box in sections]
        composite = self.art.render(self.school, (width, height), self.px(rail), panels, self.accent)
        self.backdrop = ImageTk.PhotoImage(composite, master=canvas)
        canvas.itemconfigure(self.background, image=self.backdrop)
        canvas.delete("ink")
        old, self.visible = self.visible, set()
        self._navigation(rail, h)
        self._header(left, right)
        self._section_title(left, top, "最低血量专用触发按键" if self.page == "advanced" else "快捷键设置")
        if self.page == "advanced":
            for i, (label, key) in enumerate((("上元点鬟", "sy_low"), ("翔鸾舞柳", "xl_low"))):
                y = top + 68 + 46 * i
                self.text(left + CARD_PAD, y, label)
                self.control(key, left + 148, y, 150)
        else:
            if self.school == "yunchang":
                self._yunchang(left, right, top, split - 12)
            else:
                self._feitian(left, right, top, split - 12)
            self._settings(left, right, split, bottom)
        self._footer(left, right, foot, h)
        for name in old - self.visible:
            canvas.itemconfigure(self.windows[name], state="hidden")

    def _navigation(self, rail, h):
        p = self.px
        self.canvas.create_image(p(18), p(33), image=self.brand_icon, anchor="w", tags=("ink", "brand"))
        self.text(62, 33, "妍姿助手", 21, bold=True)
        for i, name in enumerate(PAGES):
            y = 91 + i * 43
            self.control(name, 18, y, rail - 33, 35)
            if self.page == name:
                self.canvas.create_rectangle(p(13), p(y - 16), p(16), p(y + 16),
                                             fill=self.accent, width=0, tags="ink")
        self.text(22, 253, "悬浮窗设置", SECTION_TITLE, bold=True)
        self.text(22, 291, "不透明度（%）", COLUMN_LABEL)
        self.control("overlay_opacity", 22, 323, rail - 48, 43)
        self.canvas.create_text(self.px(22), self.px(365), text="一键切换助手自动/手动选人模式",
                                width=self.px(rail - 46), font=self.font(COLUMN_LABEL),
                                anchor="w", fill=INK, tags="ink")
        self.control("overlay_toggle", 22, 399, rail - 48)
        self.text(20, h - 63, "原作  @小柴胡", 12, color=MUTED)
        self.text(20, h - 43, "优化  @汜水月白", 12, color=MUTED)
        self.text(20, h - 23, "问题反馈临时群1137676197", 12, color=MUTED)

    def _header(self, left, right):
        self.text(left + CARD_PAD, 38, PAGES[self.page], PAGE_TITLE, bold=True)
        start = left + (134 if self.school == "yunchang" else 182)
        end = right - 237
        self.app.status_label.configure(wraplength=self.px(end - start - 14))
        # Native requested width keeps short status messages compact, while
        # wraplength gives long running sequences the rest of the header.
        self.control("status", start, 38, 0, 0)
        if self.page == "advanced":
            return
        self.text(right - 218, 38, "助手开关快捷键")
        self.control("toggle" if self.school == "yunchang" else "ft_toggle", right - 100, 38, 82)

    def _section_title(self, left, top, title):
        self.text(left + CARD_PAD, top + 24, title, SECTION_TITLE, bold=True)

    def _column_headers(self, left, right, top, columns):
        p = self.px
        self.canvas.create_rectangle(p(left + 10), p(top + 43), p(right - 10), p(top + 69),
                                     fill=self.paper, width=0, tags="ink")
        for x, title in columns:
            self.text(x, top + 56, title, COLUMN_LABEL, bold=True, color=MUTED)

    def _yunchang(self, left, right, top, bottom):
        x = left + CARD_PAD
        inner = right - left - 2 * CARD_PAD
        columns = [x + inner * fraction for fraction in (0, .32, .66)]
        titles = ("技能", "游戏第1快捷键", "游戏第2快捷键")
        self._column_headers(left, right, top, zip(columns, titles))
        title_font = tkfont.Font(root=self.canvas, font=self.font(COLUMN_LABEL, True))
        help_x = columns[2] + title_font.measure(titles[2]) / self.scale + 7
        self.control("keybinding_help", help_x, top + 56, 23, 22)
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
            self.text(x, y, label)
            label_width = tkfont.Font(root=self.canvas, font=self.font(BODY)).measure(label)
            self.control(key + "_help", x + label_width / self.scale + 7, y, 23, 22)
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
        above = space_below < (self.px(160) if with_image else self.px(45)) and top > space_below
        available = top - margin if above else space_below
        bubble = self.help_bubble = tk.Frame(canvas, bg="#fff9fc", highlightthickness=1,
                                              highlightbackground=self.rule, padx=8, pady=6)
        tk.Label(bubble, text=text, bg="#fff9fc", fg=INK, font=self.font(BODY, with_image)).pack(anchor="w")
        if with_image:
            with Image.open(self.guide_path) as picture:
                picture.thumbnail((max(1, canvas.winfo_width() - 30), max(1, available - self.px(48))),
                                  Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(picture, master=canvas)
            illustration = tk.Label(bubble, image=photo, bg="#fff9fc", bd=0)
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
        width = max(80, min(104, cell * .38 + 6))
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
        self._section_title(left, top, "助手流程设置" if yun else "爆发设置")
        self._section_title(other, top, "时间设置")
        if yun:
            heading = tkfont.Font(root=self.canvas, font=self.font(SECTION_TITLE, True))
            x = other + CARD_PAD + heading.measure("时间设置") / self.scale + 7
            self.control("timing_help", x, top + 24, 23, 22)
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
            self.control("wanqing_help", check_x + check_width + 5, bottom - 20, 23, 22)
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
            self.control(name, right - offset, y, width, 32)
        self.save_bounds = tuple(self.px(v) for v in (right - 123, y - 19, right - 13, y + 19))
        self.mark_settings_changed(self.save_dirty)

class StatusOverlay:
    """A topmost, draggable display for the active flow and targeting mode."""

    def __init__(self, root):
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg="#292433", padx=12, pady=8)
        self.window.geometry("+24+80")
        self.position = ""
        self.drag_offset = (0, 0)
        self.heading = tk.Label(self.window, bg="#292433", fg="#bde8ce", anchor="w",
                                font=(FONT, 10, "bold"), cursor="fleur")
        self.heading.pack(fill="x")
        self.heading.bind("<ButtonPress-1>", self._start_drag)
        self.heading.bind("<B1-Motion>", self._drag)
        self.flow = tk.Canvas(self.window, bg="#292433", height=36, highlightthickness=0)
        self.flow.pack(anchor="w", pady=(5, 7))
        self.protection_glow = EdgeShimmer(self.flow)
        self.step_font = tkfont.Font(root=self.window, family=FONT, size=9, weight="bold")
        self.last_flow = None
        self.active_step = None
        self.last_mode = None
        self.animation = None
        self.chips = []
        bar = tk.Frame(self.window, bg="#292433")
        bar.pack(fill="x")
        modes = ("助手选择目标", "助手不选择目标")
        half = max(self.step_font.measure(label) for label in modes) + 22
        self.mode_half = half
        self.mode_switch = tk.Canvas(bar, width=2 * half, height=28, bg="#292433", highlightthickness=0,
                                     takefocus=False)
        self.mode_switch.pack(side="left")
        self.mode_switch.create_line(14, 14, 2 * half - 14, 14, width=26, capstyle="round", fill="#4a4050")
        self.mode_thumb = self.mode_switch.create_line(14, 14, half - 14, 14, width=22,
                                                      capstyle="round", fill="#d8bdd7")
        self.mode_text = [self.mode_switch.create_text((i + .5) * half, 14, text=label, font=self.step_font)
                          for i, label in enumerate(modes)]
        self.hotkey_label = tk.Label(bar, bg="#292433", fg="#d6cbd8", font=(FONT, 9))
        self.hotkey_label.pack(side="left", padx=(9, 0))
        self.opacity = tk.IntVar(self.window, 100)

    def _work_areas(self):
        """Return individual work rectangles, primary first, in Tk's desktop coordinates."""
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
        return [(0, 0, self.window.winfo_screenwidth(), self.window.winfo_screenheight())]

    def _restore_position(self):
        areas = self._work_areas()
        self.window.update_idletasks()
        pad_x, pad_y = (int(self.window.cget(option)) for option in ("padx", "pady"))
        title_width = max(self.heading.winfo_reqwidth(), self.window.winfo_reqwidth() - 2 * pad_x)
        title_height = self.heading.winfo_reqheight()
        try:
            x, y = map(int, self.position.split(","))
        except ValueError:
            pass
        else:
            tx, ty = x + pad_x, y + pad_y
            # A reachable handle needs a continuous patch on one actual screen.
            for left, top, right, bottom in areas:
                visible_w = min(tx + title_width, right) - max(tx, left)
                visible_h = min(ty + title_height, bottom) - max(ty, top)
                if visible_w >= min(64, title_width) and visible_h >= min(14, title_height):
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
        self.flow.delete("all")
        self.chips.clear()
        x = 2
        for label in slots:
            if x > 2:
                self.flow.create_line(x, 17, x + 9, 17, fill="#69556e", width=2)
                x += 9
            width = max(40, self.step_font.measure(label) + 24)
            left, right = x + 14, x + width - 14
            rim = self.flow.create_line(left, 17, right, 17, width=30, capstyle="round")
            fill = self.flow.create_line(left, 17, right, 17, width=27, capstyle="round")
            text = self.flow.create_text(x + width / 2, 17, text=label, font=self.step_font)
            self.chips.append((rim, fill, text))
            x += width
        self.flow.configure(width=x + 2)

    def _paint_step(self, index, colors):
        for item, color in zip(self.chips[index], colors):
            self.flow.itemconfigure(item, fill=color)

    def _glow(self, frame=0):
        # A brief warm highlight settles to rose; no continuous flashing.
        colors = (("#fff0d5", "#ffddb6"), ("#ffe3cc", "#f7c7b1"),
                  ("#f6ceca", "#ecb3b5"), ("#daa5bc", "#d99ab3"))
        rim, fill = colors[frame]
        self._paint_step(self.active_step, (rim, fill, "#302233"))
        self.animation = (self.flow.after(45, self._glow, frame + 1)
                          if frame + 1 < len(colors) else None)

    def _cancel_glow(self):
        self.protection_glow.stop()
        if self.animation is not None:
            self.flow.after_cancel(self.animation)
            self.animation = None

    def show(self, slots, manual, status, active=None, *, hotkey="", protecting=False):
        self.heading.configure(text="妍姿助手  ·  " + status)
        changed = slots != self.last_flow
        protecting = protecting and active is not None
        if changed or active != self.active_step or protecting != bool(self.protection_glow.items):
            self._cancel_glow()
            if changed:
                self.last_flow = slots
                self._layout_flow(slots)
            self.active_step = active
            for i in range(len(self.chips)):
                self._paint_step(i, ("#554959", "#3c3543", "#ddd0df"))
            if protecting:
                self._paint_step(active, ("#ce8da8", "#d99ab3", "#302233"))
                left, y, right, _ = self.flow.coords(self.chips[active][0])
                self.protection_glow.start((left - 14, y - 14, right + 14, y + 14), 14)
            elif active is not None:
                self._glow()
        if self.last_mode != (manual, hotkey):
            self.last_mode = (manual, hotkey)
            left = self.mode_half if manual else 0
            self.mode_switch.coords(self.mode_thumb, left + 14, 14, left + self.mode_half - 14, 14)
            for i, item in enumerate(self.mode_text):
                self.mode_switch.itemconfigure(item, fill="#362638" if bool(i) == manual else "#eee4ee")
            self.hotkey_label.configure(text="切换键：" + (hotkey.upper() or "未绑定"))
        if self.window.state() == "withdrawn":
            self._restore_position()
            self.window.deiconify()

    def show_stopped(self):
        if self.last_flow is not None:
            manual, hotkey = self.last_mode
            self.show(self.last_flow, manual, "助手已停止", hotkey=hotkey)

    def hide(self):
        self._cancel_glow()
        self.last_flow = self.active_step = None
        self.window.withdraw()
