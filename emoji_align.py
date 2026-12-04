"""Emoji after a title's last word, lined up from Concat's own drawing of the title.

Concat draws emoji in titles in one colour, so a colour emoji is a picture beside the words. Concat does not report
where a title's letters end, so the title is drawn alone on a flat green frame and the letters (outline included,
shadow off) are found in that picture. The emoji gets the title's outline and shadow, the letters' height, and sits
a fixed gap after the last letter, centred on the line.
"""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

EMOJI_FONT = r"C:\Windows\Fonts\seguiemj.ttf"
KEY = "#00ff00"
GAP = -0.18  # the emoji sits right against the last letter (owner: word[emoji], no space); share of the letters height


class Measurer:
    """A scratch Concat project with a green frame, for drawing titles alone."""

    def __init__(self, cc, folder, width=1080, height=1920):
        self.cc, self.w, self.h, self.folder = cc, width, height, Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        cc("project_create", location=str(self.folder), name="measure", video={"width": width, "height": height,
                                                                               "rateNum": 30, "rateDen": 1})
        self.path = str(self.folder / "measure")
        tl = cc("timeline_read", path=self.path)["timeline"]
        green = self.folder / "green.png"
        Image.new("RGB", (width, height), KEY).save(green)
        mid = cc("media_import", path=self.path, file=str(green))["createdId"]
        cc("clip_add", path=self.path, mediaId=mid, trackId=tl["tracks"][-1]["id"], start=0)
        self.n, self.caps = 0, {}

    def cap_height(self, style):
        """Height of a capital H in this style, in pixels."""
        key = (style["fontFamily"], style["fontWeight"], style["fontSize"], style.get("strokeWidth", 0))
        if key not in self.caps:
            _, _, top, bot = self.last_line({**style, "content": "H", "textCase": "upper"}, 0.0, raw=True)
            self.caps[key] = round((bot - top) * self.h)
        return self.caps[key]

    def _ink(self, style, offset_y, runs=()):
        """Concat's drawing of the title alone (outline in, shadow off) as a mask of its pixels."""
        cc = self.cc
        cid = cc("title_add", path=self.path, start=0, duration=1, above=True, offsetY=offset_y,
                 style={**style, "shadow": False})["createdId"]
        for a, b, patch in runs:
            cc("title_style_words", path=self.path, clipId=cid, start=a, end=b, patch=patch)
        self.n += 1
        out = self.folder / f"m{self.n % 4}.png"
        cc("preview_frame", path=self.path, time=0.5, width=self.w, height=self.h, output=str(out))
        cc("clips_remove", path=self.path, clipIds=[cid])
        px = np.asarray(Image.open(out).convert("RGB")).astype(int)
        return np.abs(px - (0, 255, 0)).sum(axis=2) > 90  # anything not the green frame

    def one_line_width(self, style):
        """Width of the title as a frame-width fraction, or None when Concat wraps it onto a second line."""
        ink = self._ink(style, 0.0)
        rows, cols = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
        if not len(rows):
            return 0.0
        if rows[-1] - rows[0] > 1.9 * self.cap_height(style):  # taller than one line with its tails
            return None
        return (cols[-1] + 1 - cols[0]) / self.w

    def last_line(self, style, offset_y, runs=(), raw=False):
        """Box of the title's last line as frame fractions from the centre: (left, right, top, bottom).
        `runs` = [(start, end, patch)] word looks, as given to title_style_words."""
        ink = self._ink(style, offset_y, runs)
        rows = ink.sum(axis=1).tolist()
        lines, cur = [], None  # runs of rows with ink: one per text line
        for y, n in enumerate(rows):
            if n and cur is None:
                cur = y
            elif not n and cur is not None:
                lines.append((cur, y))
                cur = None
        if not lines:
            raise RuntimeError("title drew nothing")
        while len(lines) < style["content"].count(chr(10)) + 1:  # thick outlines join lines: split at the thinnest row
            i = max(range(len(lines)), key=lambda k: lines[k][1] - lines[k][0])
            a, z = lines[i]
            cut = min(range(a + (z - a) // 4, z - (z - a) // 4), key=lambda y: rows[y])
            lines[i:i + 1] = [(a, cut), (cut + 1, z)]
        top, bot = lines[-1]
        peak = max(rows[top:bot])
        body = [y for y in range(top, bot) if rows[y] > 0.3 * peak]  # drops the tails of g/y/p and i-dots
        top, bot = body[0], body[-1] + 1
        if not raw:  # lowercase lines measure only x-height: reach up to the font's capital height
            top = min(top, bot - self.cap_height(style))
        cols = np.flatnonzero(ink[top:bot].any(axis=0))
        return cols[0] / self.w - 0.5, (cols[-1] + 1) / self.w - 0.5, top / self.h - 0.5, bot / self.h - 0.5


def sticker(emoji, outline_hex, outline_px, folder):
    """Colour emoji with an outline and drop shadow like a title's; returns the PNG path."""
    out = Path(folder) / f"sticker_{'-'.join(f'{ord(c):x}' for c in emoji)}_{outline_hex.strip('#')}_{outline_px}.png"
    if out.is_file():
        return out
    pad = 20 + outline_px
    img = Image.new("RGBA", (160 + 2 * pad, 160 + 2 * pad))
    ImageDraw.Draw(img).text((img.width / 2, img.height / 2), emoji, font=ImageFont.truetype(EMOJI_FONT, 109),
                             embedded_color=True, anchor="mm")
    solid = img.getchannel("A").point(lambda v: 255 if v > 40 else 0)
    ring = solid.filter(ImageFilter.MaxFilter(outline_px * 2 + 1)) if outline_px else solid
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow.putalpha(ring.filter(ImageFilter.GaussianBlur(5)).point(lambda v: v * 150 // 255))
    edge = Image.new("RGBA", img.size, outline_hex)
    edge.putalpha(ring)
    res = Image.new("RGBA", img.size)
    res.alpha_composite(shadow, (3, 5))
    res.alpha_composite(edge)
    res.alpha_composite(img)
    res.crop(res.getbbox()).save(out)
    return out


def place(box, png, frame_w=1080, frame_h=1920):
    """(scale, offsetX, offsetY) for clip_transform: the emoji as tall as the letters, a gap after them."""
    left, right, top, bot = box
    h = bot - top  # letters' height, frame-height fraction
    with Image.open(png) as im:
        aspect = im.width / im.height
    hh = h * 1.5  # an emoji reads as tall as the letters at about half again their capital height
    scale = hh * frame_h * aspect / frame_w  # emoji width as a frame-width fraction
    x = right + GAP * h * frame_h / frame_w + scale / 2
    return scale, x, (top + bot) / 2
