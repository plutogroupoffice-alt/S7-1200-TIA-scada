"""الصورة المرفوضة (ترس + سنبلة) — لا وجود لها في التطبيق، لا في ملف ولا في مسار.

2.10.17 — طلب صريح: «الصورة دي مش عايز يكون لها أي وجود في أي مكان في التطبيق نهائي».

الحارس هنا يقيس الوجود الفعلي لا النيّة:
1. لا ملف بهذا الاسم في أصول الواجهة المصدرية ولا في الأصول المبنية التي تُشحن.
2. الخادم لا يخدم `/pluto-logo.png` (404) — فلا تُعرض صورة قديمة من ذاكرة المتصفح
   ولا من حزمة سابقة بعد التحديث.
3. حزمة الواجهة المبنية لا تذكر الاسم إطلاقاً — لو أعادها أحد إلى شاشة، يسقط الاختبار.
"""

from __future__ import annotations

import pathlib

import pytest
from fastapi.testclient import TestClient

import pluto_scada
from pluto_scada.main import app

REJECTED = "pluto-logo.png"


def _repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[1]


def test_rejected_image_is_not_in_the_source_assets():
    public = _repo_root() / "frontend" / "public"
    found = sorted(p.name for p in public.glob("*.png") if p.name == REJECTED)
    assert not found, f"الصورة المرفوضة ما زالت في أصول الواجهة: {found}"


def test_rejected_image_is_not_in_the_built_assets():
    web_dir = pathlib.Path(pluto_scada.__file__).resolve().parent / "web_ui"
    if not web_dir.exists():  # تشغيل بلا بناء واجهة
        pytest.skip("web_ui غير مبني في هذه البيئة")
    assert not (web_dir / REJECTED).exists(), "الصورة المرفوضة تُشحن مع المثبَّت"


def test_server_never_serves_the_rejected_image():
    with TestClient(app) as client:
        res = client.get(f"/{REJECTED}")
        assert res.status_code == 404, (
            f"الخادم ما زال يخدم الصورة المرفوضة ({res.status_code}) — "
            "أزل المسار من main.py"
        )


def test_built_bundle_does_not_reference_the_rejected_image():
    web_dir = pathlib.Path(pluto_scada.__file__).resolve().parent / "web_ui"
    assets = web_dir / "assets"
    if not assets.exists():
        pytest.skip("web_ui غير مبني في هذه البيئة")
    bundle = "".join(
        f.read_text(encoding="utf-8", errors="ignore") for f in assets.glob("*.js")
    )
    assert bundle, "لا توجد حزمة JS مقروءة — الحارس نفسه معطّل"
    assert REJECTED not in bundle, "حزمة الواجهة ما زالت تطلب الصورة المرفوضة"
