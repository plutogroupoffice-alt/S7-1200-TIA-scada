"""2.10.15 — زر «ورقة الإنتاج» كان يفتح شاشة فارغة تماماً.

المستخدم وصفها: «بيفتح صفحة فارغة تماما وبيقى التطبيق عندها عاجز».

العيوب الثلاثة، كلها مقيسة على قاعدة نظيفة:

1. **أمر المصنع كان يُرجع `requirement: []` دائماً** — الورقة تُفتح بلا مكوّنات،
   والباتشات صفر لأن الخط لم يبدأ، فلا يوجد أي شيء على الشاشة. وبالقياس: الأمر
   المطلوب 2,000 كجم بتركيبة بياض 18% يُرجع 14 مكوّناً مجموعها 2,000.000 كجم
   بالضبط، وكانت الورقة تُرجع صفراً.
2. **الواجهة لا تعرض `requirement` لأمر المصنع إطلاقاً** — القسم كان محصوراً في
   أوامر الغير، فأمر المصنع لا يظهر له أي جدول مهما أرسل الخادم.
3. **ورقة الإنتاج المطبوعة لم تُطلب من الزر** — والمسار `/api/documents/work-order/{id}`
   كان يقبل معرّفاً رقمياً فقط، فرقم الأمر `WO-2026-0001` يُرجع 422.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import Customer
from pluto_scada.main import app


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "sheet.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    with TestClient(app) as client:
        yield client


def _auth(client: TestClient, username="manager", password="Manager@2026") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _plant_order(api, *, qty: float = 2000.0) -> str:
    h = _auth(api)
    s = db_engine.SessionLocal()
    cus = s.scalar(select(Customer).where(Customer.code == "C-SHEET"))
    if cus is None:
        cus = Customer(code="C-SHEET", name="عميل ورقة الإنتاج", phone="0111", account_status="ACTIVE")
        s.add(cus)
        s.commit()
    cid = cus.id
    s.close()
    rcp = api.get("/api/recipes", headers=h).json()[0]
    r = api.post(
        "/api/catalog/work-orders",
        headers=h,
        json={
            "scope": "PLANT",
            "customer_id": cid,
            "recipe_id": rcp["id"],
            "qty_kg": qty,
            "batch_size_kg": 1000,
            "coverage_policy": "CHECK_STOCK",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["order_number"]


def test_plant_sheet_carries_the_material_requirement(api):
    """الورقة التي تُفتح على الشاشة تحمل نفس مكوّنات التركيبة، ومجموعها = المطلوب."""
    number = _plant_order(api, qty=2000.0)
    r = api.get(f"/api/work-orders/{number}/production", headers=_auth(api))
    assert r.status_code == 200, r.text
    sheet = r.json()

    assert sheet["scope"] == "PLANT"
    assert sheet["requirement"], "ورقة أمر المصنع رجعت بلا مكوّنات — شاشة فارغة"
    total = round(sum(float(x["theoretical_kg"]) for x in sheet["requirement"]), 3)
    assert total == 2000.0, total
    # كل بند يحمل رصيد مخزن المصنع ليعرف الفني إن كانت التغطية كافية
    for row in sheet["requirement"]:
        assert row["material_name"]
        assert row["trust_balance_kg"] >= 0
        assert row["has_account"] is True


def test_plant_sheet_scales_with_required_quantity(api):
    """10,000 كجم = خمسة أضعاف 2,000: الكميات تتضاعف بالنِسَب لا تُثبَّت."""
    first = _plant_order(api, qty=2000.0)
    second = _plant_order(api, qty=10000.0)
    h = _auth(api)
    a = api.get(f"/api/work-orders/{first}/production", headers=h).json()
    b = api.get(f"/api/work-orders/{second}/production", headers=h).json()
    for ra, rb in zip(a["requirement"], b["requirement"], strict=False):
        assert round(float(rb["theoretical_kg"]), 2) == round(float(ra["theoretical_kg"]) * 5, 2)


def test_printed_sheet_opens_by_order_number(api):
    """رقم الأمر WO-2026-0001 يفتح الورقة (كان 422 لأن المسار يقبل رقماً فقط)."""
    number = _plant_order(api)
    h = _auth(api)
    by_number = api.get(f"/api/documents/work-order/{number}", headers=h)
    assert by_number.status_code == 200, by_number.text
    assert "مكوّنات التركيبة" in by_number.text

    s = db_engine.SessionLocal()
    wo_id = s.execute(text("select id from work_orders limit 1")).scalar()
    s.close()
    by_id = api.get(f"/api/documents/work-order/{wo_id}", headers=h)
    assert by_id.status_code == 200
    # نفس الورقة: نفس الكميات
    def _qty(html: str) -> list[str]:
        return [c.strip() for c in re.findall(r"<td[^>]*>\s*([\d,]+\.\d{2})\s*</td>", html)]

    assert _qty(by_number.text) == _qty(by_id.text)


def test_unknown_order_returns_404_not_422(api):
    r = api.get("/api/documents/work-order/WO-9999-9999", headers=_auth(api))
    assert r.status_code == 404
    assert "أمر التشغيل غير موجود" in r.json()["detail"]
