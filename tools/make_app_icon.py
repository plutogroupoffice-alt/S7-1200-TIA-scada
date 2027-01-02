"""يولّد أيقونة التطبيق من شعار PLUTO GROUP الرسمي (مرة واحدة، والناتج يُلتزم في المستودع).

الأيقونة = مونوجرام «G» البرتقالي على مربع كحلي بهوية الشركة، لأن نص الشعار لا يُقرأ في 16px.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent  # مستودع المشروع
PUBLIC = ROOT / "frontend" / "public"
WEB = ROOT / "pluto_scada" / "web_ui"
SRC = PUBLIC / "pluto-group-logo.png"

NAVY = (2, 48, 71, 255)      # #023047
ORANGE = (255, 183, 3, 255)  # #FFB703


def monogram() -> Image.Image:
    """قصّ المونوجرام (الجزء العلوي من الشعار) وإزالة الخلفية البيضاء."""
    logo = Image.open(SRC).convert("RGBA")
    w, h = logo.size
    top = logo.crop((0, 0, w, int(h * 0.66)))

    # اجعل الأبيض شفافاً حتى يُركَّب المونوجرام على أي خلفية
    px = top.load()
    for y in range(top.size[1]):
        for x in range(top.size[0]):
            r, g, b, a = px[x, y]
            if r > 240 and g > 240 and b > 240:
                px[x, y] = (r, g, b, 0)

    bbox = top.split()[3].getbbox()
    if bbox:
        top = top.crop(bbox)

    # وحّد اللون على برتقالي الهوية (الشعار أصفر غامق قليلاً)
    solid = Image.new("RGBA", top.size, ORANGE)
    solid.putalpha(top.split()[3])
    return solid


def compose(size: int, *, rounded: bool = True, pad_ratio: float = 0.16) -> Image.Image:
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    if rounded:
        radius = int(size * 0.22)
        draw.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=NAVY)
        # حلقة برتقالية رقيقة تعطي حضوراً على خلفيات فاتحة وغامقة
        ring = max(2, int(size * 0.012))
        draw.rounded_rectangle(
            [ring, ring, size - 1 - ring, size - 1 - ring],
            radius=radius - ring,
            outline=ORANGE,
            width=ring,
        )
    else:
        draw.rectangle([0, 0, size - 1, size - 1], fill=NAVY)

    mono = monogram()
    target = int(size * (1 - 2 * pad_ratio))
    scale = min(target / mono.width, target / mono.height)
    mono = mono.resize((max(1, int(mono.width * scale)), max(1, int(mono.height * scale))), Image.LANCZOS)
    canvas.alpha_composite(mono, ((size - mono.width) // 2, (size - mono.height) // 2))
    return canvas


def main() -> None:
    PUBLIC.mkdir(parents=True, exist_ok=True)
    WEB.mkdir(parents=True, exist_ok=True)

    compose(1024).save(PUBLIC / "pluto-app-icon.png")
    for name, px in (("favicon-32.png", 32), ("icon-192.png", 192), ("icon-512.png", 512)):
        compose(px).save(PUBLIC / name)
    compose(180, rounded=True).save(PUBLIC / "apple-touch-icon.png")

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    compose(256).save(PUBLIC / "favicon.ico", sizes=ico_sizes)
    (ROOT / "packaging_win").mkdir(exist_ok=True)
    compose(256).save(ROOT / "packaging_win" / "pluto_scada.ico", sizes=ico_sizes)

    # نسخة جاهزة داخل مجلد الواجهة المبني (للخادم الذي يخدم web_ui مباشرة)
    for f in ("pluto-app-icon.png", "favicon-32.png", "icon-192.png", "icon-512.png", "apple-touch-icon.png", "favicon.ico"):
        (WEB / f).write_bytes((PUBLIC / f).read_bytes())
    print("icons written:", PUBLIC)


if __name__ == "__main__":
    main()
