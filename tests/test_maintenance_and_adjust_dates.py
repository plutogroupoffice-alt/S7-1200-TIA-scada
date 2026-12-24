"""أوامر الصيانة والتسويات المخزنية وتيكت الباتشة — تدقيق بالأرقام.

العيوب التي وُجدت بالقياس على قاعدة مؤقتة:

1. تسوية/جرد مخزني بلا تاريخ: «جرد نهاية سبتمبر» يُدخَل في ديسمبر فيُسجَّل
   في ديسمبر (``created_at`` والقيد معاً)، فتقرير سبتمبر يظهر بلا جرد
   وديسمبر يحمل فرقاً ليس له.
2. أمر صيانة بلا تاريخ بدء: ``started_at`` يأخذ لحظة الإدخال، و``close``
   يختم ``local_now()``. صيانة تمت 2026-09-15 تُنسَب لشهر الإدخال.
3. **أمر الصيانة لم يكن يُطبع إطلاقاً**: ``rec.equipment.name`` والجدول
   ``equipment`` بلا عمود ``name`` (له ``name_ar``/``name_en``) → 500.
4. الورقة تعرض «إجمالي قيمة قطع الغيار» فقط — أجرة الفني/الورشة غير موجودة
   في أي مكان، فصيانة خارجية بـ 800 جنيه تظهر بصفر تكلفة.
5. قطعة غيار تُصرف لأمر صيانة بتاريخ قديم تُقيَّد بتاريخ الصرف الحقيقي
   (``created_at`` القديم) لا بتاريخ الأمر.
6. تيكت الباتشة يعرض تكلفة كل بند ولا يعرض إجمالي التكلفة ولا تكلفة الكيلو.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import (
    Equipment,
    Material,
    Recipe,
    RecipeItem,
    RecipeVersion,
    SparePart,
    SparePartCategory,
    Supplier,
)
from pluto_scada.main import app


def _auth(client: TestClient, username="accountant", password="Acc@2026") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _kv(html: str) -> dict[str, str]:
    return {
        k.strip(): v.strip()
        for k, v in re.findall(
            r"<div class='kv'><span>(.*?)</span><strong[^>]*>(.*?)</strong></div>", html, re.S
        )
    }


def _num(label: str) -> float:
    return float(label.replace(",", "").strip() or 0)


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "maint_dates.sqlite3"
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


def _material(code: str, name: str, cost: float = 10.0) -> int:
    s = db_engine.SessionLocal()
    m = Material(code=code, name=name, unit="KG", min_stock_kg=0.0, avg_cost_per_kg=cost, is_active=True)
    s.add(m)
    s.commit()
    mid = m.id
    s.close()
    return mid


def _spare_part() -> tuple[int, int]:
    s = db_engine.SessionLocal()
    cat = SparePartCategory(code=f"EL-{_spare_part.n}", name_ar="كهرباء", section="ELECTRICAL")
    _spare_part.n += 1
    s.add(cat)
    s.flush()
    part = SparePart(
        code=f"SP-{_spare_part.n}",
        name_ar="لمبة إشارة",
        category_id=cat.id,
        unit="قطعة",
        quantity_on_hand=10.0,
        unit_price=50.0,
    )
    s.add(part)
    s.flush()
    eq = Equipment(
        code=f"EQ-{_spare_part.n}",
        name_ar="خلاط 1",
        name_en="Mixer 1",
        equipment_type="MIXER",
        maintenance_interval_hours=0,
    )
    s.add(eq)
    s.commit()
    pid, eid = part.id, eq.id
    s.close()
    return pid, eid


_spare_part.n = 0


# --------------------------------------------------------------------------- #
# 1) تسوية مخزنية بتاريخ المحضر
# --------------------------------------------------------------------------- #
def test_stock_count_carries_count_date(api):
    """جرد 2026-09-30 يُقيَّد في سبتمبر لا في تاريخ إدخاله."""
    wh = _auth(api, "warehouse", "Store@2026")
    mid = _material("M-ADJ", "خامة جرد")
    r = api.post(
        "/api/inventory/adjust",
        headers=wh,
        json={
            "material_id": mid,
            "mode": "PHYSICAL_COUNT",
            "qty_value_kg": 500,
            "reason": "جرد نهاية سبتمبر",
            "txn_date": "2026-09-30",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["txn_date"] == "2026-09-30"

    s = db_engine.SessionLocal()
    created = str(s.execute(text("select created_at from inventory_transactions where material_id=:m"), {"m": mid}).scalar())
    entry = s.execute(
        text("select entry_date from journal_entries where source_type='INVENTORY_ADJUSTMENT'"), {}
    ).scalar()
    s.close()
    assert created.startswith("2026-09-30"), created
    assert entry == "2026-09-30"


def test_stock_count_rejects_bad_date(api):
    wh = _auth(api, "warehouse", "Store@2026")
    mid = _material("M-ADJ2", "خامة جرد 2")
    r = api.post(
        "/api/inventory/adjust",
        headers=wh,
        json={"material_id": mid, "qty_value_kg": -5, "reason": "تلف", "txn_date": "30/09/2026"},
    )
    assert r.status_code == 400
    assert "YYYY-MM-DD" in r.json()["detail"]


# --------------------------------------------------------------------------- #
# 2) أمر الصيانة: التاريخ، الأجرة، والطباعة
# --------------------------------------------------------------------------- #
def _open_record(api, headers, **extra):
    body = {
        "record_type": "EXTERNAL",
        "external_company": "ورشة النور",
        "work_description": "تبديل لمبة",
        "started_at": "2026-09-15",
        **extra,
    }
    r = api.post("/api/maintenance-records", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_maintenance_record_carries_work_date(api):
    mgr = _auth(api, "manager", "Manager@2026")
    _, eid = _spare_part()
    rid = _open_record(api, mgr, equipment_id=eid, labor_cost=800)

    c = api.post(f"/api/maintenance-records/{rid}/close", headers=mgr, json={"finished_at": "2026-09-17"})
    assert c.status_code == 200, c.text

    s = db_engine.SessionLocal()
    row = s.execute(
        text("select started_at, finished_at, labor_cost from maintenance_records where id=:i"), {"i": rid}
    ).one()
    s.close()
    assert str(row[0]).startswith("2026-09-15")
    assert str(row[1]).startswith("2026-09-17")
    assert float(row[2]) == 800.0


def test_maintenance_close_before_start_rejected(api):
    mgr = _auth(api, "manager", "Manager@2026")
    rid = _open_record(api, mgr)
    r = api.post(f"/api/maintenance-records/{rid}/close", headers=mgr, json={"finished_at": "2026-09-01"})
    assert r.status_code == 400


def test_maintenance_labor_is_posted_on_work_date(api):
    """أجرة 800 جنيه = مصروف 5200 في تاريخ الصيانة، لا في تاريخ الإدخال."""
    mgr = _auth(api, "manager", "Manager@2026")
    _open_record(api, mgr, labor_cost=800)

    s = db_engine.SessionLocal()
    rows = [
        tuple(r)
        for r in s.execute(
            text(
                "select entry_date, source_type, total_debit, total_credit "
                "from journal_entries where source_type='MAINTENANCE_LABOR'"
            )
        )
    ]
    s.close()
    assert rows == [("2026-09-15", "MAINTENANCE_LABOR", 800.0, 800.0)]


def test_maintenance_record_prints_without_equipment_name(api):
    """كانت الطباعة تسقط بـ 500 لأن `Equipment` بلا عمود `name`."""
    mgr = _auth(api, "manager", "Manager@2026")
    _, eid = _spare_part()
    rid = _open_record(api, mgr, equipment_id=eid, labor_cost=800)
    r = api.get(f"/api/documents/maintenance-record/{rid}", headers=mgr)
    assert r.status_code == 200, r.text[:400]
    kv = _kv(r.text)
    assert kv["المعدة"] == "خلاط 1"
    assert kv["قيمة قطع الغيار"] == "0.00"
    assert _num(kv["أجرة الفني / الورشة"]) == 800.0
    assert _num(kv["إجمالي تكلفة أمر الصيانة"]) == 800.0


def test_maintenance_parts_add_up_on_paper(api):
    """3 قطع × 50 = 150 غيار + 800 أجرة = 950 إجمالي أمر الصيانة."""
    mgr = _auth(api, "manager", "Manager@2026")
    pid, _ = _spare_part()
    rid = _open_record(api, mgr, labor_cost=800)
    p = api.post(f"/api/maintenance-records/{rid}/parts", headers=mgr, json={"source": "STOCK", "part_id": pid, "qty": 3})
    assert p.status_code == 200, p.text

    kv = _kv(api.get(f"/api/documents/maintenance-record/{rid}", headers=mgr).text)
    parts_cost = _num(kv["قيمة قطع الغيار"])
    labor = _num(kv["أجرة الفني / الورشة"])
    total = _num(kv["إجمالي تكلفة أمر الصيانة"])
    assert parts_cost == 150.0
    assert labor == 800.0
    assert round(parts_cost + labor, 2) == total == 950.0


def test_spare_issue_posted_on_record_date(api):
    """القطعة المصروفة لأمر 2026-10-05 تُقيَّد في أكتوبر، لا في تاريخ الإدخال."""
    mgr = _auth(api, "manager", "Manager@2026")
    pid, _ = _spare_part()
    r = api.post(
        "/api/maintenance-records",
        headers=mgr,
        json={"record_type": "CORRECTIVE", "work_description": "تبديل لمبة", "started_at": "2026-10-05"},
    )
    rid = r.json()["id"]
    api.post(f"/api/maintenance-records/{rid}/parts", headers=mgr, json={"source": "STOCK", "part_id": pid, "qty": 3})

    s = db_engine.SessionLocal()
    mv = s.execute(
        text("select created_at from spare_part_movements where txn_type='ISSUE'")
    ).scalar()
    entry = s.execute(text("select entry_date from journal_entries where source_type='SPARE_ISSUE'")).scalar()
    stock = s.execute(text("select quantity_on_hand from spare_parts where id=:i"), {"i": pid}).scalar()
    s.close()
    assert str(mv).startswith("2026-10-05")
    assert entry == "2026-10-05"
    assert float(stock) == 7.0


# --------------------------------------------------------------------------- #
# 3) تيكت الباتشة: إجمالي التكلفة وتكلفة الكيلو
# --------------------------------------------------------------------------- #
def test_batch_ticket_shows_total_and_unit_cost(api):
    """700 كجم × 10 + 300 كجم × 20 = 13,000 جنيه ÷ 1,000 كجم = 13.00/كجم."""
    from datetime import datetime

    from pluto_scada.db.models import ProductionBatch
    from pluto_scada.services.inventory_service import consume_for_completed_batch, create_raw_material_receipt

    h = _auth(api)
    s = db_engine.SessionLocal()
    m1 = Material(code="M-B1", name="ذرة تكلفة", unit="KG", min_stock_kg=0.0, avg_cost_per_kg=10.0, is_active=True)
    m2 = Material(code="M-B2", name="كسب تكلفة", unit="KG", min_stock_kg=0.0, avg_cost_per_kg=20.0, is_active=True)
    sup = Supplier(code="S-BT", name="مورد التكلفة", phone="0100")
    rec = Recipe(code="R-BT", name="تركيبة التكلفة", status="APPROVED", default_batch_size_kg=1000)
    s.add_all([m1, m2, sup, rec])
    s.flush()
    rv = RecipeVersion(recipe_id=rec.id, version_no=1, status="APPROVED", total_percentage=100)
    s.add(rv)
    s.flush()
    s.add_all(
        [
            RecipeItem(recipe_version_id=rv.id, material_id=m1.id, percentage=70, qty_per_ton_kg=700,
                       target_qty_per_batch_kg=700, unit_cost_snapshot=10),
            RecipeItem(recipe_version_id=rv.id, material_id=m2.id, percentage=30, qty_per_ton_kg=300,
                       target_qty_per_batch_kg=300, unit_cost_snapshot=20),
        ]
    )
    s.commit()
    ids = (m1.id, m2.id, sup.id, rec.id, rv.id)
    s.close()

    s = db_engine.SessionLocal()
    for mid, price in ((ids[0], 10.0), (ids[1], 20.0)):
        create_raw_material_receipt(
            s, supplier_id=ids[2], material_id=mid, gross_weight_kg=5000, tare_weight_kg=0,
            unit_price_per_kg=price, received_at="2026-03-01", username="wh", user_role="warehouse",
        )
        s.flush()
    b = ProductionBatch(
        batch_uid="BT-C1", batch_number="BT-C1", recipe_id=ids[3], recipe_version_id=ids[4],
        target_weight_kg=1000, actual_output_weight_kg=1000, production_date="2026-03-05",
        status="COMPLETED", is_simulated=False, started_at=datetime(2026, 3, 5, 8),
    )
    s.add(b)
    s.flush()
    consume_for_completed_batch(s, b)
    s.commit()
    bid = b.id
    s.close()

    kv = _kv(api.get(f"/api/documents/batch-ticket/{bid}", headers=h).text)
    assert _num(kv["إجمالي تكلفة الخامات"]) == 13000.0
    assert _num(kv["الوزن الفعلي المنتج (كجم)"]) == 1000.0
    assert _num(kv["تكلفة كيلو المنتج"]) == 13.0


# --------------------------------------------------------------------------- #
# 4) سعر المخزن هو مرجع تقييم الصرف دائماً (2.10.12)
# --------------------------------------------------------------------------- #
def _balance_1215() -> float:
    s = db_engine.SessionLocal()
    v = s.execute(
        text("select coalesce(sum(debit-credit),0) from journal_lines where account_code='1215'")
    ).scalar()
    s.close()
    return round(float(v or 0.0), 2)


def test_issue_price_cannot_be_overridden(api):
    """قطعة بسعر مخزن 50 تُصرف بِسعر مُرسَل 10 → القيد 2 × 50 = 100 لا 20."""
    mgr = _auth(api, "manager", "Manager@2026")
    pid, _ = _spare_part()
    rid = _open_record(api, mgr)
    before = _balance_1215()
    r = api.post(
        f"/api/maintenance-records/{rid}/parts",
        headers=mgr,
        json={"source": "STOCK", "part_id": pid, "qty": 2, "unit_price": 10},
    )
    assert r.status_code == 200, r.text

    s = db_engine.SessionLocal()
    price = s.execute(text("select unit_price from spare_part_movements where txn_type='ISSUE'")).scalar()
    audit = s.execute(
        text("select count(*) from audit_logs where action='SPARE_ISSUE_PRICE_OVERRIDE_IGNORED'")
    ).scalar()
    s.close()
    assert float(price) == 50.0
    assert audit == 1
    assert round(before - _balance_1215(), 2) == 100.0


def test_manual_issue_uses_store_price(api):
    """حركة مخزنية يدوية (ISSUE) بسعر مُرسَل مختلف تُقيَّم بسعر المخزن."""
    mgr = _auth(api, "manager", "Manager@2026")
    pid, _ = _spare_part()
    r = api.post(f"/api/spare-parts/{pid}/stock?txn_type=ISSUE", headers=mgr, json={"qty": 2, "unit_price": 999})
    assert r.status_code == 200, r.text
    s = db_engine.SessionLocal()
    price = s.execute(
        text("select unit_price from spare_part_movements where txn_type='ISSUE'")
    ).scalar()
    store = s.execute(text("select unit_price from spare_parts where id=:i"), {"i": pid}).scalar()
    s.close()
    assert float(price) == float(store) == 50.0


def test_receipt_still_accepts_purchase_price(api):
    """الاستلام وحده يُدخل سعر شراء جديداً بمتوسط مرجّح."""
    mgr = _auth(api, "manager", "Manager@2026")
    pid, _ = _spare_part()
    # 10 قطع × 50 = 500؛ استلام 10 × 100 = 1,000 → المتوسط 75
    r = api.post(f"/api/spare-parts/{pid}/stock?txn_type=RECEIPT", headers=mgr, json={"qty": 10, "unit_price": 100})
    assert r.status_code == 200, r.text
    s = db_engine.SessionLocal()
    row = s.execute(text("select quantity_on_hand, unit_price from spare_parts where id=:i"), {"i": pid}).one()
    s.close()
    assert float(row[0]) == 20.0
    assert float(row[1]) == 75.0


# --------------------------------------------------------------------------- #
# 5) رصيد قطع الغيار الافتتاحي مقيَّد ومطابق للمخزن (2.10.12)
# --------------------------------------------------------------------------- #
def test_spare_store_value_matches_ledger(api):
    """1215 يجب أن يساوي (كمية المخزن × سعره) لا أن يُترك صفراً أو سالباً."""
    from pluto_scada.services import expense_service as expense_svc

    s = db_engine.SessionLocal()
    out = expense_svc.reconcile_spare_parts(s, username="system")
    s.commit()
    store = s.execute(
        text("select coalesce(sum(quantity_on_hand*unit_price),0) from spare_parts")
    ).scalar()
    entry_dates = [
        str(r[0])
        for r in s.execute(text("select entry_date from journal_entries where source_type='SPARE_OPENING'"))
    ]
    capital = s.execute(
        text("select coalesce(sum(debit-credit),0) from journal_lines where account_code='3100'")
    ).scalar()
    s.close()
    assert out["opening_adjustment"] == 0.0
    assert _balance_1215() == round(float(store), 2) == 19600.00
    # تسوية لو احتاجت تكون بتاريخ الافتتاح لا اليوم، ورأس المال لا الأرباح المحتجزة
    assert all(d == "2000-01-01" for d in entry_dates)
    assert float(capital) == 0.0


def test_spare_opening_is_reconciled_to_store(api):
    """مخزون بلا قيد (صرف/تلف غير مُقيَّد) يُقفل الفرق بالدفاتر لا يُترك أصلاً مخفياً."""
    from pluto_scada.services import expense_service as expense_svc

    s = db_engine.SessionLocal()
    s.execute(
        text(
            "update spare_parts set quantity_on_hand = quantity_on_hand - 4 "
            "where id = (select min(id) from spare_parts)"
        )
    )
    s.commit()
    s.close()

    s = db_engine.SessionLocal()
    expense_svc.reconcile_spare_parts(s, username="system")
    s.commit()
    store = s.execute(
        text("select coalesce(sum(quantity_on_hand*unit_price),0) from spare_parts")
    ).scalar()
    s.close()
    assert _balance_1215() == round(float(store), 2)
