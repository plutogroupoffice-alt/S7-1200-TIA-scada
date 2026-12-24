"""«نجاح» بلا أثر، و«رفض» يلبس ثوب النجاح — نفس صنف ورقة الإنتاج الفارغة.

المستند الفارغ في 2.10.15 كان يعيد 200 ثم يطبع ورقة بلا مكوّنات. هذه المجموعة
تحرس الصنف نفسه في ثلاثة مواضع أُثبتت بالقياس على قاعدة نظيفة:

1. **تسجيل إنتاج أمر مصنع يدوياً**: كان يرد 200 مع `ok: true` ثم يقول في نص
   الرسالة «لا يُقبل إدخال يدوي هنا». الشاشة تقرأ `ok` فتعلن «تم التسجيل»،
   والحقيقة: باتشات = 0، المخزون كما هو، القيود لا شيء. الآن `ok: false` صريح.

2. **سند قبض لا يحتسب نفسه**: تحصيل 5,000.00 على فاتورة 12,000.00 كان يطبع
   «إجمالي المدفوع 0.00» و«المتبقي 12,000.00» و«غير مسدَّدة» — أي أن السند
   الذي بيد العميل ينفي نفسه. المرجع الصحيح مجموع سندات الفاتورة.

3. **صلاحية غير موجودة**: `treasury.manage` لم تكن معرَّفة في `PERMISSIONS`،
   فسندا الصرف/القبض كانا في مهبّ صلاحية وهمية. الحارس: كل رمز صلاحية يطلبه
   أي مسار يجب أن يكون معرَّفاً، وإلا فالمسار إما مفتوح للكل أو مقفول للكل.

4. **التواريخ على الورق**: كل مستند يُبنى عبر `render_finance_html` كان يطبع
   `2026-12-01 00:00:00`. التاريخ يُطبع تاريخاً.
"""

from __future__ import annotations

import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import PERMISSIONS
from pluto_scada.db.models import Customer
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


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database

    db = tmp_path / "silent_empty.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db)
    bootstrap_database()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def customer(api):
    s = db_engine.SessionLocal()
    cu = Customer(code="C-SE", name="شركة الدلتا", phone="01001234567", account_status="ACTIVE")
    s.add(cu)
    s.flush()
    ids = {"customer_id": cu.id}
    s.commit()
    s.close()
    return ids


# --------------------------------------------------------------------------- #
# 1) أمر مصنع: رفض لا يُباع للشاشة كنجاح
# --------------------------------------------------------------------------- #
def test_plant_work_order_manual_entry_is_reported_as_rejected(api, customer):
    """200 + `ok: true` + «لم يُسجَّل شيء» في نفس الرد = إعلان كاذب.

    المقيس قبل الإصلاح على قاعدة نظيفة: الرد 200، `ok: true`، الباتشات 0،
    مجموع مخزون الخامات 35,440.00 كجم قبل الطلب وبعده، القيود لا تزيد عن
    قيدَي الافتتاحي (634,710.00).
    """
    h = _auth(api, "manager", "Manager@2026")
    # التركيبة من بيانات التثبيت النظيف (لها إصدار معتمد ومكوّنات فعلية).
    recipe_id = api.get("/api/recipes", headers=h).json()[0]["id"]
    wo = api.post("/api/catalog/work-orders", headers=h, json={
        "scope": "PLANT",
        "customer_id": customer["customer_id"],
        "recipe_id": recipe_id,
        "qty_kg": 2000,
        "batch_size_kg": 1000,
        "coverage_policy": "CHECK_STOCK",
    }).json()
    assert wo.get("order_number"), wo

    s = db_engine.SessionLocal()
    stock_before = float(s.execute(text("select coalesce(sum(current_qty_kg),0) from raw_material_stock")).scalar() or 0)
    batches_before = int(s.execute(text("select count(*) from production_batches")).scalar() or 0)
    s.close()

    r = api.post(f"/api/work-orders/{wo['order_number']}/produce", headers=h, json={"produced_kg": 1000})
    assert r.status_code == 200, r.text
    body = r.json()

    # الحقيقة: لا شيء حُفظ.
    assert body["ok"] is False, f"الشاشة ستعلن نجاحاً كاذباً: {body}"
    assert body.get("rejected") is True
    assert "لا يُقبل إدخال يدوي" in (body.get("message_ar") or "")
    assert body.get("batches") == []

    s = db_engine.SessionLocal()
    stock_after = float(s.execute(text("select coalesce(sum(current_qty_kg),0) from raw_material_stock")).scalar() or 0)
    batches_after = int(s.execute(text("select count(*) from production_batches")).scalar() or 0)
    produced = float(s.execute(text("select coalesce(actual_produced_kg,0) from work_orders where id=:i"),
                               {"i": 1}).scalar() or 0)
    s.close()

    assert batches_after == batches_before, "رُفض الطلب لكن أُنشئت باتشة"
    assert stock_after == pytest.approx(stock_before, abs=0.001), "رُفض الطلب لكن المخزون تحرّك"
    assert produced == pytest.approx(0.0, abs=0.001), "رُفض الطلب لكن أمر الشغل يعلن إنتاجاً"


