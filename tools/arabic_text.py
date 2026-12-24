# -*- coding: utf-8 -*-
"""تشكيل ورسم النص العربي بشكل صحيح داخل صور PIL.

Pillow هنا مبني بلا libraqm، أي أنه لا يُشكّل الحروف العربية. لذلك نُشكّل بـ HarfBuzz
(uharfbuzz) ونرسم الحروف (glyphs) واحداً واحداً عبر FreeType (freetype-py).
النتيجة: نص عربي متصل بصحيح الإملاء وبخط Cairo نفسه المستخدم في النظام.
"""
from __future__ import annotations

import pathlib

import freetype
import uharfbuzz as hb
from PIL import Image, ImageDraw

FONT_DIR = pathlib.Path(__file__).resolve().parent / "fonts"


class ArabicFont:
    def __init__(self, ttf: pathlib.Path, size: int):
        self.path = str(ttf)
        self.size = size
        self.data = pathlib.Path(ttf).read_bytes()
        self.face = hb.Face(self.data)
        self.hbfont = hb.Font(self.face)
        self.hbfont.scale = (size * 64, size * 64)
        self.ft_face = freetype.Face(str(ttf))
        self.ft_face.set_char_size(size * 64)

    def shape(self, text: str, direction: str = "rtl"):
        buf = hb.Buffer()
        buf.add_str(text)
        buf.direction = direction
        buf.script = "Arab"
        buf.language = "ar"
        hb.shape(self.hbfont, buf, {"kern": True, "liga": True})
        return buf.glyph_infos, buf.glyph_positions

    def width(self, text: str, direction: str = "rtl") -> int:
        infos, poss = self.shape(text, direction)
        return sum(p.x_advance for p in poss) // 64

    def draw(self, img: Image.Image, x: int, y_baseline: int, text: str, fill, direction: str = "rtl") -> int:
        """يرسم النص بمحاذاة بدايته عند x (يسار الكتلة) — والعربية تُقرأ يميناً لليسار.

        ``direction="ltr"`` للأرقام واللافتات اللاتينية داخل سطر عربي: خلط الأرقام في سياق RTL
        يقلب ترتيبها (0100 000 0000 تصبح 0000 000 0010) — لذلك تُرسم منفصلة باتجاهها.
        """
        infos, poss = self.shape(text, direction)
        dx = 0
        for info, pos in zip(infos, poss):
            gid = info.codepoint
            self.ft_face.load_glyph(gid, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_TARGET_NORMAL)
            bmp = self.ft_face.glyph.bitmap
            if bmp.width and bmp.rows:
                glyph_img = Image.frombytes("L", (bmp.width, bmp.rows), bytes(bmp.buffer))
                gx = x + (dx + pos.x_offset) // 64
                gy = y_baseline - self.ft_face.glyph.bitmap_top + (pos.y_offset // 64)
                rgb = Image.new("RGB", glyph_img.size, fill)
                img.paste(rgb, (gx, gy), glyph_img)
            dx += pos.x_advance
        return dx // 64


def load(weight: int = 700, size: int = 64) -> ArabicFont:
    return ArabicFont(FONT_DIR / f"Cairo-{weight}.ttf", size)
