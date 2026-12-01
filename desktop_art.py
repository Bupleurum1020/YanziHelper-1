"""Paint the artwork, navigation wash and translucent configuration cards."""

from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageOps


# Each source records the complete head bounds, its target position/zoom,
# the start of the scenery overlap, and a figure-free scenery rectangle.
ARTWORK = {
    "yunchang": ("yunshang.png", (771, 105, 939, 321), .60, .260, .91, 1490, (0, 32, 476, 448)),
    "feitian": ("feitian.png", (522, 33, 753, 237), .43, .245, .88, 1340, (915, 0, 1710, 390)),
}


def _rail_mask(width, height, top, bottom):
    # Keep the caption and navigation legible without washing out the face.
    stops = ((0, 218), (round(top * .68), 203), (top, 0), (bottom, 0),
             (max(bottom, round(height * .82)), 0), (round(height * .92), 73),
             (round(height * .97), 180), (height, 220))
    levels = []
    for (_, start_alpha), (end, end_alpha) in zip(stops, stops[1:]):
        length = end - len(levels)
        levels.extend(round(start_alpha + (end_alpha - start_alpha) * i / length)
                      for i in range(length))
    return Image.frombytes("L", (1, height), bytes(levels)).resize((width, height))


def rounded_fill(size, radius, fill, outline=None):
    """Draw antialiased furniture for Tk's actual controls and overlay."""
    width, height = size
    detail = 3
    image = Image.new("RGBA", (width * detail, height * detail))
    ImageDraw.Draw(image).rounded_rectangle((0, 0, image.width - 1, image.height - 1),
                                           radius * detail, fill, outline, width=detail)
    return image.resize(size, Image.Resampling.LANCZOS)


class Backdrops:
    def __init__(self, asset_dir: Path):
        self.asset_dir = Path(asset_dir)
        self.originals = {}
        self.scenes = {}
        self.scene_key = None
        self.scene = None

    def clear_scenes(self):
        self.scenes.clear()
        self.scene_key = self.scene = None

    def _landscape(self, school, size, rail, navigation_bottom):
        filename, head, align, relative_top, zoom, safe_edge, scenery = ARTWORK[school]
        if school not in self.originals:
            with Image.open(self.asset_dir / filename) as original:
                self.originals[school] = original.convert("RGB")
        original = self.originals[school]
        width, height = size
        source_width, source_height = original.size
        x1, y1, x2, y2 = head
        head_x = (x1 + x2) / 2
        clearance = max(9, round(rail * .037))
        head_top = min(round(height * .44), max(round(height * relative_top), navigation_bottom + clearance))
        scale = min(height * zoom / source_height, rail * .74 / (x2 - x1))
        half = (x2 - x1) * scale / 2
        target_x = max(half + clearance, min(rail - half - clearance, rail * align))
        left = max(0.0, head_x - target_x / scale)
        pad_top = max(0, round(head_top - y1 * scale))
        drawn_w = min(width, max(1, round((source_width - left) * scale)))
        drawn_h = min(height - pad_top, max(1, round(source_height * scale)))
        crop = (left, 0, min(source_width, left + drawn_w / scale), min(source_height, drawn_h / scale))
        image = original.resize((drawn_w, drawn_h), Image.Resampling.LANCZOS, box=crop)
        self.portrait_box = (round((x1 - left) * scale), pad_top + round(y1 * scale),
                             round((x2 - left) * scale), pad_top + round(y2 * scale))
        scene = Image.new("RGB", size)
        scene.paste(image, (0, pad_top))
        if drawn_w < width:
            # Keep the whole figure, including its ornaments and clothing,
            # uniformly scaled. Wide form areas borrow a second, figure-free
            # view from the same artwork with a feathered scenery overlap.
            seam = min(drawn_w - 1, max(rail, round((safe_edge - left) * scale)))
            landscape = self._panorama_tail(original, scenery, (width - seam, drawn_h), drawn_w - seam)
            scene.paste(landscape, (seam, pad_top), landscape.getchannel("A"))
        if pad_top:
            # Extend only the sky and upper scenery into the washed navigation area.
            strip_h = max(1, min(pad_top, drawn_h, round(y1 * scale)))
            edge = ImageOps.flip(scene.crop((0, pad_top, width, pad_top + strip_h)))
            scene.paste(self._extend(edge, (width, pad_top), 0), (0, 0))
        bottom = pad_top + drawn_h
        if bottom < height:
            remaining = height - bottom
            edge = ImageOps.flip(scene.crop((0, max(pad_top, bottom - remaining), width, bottom)))
            scene.paste(self._extend(edge, (width, remaining), 180), (0, bottom))
        return scene

    def _panorama_tail(self, original, bounds, size, overlap):
        backdrop = original.crop(bounds)
        tail = ImageOps.fit(backdrop, size, Image.Resampling.BICUBIC, centering=(.5, .49))
        mask = Image.new("L", size, 255)
        fade = Image.linear_gradient("L").rotate(90).resize((overlap, size[1]))
        mask.paste(fade, (0, 0))
        tail.putalpha(mask)
        return tail

    def _extend(self, edge, size, fade_angle):
        extension = edge.resize(size, Image.Resampling.BICUBIC)
        blur = extension.filter(ImageFilter.GaussianBlur(radius=max(2, min(size) / 8)))
        fade = Image.linear_gradient("L").rotate(fade_angle).resize(size).point(lambda value: value * value // 255)
        return Image.composite(extension, blur, fade)

    def render(self, school, size, rail, panels, accent, *, navigation_bottom=None):
        """Return RGB pixels. Panel rectangles and their corner radii are in pixels."""
        width, height = size
        rail = min(width, max(1, int(rail)))
        navigation_bottom = round(height * .22) if navigation_bottom is None else navigation_bottom
        key = (school, width, height, rail, accent, navigation_bottom)
        if key not in self.scenes:
            scene = self._landscape(school, size, rail, navigation_bottom)
            ink = ImageColor.getrgb(accent)
            mist = tuple(round(250 * 0.95 + channel * 0.05) for channel in ink)
            _, top, _, bottom = self.portrait_box
            scene.paste(mist, (0, 0, rail, height), _rail_mask(rail, height, top, bottom))
            if rail < width:
                draw = ImageDraw.Draw(scene, "RGBA")
                draw.rectangle((rail, 0, width - 1, height - 1), fill=(*mist, 48))
                draw.line((rail, 0, rail, height - 1), fill=(255, 255, 255, 150))
            if len(self.scenes) >= 2:
                self.scenes.pop(next(iter(self.scenes)))
            self.scenes[key] = scene, self.portrait_box
        self.scene_key = key
        self.scene, self.portrait_box = self.scenes[key]

        frame = self.scene.copy()
        draw = ImageDraw.Draw(frame, "RGBA")
        for left, top, right, bottom, radius, opacity in panels:
            if right <= left or bottom <= top:
                continue
            alpha = round(255 * opacity if opacity <= 1 else opacity)
            draw.rounded_rectangle((left, top, right - 1, bottom - 1), radius=radius,
                                   fill=(255, 254, 255, min(255, max(0, alpha))),
                                   outline=(255, 255, 255, 182))
        return frame