# --------------------------------------------------------------------------- #
# 2) سند القبض يحتسب نفسه
# --------------------------------------------------------------------------- #
def test_collection_receipt_counts_its_own_payment(api, customer):
    """5,000.00 على فاتورة 12,000.00: مدفوع 5,000.00 ومتبقٍ 7,000.00.

    قبل الإصلاح كان السند يطبع «إجمالي المدفوع 0.00 / المتبقي 12,000.00»؛
    رقم يخالف الرقم المطبوع فوقه في نفس الورقة.
    """
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"],
        "invoice_date": "2026-12-01",
        "payment_terms": "CREDIT",
        "items": [{"description": "علف تام", "qty_kg": 1000.0, "unit_price": 12.0}],
    }).json()
    assert inv.get("total") == pytest.approx(12000.0, abs=0.01), inv

    pay = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
                   json={"amount": 5000.0, "paid_at": "2026-12-02", "method": "CASH"}).json()
    assert pay["status"] == "PARTIAL", pay

    html = api.get(f"/api/documents/sales-payment/{pay['payment_id']}", headers=h).text
    kv = _kv(html)

    assert kv["المبلغ المحصَّل"] == "5,000.00"
    assert kv["منها هذا السند"] == "5,000.00"
    assert kv["إجمالي المدفوع (كل السندات)"] == "5,000.00", kv
    assert kv["المتبقي بعد هذا السند"] == "7,000.00", kv
    assert kv["حالة الفاتورة"] == "مسدَّدة جزئياً", kv
    assert "0.00</strong>" not in html or "إجمالي المدفوع (كل السندات)" in html


def test_collection_receipt_totals_every_receipt(api, customer):
    """سندان 5,000.00 + 2,000.00: السند الثاني يطبع مدفوعاً 7,000.00 ومتبقياً 5,000.00."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"],
        "invoice_date": "2026-12-01",
        "payment_terms": "CREDIT",
        "items": [{"description": "علف تام", "qty_kg": 1000.0, "unit_price": 12.0}],
    }).json()
    api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
             json={"amount": 5000.0, "paid_at": "2026-12-02"})
    second = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
                      json={"amount": 2000.0, "paid_at": "2026-12-03"}).json()

    kv = _kv(api.get(f"/api/documents/sales-payment/{second['payment_id']}", headers=h).text)
    assert kv["منها هذا السند"] == "2,000.00"
    assert kv["إجمالي المدفوع (كل السندات)"] == "7,000.00", kv
    assert kv["المتبقي بعد هذا السند"] == "5,000.00", kv


# --------------------------------------------------------------------------- #
# 3) لا صلاحية وهمية
# --------------------------------------------------------------------------- #
def test_every_permission_demanded_by_a_route_is_defined():
    """`treasury.manage` كانت مطلوبة في مسارين وغير معرَّفة في `PERMISSIONS`.

    رمز غير معرَّف لا يُنشئ خطأ: `require_any_perm` يمرّ إن توفّر أي رمز آخر
    في القائمة، فإن كان وحده يصير المسار مقفولاً على الجميع بلا تفسير.
    """
    import pathlib

    defined = {p[0] for p in PERMISSIONS}
    demanded: set[str] = set()
    root = pathlib.Path(__file__).resolve().parents[1] / "pluto_scada" / "api"
    pattern = re.compile(r"require_(?:any_)?perm\(([^)]*)\)")
    for py in root.glob("*.py"):
        for args in pattern.findall(py.read_text(encoding="utf-8", errors="ignore")):
            for code in re.findall(r"[\"']([a-z_]+\.[a-z_]+)[\"']", args):
                demanded.add(code)

    assert demanded, "لم يُقرأ أي رمز صلاحية — الحارس نفسه معطّل"
    unknown = sorted(demanded - defined)
    assert not unknown, f"رموز صلاحية مطلوبة وغير معرَّفة: {unknown}"


# --------------------------------------------------------------------------- #
# 4) التاريخ على الورق تاريخ
# --------------------------------------------------------------------------- #
def test_documents_print_dates_without_midnight_timestamp():
    """`2026-12-01 00:00:00` على سند يُسلَّم لعميل: وقتٌ لم يحدث ولا معنى له."""
    from pluto_scada.services.finance_report_service import _fmt, render_finance_html

    assert _fmt(datetime(2026, 12, 1)) == "2026-12-01"
    assert _fmt(datetime(2026, 12, 2, 9, 5)) == "2026-12-02 09:05"
    html = render_finance_html(
        "عنوان", "فرعي",
        [{"kind": "kv", "title": "قسم", "items": [("التاريخ", datetime(2026, 12, 1))]}],
        {},
    )
    assert "2026-12-01" in html
    assert "00:00:00" not in html
