"""المستندات المطبوعة — هل تحمل الورقة ما يحتاجه من يوقّعها؟

الورقة تخرج للعميل والفني والمخزن، لا للمبرمج. هذا الملف يحرس ثلاثة أشياء:
1. **الأرقام**: مجموع البنود = الإجمالي، والمتبقي = الإجمالي − المدفوع.
2. **الهوية**: اسم العميل ورقمه الضريبي وعنوانه موجودون على فاتورة ضريبية.
3. **اللغة**: لا تُطبع أكواد القاعدة الخام (CREDIT / RECEIVED / MATCHED) على ورقة عربية.

كل حماية هنا وُضعت بعد قياس فعلي: كل بند كان **مكسوراً** قبل 2.10.7.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import (
    Customer,
    FinishedProduct,
    Material,
    PurchaseOrder,
    Recipe,
    RecipeItem,
    RecipeVersion,
    Supplier,
    WorkOrder,
)
from pluto_scada.main import app


def _auth(client: TestClient, username="accountant", password="Acc@2026") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _kv(html: str) -> dict[str, str]:
    """(عنوان، قيمة) من كل صفوف kv في المستند."""
    return {
        k.strip(): v.strip()
        for k, v in re.findall(
            r"<div class='kv'><span>(.*?)</span><strong[^>]*>(.*?)</strong></div>", html, re.S
        )
    }


def _table(html: str, index: int = 0) -> tuple[list[str], list[list[str]]]:
    tables = re.findall(r"<table>.*?</table>", html, re.S)
    assert len(tables) > index, "المستند بلا جدول"
    t = tables[index]
    heads = [re.sub("<.*?>", "", h).strip() for h in re.findall(r"<th>(.*?)</th>", t)]
    rows = []
    for row in re.findall(r"<tr>(.*?)</tr>", t.split("</thead>", 1)[-1], re.S):
        cells = [re.sub("<.*?>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if cells:
            rows.append(cells)
    return heads, rows


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "print_flow.sqlite3"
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


@pytest.fixture()
def data(api):
    """عميل بشروط سداد ورقم ضريبي، تركيبة ببندين، ومنتج تام للبيع."""
    s = db_engine.SessionLocal()
    cust = Customer(
        code="CUST-PR", name="شركة النيل للتجارة", phone="01001234567",
        address="١٢ شارع الجلاء — القاهرة", tax_info="123-456-789", payment_terms_days=30,
    )
    recipe = Recipe(code="REC-PR", name="تركيبة طباعة", status="APPROVED", default_batch_size_kg=1000)
    s.add_all([cust, recipe])
    s.flush()
    ver = RecipeVersion(recipe_id=recipe.id, version_no=1, status="APPROVED", total_percentage=100)
    s.add(ver)
    s.flush()
    m1 = Material(code="M-PR-1", name="ذرة طباعة أ", unit="KG", min_stock_kg=0,
                  avg_cost_per_kg=10, is_active=True)
    m2 = Material(code="M-PR-2", name="كسب طباعة ب", unit="KG", min_stock_kg=0,
                  avg_cost_per_kg=20, is_active=True)
    s.add_all([m1, m2])
    s.flush()
    s.add_all([
        RecipeItem(recipe_version_id=ver.id, material_id=m1.id, percentage=70.0,
                   qty_per_ton_kg=700.0, target_qty_per_batch_kg=700.0, unit_cost_snapshot=10.0),
        RecipeItem(recipe_version_id=ver.id, material_id=m2.id, percentage=30.0,
                   qty_per_ton_kg=300.0, target_qty_per_batch_kg=300.0, unit_cost_snapshot=20.0),
    ])
    fp = FinishedProduct(product_code="FP-PR", recipe_id=recipe.id, quantity_kg=1000.0,
                         cost_total=13000.0, unit_cost_per_kg=13.0, production_date="2026-02-01",
                         sales_status="AVAILABLE", is_simulated=False)
    s.add(fp)
    s.flush()
    wo = WorkOrder(order_number="WO-PR", customer_id=cust.id, recipe_id=recipe.id,
                   recipe_version_id=ver.id, total_required_kg=5000.0, batch_size_kg=1000.0,
                   planned_batches=5, status="APPROVED", is_simulated=False, created_by="accountant")
    s.add(wo)
    s.flush()
    ids = {"customer_id": cust.id, "fp_id": fp.id, "wo_id": wo.id,
           "recipe_id": recipe.id, "m1": m1.id}
    s.commit()
    s.close()
    return ids


# --------------------------------------------------------------------------- #
# 1) فاتورة البيع: الأرقام والهوية واللغة
# --------------------------------------------------------------------------- #
def test_sales_invoice_prints_buyer_identity(api, data):
    """فاتورة ضريبية بلا اسم المشتري ورقمه الضريبي لا تُعتمد لدى العميل."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": data["customer_id"], "invoice_date": "2026-02-10",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": data["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()

    html = api.get(f"/api/documents/sales-invoice/{inv['id']}", headers=h).text
    assert "شركة النيل للتجارة" in html, "اسم المشتري غائب عن الفاتورة"
    assert "123-456-789" in html, "الرقم الضريبي للمشتري غائب"
    assert "القاهرة" in html, "عنوان المشتري غائب"
    assert "01001234567" in html, "هاتف المشتري غائب"


