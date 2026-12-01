import tkinter as tk
import unittest
from tkinter import font as tkfont, ttk

from PIL import ImageColor, ImageTk

from switch_style import _IMAGE_STATES, switch_style


ROSE = {"accent": "#8f385a", "soft": "#f6dce5", "background": "#fff3f6"}
PURPLE = {"accent": "#604790", "soft": "#e5def6", "background": "#f6f3ff"}


def contrast(first, second):
    def luminance(rgb):
        channels = [value / 255 for value in rgb]
        linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
                  for value in channels]
        return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))

    dark, light = sorted((luminance(first), luminance(second)))
    return (light + .05) / (dark + .05)


class SwitchStyleTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.style = ttk.Style(self.root)
        self.style.theme_use("clam")

    def tearDown(self):
        self.root.update_idletasks()
        self.root.destroy()

    def test_native_checkbutton_keeps_variable_command_and_disabled_state(self):
        variable = tk.BooleanVar(self.root)
        calls = []
        name = switch_style(self.root, **ROSE, scale=1)
        switch = ttk.Checkbutton(self.root, text="前台保护", variable=variable, style=name,
                                 command=lambda: calls.append(variable.get()))
        self.assertEqual(switch.winfo_class(), "TCheckbutton")
        self.assertFalse(switch.instate(("selected",)))

        switch.invoke()
        self.assertTrue(variable.get())
        self.assertTrue(switch.instate(("selected",)))
        self.assertEqual(calls, [True])

        variable.set(False)
        self.assertFalse(switch.instate(("selected",)))
        switch.configure(state="disabled")
        switch.invoke()
        self.assertFalse(variable.get())
        self.assertEqual(calls, [True])

    def test_equivalent_modal_fonts_reuse_images_and_style_after_close(self):
        name = switch_style(self.root, **ROSE, scale=1, font=("Microsoft YaHei UI", 10, "normal", "roman"))
        initial_images = set(self.root.image_names())
        for _ in range(3):
            dialog = tk.Toplevel(self.root)
            dialog.withdraw()
            frame = ttk.Frame(dialog)
            font = tkfont.Font(dialog, family="Microsoft YaHei UI", size=10)
            self.assertEqual(name, switch_style(frame, **ROSE, scale=1, font=font))
            dialog.destroy()
            del font
            self.assertEqual(set(self.root.image_names()), initial_images)

        modal_color = switch_style(self.root, **{**ROSE, "background": "SystemButtonFace"}, scale=1)
        self.assertNotEqual(name, modal_color)
        self.assertEqual(set(self.root.image_names()), initial_images)
        self.assertEqual(self.style.lookup(modal_color, "background", ("active",)), "SystemButtonFace")

    def test_themed_tracks_keep_both_positions_visible_and_scale_with_dpi(self):
        white = (255, 255, 255)
        for palette in (ROSE, PURPLE):
            for scale in (1, 1.5):
                with self.subTest(accent=palette["accent"], scale=scale):
                    switch_style(self.root, **palette, scale=scale)
                    indicators, _ = self.root._yanzi_switch_resources
                    geometry = tuple(round(scale * value) for value in (34, 19, 3, 6))
                    key = self.style.theme_use(), geometry, palette["accent"], palette["soft"]
                    _, photos = indicators[key]
                    images = dict(zip(((), *_IMAGE_STATES), photos))
                    width, height, margin, gap = geometry
                    off = ImageTk.getimage(images[()])
                    on = ImageTk.getimage(images[("selected",)])
                    disabled = ImageTk.getimage(images[("disabled", "selected")])
                    focused = ImageTk.getimage(images[("focus", "selected")])
                    self.assertEqual(on.size, (width + 2 * margin + gap, height + 2 * margin))
                    left = margin + height // 2, margin + height // 2
                    right = margin + width - height // 2, left[1]

                    self.assertEqual(off.getpixel(left)[:3], white)
                    self.assertEqual(on.getpixel(right)[:3], white)
                    self.assertEqual(disabled.getpixel(right)[:3], white)
                    self.assertEqual(on.getpixel(left)[:3], ImageColor.getrgb(palette["accent"]))
                    self.assertNotEqual(on.getpixel(left), disabled.getpixel(left))
                    off_track = off.getpixel(right)[:3]
                    self.assertGreaterEqual(contrast(off_track, white), 3)
                    self.assertGreaterEqual(contrast(off_track, ImageColor.getrgb(palette["background"])), 3)
                    ring_probe = margin + width // 2, margin // 2
                    self.assertGreater(focused.getpixel(ring_probe)[3], on.getpixel(ring_probe)[3] + 100)
