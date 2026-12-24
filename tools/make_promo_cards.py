# -*- coding: utf-8 -*-
"""يولّد كروت الفيديو الدعائي بألوان الهوية (كحلي #023047 / برتقالي #FFB703).

خط Cairo نفسه المستخدم في النظام، والتشكيل عبر HarfBuzz (tools/arabic_text.py)،
والشعار من `frontend/public/pluto-group-logo.png` — أصل واحد للهوية.
"""
from __future__ import annotations

import pathlib
import sys

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from arabic_text import load  # noqa: E402

NAVY = (2, 48, 71)
NAVY_SOFT = (6, 58, 86)
PANEL = (9, 58, 84)
ORANGE = (255, 183, 3)
WHITE = (248, 250, 252)
MUTED = (166, 192, 210)

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "دعايا اسكادا" / "رسوم"
LOGO = ROOT / "frontend" / "public" / "pluto-group-logo.png"


# ------------------------------------------------------------------ helpers
def canvas(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (w, h), NAVY)
    d = ImageDraw.Draw(img)
    step = max(54, w // 16)
    for x in range(0, w, step):
        d.line([(x, 0), (x, h)], fill=NAVY_SOFT, width=1)
    for y in range(0, h, step):
        d.line([(0, y), (w, y)], fill=NAVY_SOFT, width=1)
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-w * 0.35, h * 0.55, w * 0.75, h * 1.35], fill=(52, 38, 6))
    glow = glow.filter(ImageFilter.GaussianBlur(w // 7))
    return Image.blend(img, glow, 0.55)


def text_right(img, f, x_right: int, baseline: int, text: str, fill, direction: str = "rtl") -> None:
    f.draw(img, x_right - f.width(text, direction), baseline, text, fill, direction)


def text_center(img, f, cx: int, baseline: int, text: str, fill, direction: str = "rtl") -> None:
    f.draw(img, cx - f.width(text, direction) // 2, baseline, text, fill, direction)


def accent(d, x: int, y: int, h: int, w: int = 8) -> None:
    d.rounded_rectangle([x, y, x + w, y + h], radius=w // 2, fill=ORANGE)


def paste_logo(img: Image.Image, target_w: int, cy: int) -> Image.Image:
    """الشعار على لوحة فاتحة — الشعار الرسمي كحلي/برتقالي فلا يُقرأ على خلفية كحلية."""
    if not LOGO.exists():
        return img
    lg = Image.open(LOGO).convert("RGBA")
    lg = lg.resize((target_w, int(lg.height * target_w / lg.width)), Image.LANCZOS)
    out = img.convert("RGBA")
    pad = int(target_w * 0.10)
    plate = Image.new("RGBA", (lg.width + pad * 2, lg.height + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(plate).rounded_rectangle(
        [0, 0, plate.width, plate.height], radius=int(plate.width * 0.07), fill=(248, 250, 252, 246)
    )
    plate.alpha_composite(lg, (pad, pad))
    out.alpha_composite(plate, ((out.width - plate.width) // 2, cy - plate.height // 2))
    return out.convert("RGB")


# ------------------------------------------------------------------ cards
def hook_card(w: int, h: int, name: str) -> None:
    img = canvas(w, h)
    d = ImageDraw.Draw(img)
    fw = load(800, int(w * 0.115))
    words = ["ورق؟", "واتساب؟", "إكسل؟"]
    y = int(h * 0.185)
    for word in words:
        text_right(img, fw, w - int(w * 0.14), y, word, WHITE)
        accent(d, w - int(w * 0.095), y - int(fw.size * 0.75), int(fw.size * 0.85), max(6, w // 120))
        y += int(fw.size * 1.35)
    d.rectangle([int(w * 0.09), int(h * 0.62), int(w * 0.91), int(h * 0.624)], fill=ORANGE)
    text_center(img, load(700, int(w * 0.070)), w // 2, int(h * 0.685), "لسه بتدير مصنعك بالورق؟", WHITE)
    text_center(img, load(700, int(w * 0.045)), w // 2, int(h * 0.775), "نظام بلوتو جروب لإدارة المصانع", ORANGE)
    img.save(OUT / name)


def end_card(w: int, h: int, name: str) -> None:
    img = canvas(w, h)
    img = paste_logo(img, int(w * 0.60), int(h * 0.30))
    d = ImageDraw.Draw(img)
    text_center(img, load(800, int(w * 0.060)), w // 2, int(h * 0.55), "نظام بلوتو جروب لإدارة المصانع", WHITE)
    text_center(img, load(400, int(w * 0.040)), w // 2, int(h * 0.635), "من ميزان الخامة إلى مديونية العميل", MUTED)
    f_cta = load(800, int(w * 0.052))
    f_num = load(800, int(w * 0.046))
    cta_w = max(f_cta.width("اطلب عرضاً الآن"), f_num.width("0100 000 0000", "ltr"))
    pad_x = int(w * 0.075)
    box = [(w - cta_w) // 2 - pad_x, int(h * 0.705), (w + cta_w) // 2 + pad_x, int(h * 0.805)]
    d.rounded_rectangle(box, radius=int(h * 0.024), fill=ORANGE)
    text_center(img, f_cta, w // 2, int(h * 0.750), "اطلب عرضاً الآن", NAVY)
    text_center(img, f_num, w // 2, int(h * 0.796), "0100 000 0000", NAVY, "ltr")
    text_center(img, load(400, int(w * 0.028)), w // 2, int(h * 0.895), "إخراج: .................", MUTED)
    img.save(OUT / name)


def lower_third(w: int, h: int, name: str) -> None:
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([int(w * 0.03), int(h * 0.22), int(w * 0.97), int(h * 0.80)], radius=int(h * 0.12),
                        fill=(2, 48, 71, 232))
    accent(d, int(w * 0.955), int(h * 0.32), int(h * 0.38), max(6, w // 110))
    text_right(img, load(400, int(h * 0.14)), w - int(w * 0.075), int(h * 0.46), "الرصيد بعد الاستلام", MUTED)
    text_right(img, load(800, int(h * 0.26)), w - int(w * 0.075), int(h * 0.73), "28,450 كجم", ORANGE)
    img.save(OUT / name)


def roles_card(w: int, h: int, name: str) -> None:
    img = canvas(w, h)
    d = ImageDraw.Draw(img)
    text_center(img, load(800, int(w * 0.052)), w // 2, int(h * 0.085), "٨ أدوار… كل واحد بيشوف شغله هو بس", WHITE)
    panels = [
        ("المشغّل", ["الإنتاج والتشغيل", "المتابعة والتقارير"]),
        ("المحاسب", ["الحسابات", "المبيعات والتحصيل", "المخازن"]),
        ("أمين المخزن", ["المخازن", "قطع الغيار والصيانة"]),
    ]
    top = int(h * 0.145)
    ph = int(h * 0.225)
    ft_title = load(800, int(w * 0.055))
    ft_item = load(400, int(w * 0.038))
    for i, (title, items) in enumerate(panels):
        y0 = top + i * (ph + int(h * 0.018))
        d.rounded_rectangle([int(w * 0.07), y0, int(w * 0.93), y0 + ph], radius=int(w * 0.03),
                            fill=PANEL, outline=(30, 90, 120), width=2)
        accent(d, int(w * 0.905), y0 + int(ph * 0.14), int(ph * 0.30), max(6, w // 130))
        text_right(img, ft_title, w - int(w * 0.12), y0 + int(ph * 0.30), title, ORANGE)
        yy = y0 + int(ph * 0.55)
        for it in items:
            d.ellipse([w - int(w * 0.145), yy - int(ph * 0.07), w - int(w * 0.132), yy - int(ph * 0.03)], fill=ORANGE)
            text_right(img, ft_item, w - int(w * 0.17), yy, it, WHITE)
            yy += int(ph * 0.20)
    img.save(OUT / name)


def plc_card(w: int, h: int, name: str) -> None:
    img = canvas(w, h)
    d = ImageDraw.Draw(img)
    text_center(img, load(800, int(w * 0.082)), w // 2, int(h * 0.17), "لوحتك كلاسيك؟", WHITE)
    text_center(img, load(700, int(w * 0.046)), w // 2, int(h * 0.235), "بنضيف الـ PLC وبنحافظ على لوحاتك", ORANGE)

    cy = int(h * 0.44)
    bh = int(h * 0.12)
    d.rounded_rectangle([int(w * 0.10), cy, int(w * 0.44), cy + bh], radius=14, outline=MUTED, width=3)
    text_center(img, load(400, int(w * 0.034)), int(w * 0.27), cy + int(bh * 0.66), "لوحة كلاسيك", MUTED)
    d.line([int(w * 0.44), cy + bh // 2, int(w * 0.55), cy + bh // 2], fill=ORANGE, width=6)
    d.polygon([(int(w * 0.56), cy + bh // 2), (int(w * 0.545), cy + bh // 2 - int(h * 0.012)),
               (int(w * 0.545), cy + bh // 2 + int(h * 0.012))], fill=ORANGE)
    d.rounded_rectangle([int(w * 0.56), cy, int(w * 0.90), cy + bh], radius=14, fill=ORANGE)
    text_center(img, load(800, int(w * 0.050)), int(w * 0.73), cy + int(bh * 0.70), "PLC", NAVY)
    text_center(img, load(700, int(w * 0.044)), w // 2, int(h * 0.72), "بيتظبط على أي تسلسل تشغيل", WHITE)
    text_center(img, load(400, int(w * 0.034)), w // 2, int(h * 0.785), "من غير تغيير في اللوحات اللي وايرنجها سليم",
                MUTED)
    img.save(OUT / name)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    hook_card(1080, 1920, "01_كارت_البداية_9x16.png")
    end_card(1080, 1920, "02_كارت_النهاية_9x16.png")
    end_card(1080, 1080, "03_كارت_النهاية_1x1.png")
    end_card(1920, 1080, "04_كارت_النهاية_16x9.png")
    lower_third(1080, 360, "05_شريط_الأرقام_9x16.png")
    roles_card(1080, 1920, "06_مشهد_الصلاحيات_9x16.png")
    plc_card(1080, 1920, "07_كارت_PLC_9x16.png")
    hook_card(1080, 1080, "08_كارت_البداية_1x1.png")
    print("cards:", len(list(OUT.glob('*.png'))))


if __name__ == "__main__":
    main()