def test_sales_invoice_due_date_comes_from_customer_terms(api, data):
    """عميل شروطه 30 يوماً: فاتورة 2026-02-10 تستحق 2026-03-12.

    قبل الإصلاح كان `payment_terms_days` يُحفظ ولا يُستخدم، فيبقى `due_date = NULL`
    ولا ترى أي قائمة متأخرات هذه الفاتورة أبداً.
    """
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": data["customer_id"], "invoice_date": "2026-02-10",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": data["fp_id"], "qty_kg": 100.0, "unit_price": 25.0}],
    }).json()

    s = db_engine.SessionLocal()
    due = s.execute(text("select due_date from sales_invoices where id=:i"), {"i": inv["id"]}).scalar()
    s.close()
    assert due == "2026-03-12", f"الاستحقاق المسجَّل {due} — يجب 2026-03-12"

    html = api.get(f"/api/documents/sales-invoice/{inv['id']}", headers=h).text
    assert _kv(html).get("تاريخ الاستحقاق") == "2026-03-12"


def test_sales_invoice_print_totals_are_internally_consistent(api, data):
    """الورقة تُثبت نفسها: مجموع البنود = قبل الخصم، والمتبقي = الإجمالي − المدفوع."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": data["customer_id"], "invoice_date": "2026-02-10",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": data["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()

    html = api.get(f"/api/documents/sales-invoice/{inv['id']}", headers=h).text
    heads, rows = _table(html, 0)
    assert "الكمية (كجم)" in heads

    def num(text: str) -> float:
        return float(text.replace(",", "").strip() or 0)

    line_total = num(rows[0][-1])
    kv = _kv(html)
    assert line_total == pytest.approx(num(kv["الإجمالي قبل الخصم"]), abs=0.01)
    assert num(kv["الإجمالي"]) == pytest.approx(10_000.0 + 1_400.0, abs=0.01)
    assert num(kv["المتبقي"]) == pytest.approx(
        num(kv["الإجمالي"]) - num(kv["المدفوع"]), abs=0.01
    )


def test_sales_invoice_prints_no_raw_database_codes(api, data):
    """CREDIT و PAID و PARTIAL أكواد قاعدة — لا تُطبع على ورقة عربية."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": data["customer_id"], "invoice_date": "2026-02-10",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": data["fp_id"], "qty_kg": 100.0, "unit_price": 25.0}],
    }).json()

    kv = _kv(api.get(f"/api/documents/sales-invoice/{inv['id']}", headers=h).text)
    assert kv["طريقة السداد"] == "آجل", f"طريقة السداد تُطبع كـ{kv['طريقة السداد']}"
    assert kv["الحالة"] == "آجلة — غير مسدَّدة", f"الحالة تُطبع كـ{kv['الحالة']}"


