"""يولّد «علامة بلوتو» المفردة (`pluto-mark.png`) من الشعار الكامل.

الشعار الكامل يحتوي المونوجرام + كلمة ``PLUTO GROUP`` + تاجلاين
``INDUSTRIAL SOLUTIONS & SOLAR SYSTEMS``. عند الطباعة في فوتر الورقة (14px) أو في
فوتر الشاشة (18px) تتحوّل الكلمة والتاجلاين إلى ضبابة رمادية، لذلك نفصل المونوجرام
وحده على مربّع شفاف.

الملف يُكتب في مكانين:
- ``frontend/public/pluto-mark.png``  → يُخدَم على ``/pluto-mark.png`` (Vite ينسخه إلى web_ui)
- ``pluto_scada/web_ui/pluto-mark.png`` → يقرأه فوتر PDF مباشرةً (``report_service``)

    .venv/bin/python tools/make_pluto_mark.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "frontend" / "public" / "pluto-group-logo.png"
TARGETS = (
    ROOT / "frontend" / "public" / "pluto-mark.png",
    ROOT / "pluto_scada" / "web_ui" / "pluto-mark.png",
)

#: حدود المونوجرام داخل الشعار 1200×1200 (مقيسة على الشفافية، لا بالتقدير)
MARK_BOX = (318, 230, 852, 764)
PADDING_RATIO = 0.04
SIZE = 256


def build_mark() -> Image.Image:
    logo = Image.open(SOURCE).convert("RGBA")
    mark = logo.crop(MARK_BOX)
    side = max(mark.size)
    pad = int(side * PADDING_RATIO)
    canvas = Image.new("RGBA", (side + 2 * pad, side + 2 * pad), (0, 0, 0, 0))
    canvas.alpha_composite(mark, ((canvas.width - mark.width) // 2, (canvas.height - mark.height) // 2))
    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def main() -> None:
    mark = build_mark()
    for target in TARGETS:
        target.parent.mkdir(parents=True, exist_ok=True)
        mark.save(target)
        print(f"✓ {target.relative_to(ROOT)} ({target.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
