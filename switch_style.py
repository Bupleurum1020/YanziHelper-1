"""Theme the indicator of a native ttk.Checkbutton as a compact switch."""

from tkinter import font as tkfont, ttk

from PIL import Image, ImageColor, ImageDraw, ImageTk


_INK = "#242637"
_DISABLED_INK = "#777180"


def _mix(color, base, amount):
    return tuple(round(value * amount + original * (1 - amount))
                 for value, original in zip(color, base))


def _indicator_image(width, height, margin, gap, accent, track, *, selected, focused):
    size = width + 2 * margin + gap, height + 2 * margin
    detail = 4
    image = Image.new("RGBA", (size[0] * detail, size[1] * detail))
    draw = ImageDraw.Draw(image)
    x = y = margin * detail
    w, h = width * detail, height * detail
    if focused:
        outer = max(2, round(margin * detail * .83))
        draw.rounded_rectangle((x - outer, y - outer, x + w + outer - 1, y + h + outer - 1),
                               radius=h / 2 + outer, outline=accent, width=round(outer * .55))
    draw.rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=h / 2, fill=track)

    inset = round(h * .11)
    diameter = h - 2 * inset
    thumb_x = x + (w - inset - diameter if selected else inset)
    thumb_y = y + inset
    shadow_y = thumb_y + max(1, round(h * .045))
    shadow = _mix(ImageColor.getrgb(_INK), track, .23)
    draw.ellipse((thumb_x, shadow_y, thumb_x + diameter - 1, shadow_y + diameter - 1), fill=shadow)
    draw.ellipse((thumb_x, thumb_y, thumb_x + diameter - 1, thumb_y + diameter - 1), fill="white")
    return image.resize(size, Image.Resampling.LANCZOS)


_IMAGE_STATES = (
    ("disabled", "selected"), ("disabled", "!selected"),
    ("focus", "pressed", "selected"), ("focus", "pressed", "!selected"),
    ("focus", "active", "selected"), ("focus", "active", "!selected"),
    ("focus", "selected"), ("focus", "!selected"),
    ("pressed", "selected"), ("pressed", "!selected"),
    ("active", "selected"), ("active", "!selected"),
    ("selected",),
)


def _make_indicator(root, style, name, geometry, accent_color, soft_color):
    accent = ImageColor.getrgb(accent_color)
    soft = ImageColor.getrgb(soft_color)
    ink = ImageColor.getrgb(_INK)
    off = _mix(accent, soft, .64)
    photos = []

    def photo(states):
        selected, focused = "selected" in states, "focus" in states
        track = accent if selected else off
        if "disabled" in states:
            track = _mix(accent, soft, .33 if selected else .12)
        elif "pressed" in states:
            track = _mix(ink, track, .19)
        elif "active" in states:
            track = _mix(ink, track, .09)
        image = _indicator_image(*geometry, accent, track, selected=selected, focused=focused)
        result = ImageTk.PhotoImage(image, master=root)
        photos.append(result)
        return result

    default = photo(())
    style.element_create(name, "image", default, *[(*states, photo(states)) for states in _IMAGE_STATES])
    return name, photos


def _font_description(font):
    if isinstance(font, tkfont.Font):
        options = font.config()
        flags = [options["weight"], options["slant"]]
        flags.extend(flag for flag in ("underline", "overstrike") if options[flag])
        return options["family"], options["size"], *flags
    if isinstance(font, list):
        return tuple(font)
    return font


def switch_style(master, *, accent, soft, background, foreground=_INK, scale=None, font=None):
    """Return a ttk.Checkbutton style shared by matching controls in one Tk interpreter."""
    root = master._root()
    if not hasattr(root, "_yanzi_switch_resources"):
        # Tcl's style image specifications store names, so keep the photo objects
        # alive for the root window, even when a modal or canvas is destroyed.
        root._yanzi_switch_resources = {}, {}
    indicators, styles = root._yanzi_switch_resources
    style = ttk.Style(root)
    if scale is None:
        scale = max(.85, float(root.tk.call("tk", "scaling")) * .75)
    width, height, margin, gap = (round(scale * size) for size in (34, 19, 3, 6))
    geometry = width, height, margin, gap
    indicator_key = style.theme_use(), geometry, accent, soft
    font = _font_description(font)
    key = indicator_key, background, foreground, font
    if key in styles:
        return styles[key]

    if indicator_key not in indicators:
        element = f"YanziSwitch{len(indicators)}.indicator"
        indicators[indicator_key] = _make_indicator(root, style, element, geometry, accent, soft)
    indicator, _ = indicators[indicator_key]
    name = f"YanziSwitch{len(styles)}.TCheckbutton"
    style.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
        (indicator, {"side": "left", "sticky": ""}),
        ("Checkbutton.label", {"sticky": "w"}),
    ]})])
    options = {"background": background, "foreground": foreground, "padding": 0}
    if font is not None:
        options["font"] = font
    style.configure(name, **options)
    style.map(name, background=[("", background)],
              foreground=[("disabled", _DISABLED_INK), ("!disabled", foreground)])
    styles[key] = name
    return name