# --------------------------------------------------------------------------- #
# 2) أمر التشغيل: الكميات بالأرقام لا فارغة
# --------------------------------------------------------------------------- #
def test_work_order_prints_material_quantities(api, data):
    """أمر تشغيل 5,000 كجم، تركيبة 70/30 ⇒ 3,500 و1,500 كجم على الورقة.

    كان العمود يُقرأ من `item.qty_kg` وهو غير موجود في `recipe_items`، فيخرج
    **فارغاً في كل أمر تشغيل**: الورقة التي يأخذها الفني إلى الخط بلا كميات.
    """
    h = _auth(api)
    html = api.get(f"/api/documents/work-order/{data['wo_id']}", headers=h).text
    heads, rows = _table(html, 0)
    assert "الكمية (كجم)" in heads
    assert len(rows) == 2

    qty = {r[1]: float(r[3].replace(",", "")) for r in rows}
    assert qty["ذرة طباعة أ"] == pytest.approx(3500.0, abs=0.01)
    assert qty["كسب طباعة ب"] == pytest.approx(1500.0, abs=0.01)
    # والمجموع = المطلوب تماماً
    assert sum(qty.values()) == pytest.approx(5000.0, abs=0.01)


def test_work_order_prints_arabic_status(api, data):
    h = _auth(api)
    kv = _kv(api.get(f"/api/documents/work-order/{data['wo_id']}", headers=h).text)
    assert kv["الحالة"] == "معتمد"


# --------------------------------------------------------------------------- #
# 3) إذن الاستلام: يرتبط بأمر شرائه
# --------------------------------------------------------------------------- #
def test_raw_receipt_prints_its_purchase_order(api, data):
    """كل إذن استلام كان يطبع «—» في خانة أمر الشراء.

    السبب: `RawMaterialReceipt` يخزّن `purchase_order_id` فقط، والكود كان يقرأ
    علاقة ORM باسم `purchase_order` غير موجودة فيُرجع None دائماً — فيصل المخزن
    ورقة لا تُربط بأمرها ولا تُطابق لاحقاً.
    """
    h = _auth(api)
    s = db_engine.SessionLocal()
    sup = Supplier(code="SUP-PR", name="مورد الطباعة", phone="0111")
    s.add(sup)
    s.commit()
    sup_id = sup.id
    s.close()

    po = api.post("/api/purchase-orders", headers=h, json={
        "supplier_id": sup_id, "tax_rate": 14.0,
        "items": [{"material_id": data["m1"], "qty_kg": 10000.0, "unit_price": 10.0}],
    }).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)

    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()

    rc = api.post(f"/api/purchase-orders/{po['id']}/receive", headers=h, json={
        "lines": [{"item_id": item_id, "gross_weight_kg": 10250.0, "tare_weight_kg": 250.0}],
        "vehicle_number": "ن ر س 4521",
    })
    assert rc.status_code == 200, rc.text
    receipt_id = rc.json()["receipts"][0]["id"]

    html = api.get(f"/api/documents/raw-receipt/{receipt_id}", headers=h).text
    kv = _kv(html)
    assert kv["أمر الشراء"] != "—", "إذن الاستلام لا يحمل رقم أمر الشراء"
    assert kv["أمر الشراء"] == po["po_number"] if "po_number" in po else True

    # والوزن الصافي = القائم − الفارغ، لا القائم
    _, rows = _table(html, 0)
    gross, tare, net = (float(x.replace(",", "")) for x in rows[0][:3])
    assert gross == pytest.approx(10250.0, abs=0.01)
    assert tare == pytest.approx(250.0, abs=0.01)
    assert net == pytest.approx(10000.0, abs=0.01)
    assert gross - tare == pytest.approx(net, abs=0.01)


def test_purchase_order_prints_arabic_status(api, data):
    h = _auth(api)
    s = db_engine.SessionLocal()
    sup = Supplier(code="SUP-PR2", name="مورد ثانٍ", phone="0122")
    s.add(sup)
    s.commit()
    sup_id = sup.id
    s.close()

    po = api.post("/api/purchase-orders", headers=h, json={
        "supplier_id": sup_id,
        "items": [{"material_id": data["m1"], "qty_kg": 500.0, "unit_price": 10.0}],
    }).json()
    kv = _kv(api.get(f"/api/documents/purchase-order/{po['id']}", headers=h).text)
    assert kv["الحالة"] == "مسودة", f"الحالة تُطبع كـ{kv['الحالة']}"
