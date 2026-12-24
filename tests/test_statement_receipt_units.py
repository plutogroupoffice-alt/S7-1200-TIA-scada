"""كشف الحساب · سند القبض · الأصناف بالعدد.

ثلاثة مسارات كانت تُنتج ورقة تبدو سليمة وهي خاطئة:
1. سند القبض كان يتجاهل تاريخ التحصيل المُدخل بصمت، ويعرض حالة الفاتورة بوصف بضاعة.
2. سند القبض كان يحمل رقماً بلا تفقيط — وهو سند يُوقّعه العميل بخط يده.
3. كل سطر بيع كان يُطبع تحت عنوان «الكمية (كجم)» حتى لو كان 12 قطعة فلتر.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import Customer, FinishedProduct, Recipe
from pluto_scada.main import app
from pluto_scada.services.tafqit import amount_in_words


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


def _table(html: str, index: int = 0):
    tables = re.findall(r"<table>.*?</table>", html, re.S)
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

    db = tmp_path / "stmt_flow.sqlite3"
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
def customer(api):
    s = db_engine.SessionLocal()
    cu = Customer(code="C-ST", name="شركة النيل للتجارة", phone="01001234567",
                  address="١٢ شارع الجلاء — القاهرة", tax_info="123-456-789",
                  payment_terms_days=30, credit_limit=50000.0)
    r = Recipe(code="R-ST", name="تركيبة", status="APPROVED", default_batch_size_kg=1000)
    s.add_all([cu, r])
    s.flush()
    fp = FinishedProduct(product_code="FP-ST", recipe_id=r.id, quantity_kg=5000.0,
                         cost_total=65000.0, unit_cost_per_kg=13.0, production_date="2026-01-05",
                         sales_status="AVAILABLE", is_simulated=False)
    s.add(fp)
    s.flush()
    ids = {"customer_id": cu.id, "fp_id": fp.id}
    s.commit()
    s.close()
    return ids


# --------------------------------------------------------------------------- #
# 1) تاريخ التحصيل المُدخل يجب أن يُحترم
# --------------------------------------------------------------------------- #
def test_payment_respects_the_collection_date(api, customer):
    """`paid_at` كان يُرسَل ويُهمَل: كل دفعة تُسجَّل بلحظة الإدخال.

    الأثر: التحصيل النقدي المستلم 2026-09-15 ويُدخَل 2026-12-09 يُقيَّد في ديسمبر —
    فكشف سبتمبر يظهر غير محصَّل، ودفتر ديسمبر يستلم إيراداً لم يحدث فيه.
    """
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()

    pay = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h, json={
        "amount": 5000.0, "paid_at": "2026-09-15", "method": "CHEQUE", "reference": "CHQ-9911",
    })
    assert pay.status_code == 200, pay.text

    s = db_engine.SessionLocal()
    paid_at = s.execute(text("select paid_at from sales_payments")).scalar()
    entry_day = s.execute(
        text("select entry_date from journal_entries where source_type='SALES_PAYMENT'")
    ).scalar()
    s.close()

    assert str(paid_at).startswith("2026-09-15"), f"تاريخ الدفعة {paid_at} — يجب 2026-09-15"
    assert str(entry_day) == "2026-09-15", f"قيد الدفعة في {entry_day} — يجب 2026-09-15"


def test_invalid_collection_date_is_refused(api, customer):
    """تاريخ غير صالح يُرفض صراحةً، لا يسقط على «الآن» بهدوء."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 100.0, "unit_price": 25.0}],
    }).json()

    bad = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
                   json={"amount": 100.0, "paid_at": "15/09/2026"})
    assert bad.status_code == 400, f"تاريخ مقلوب مرّ: {bad.status_code}"
    assert "تاريخ التحصيل" in bad.text


# --------------------------------------------------------------------------- #
# 2) سند القبض: تفقيط + لغة + هوية
# --------------------------------------------------------------------------- #
def test_collection_receipt_prints_amount_in_words(api, customer):
    """سند يُوقّعه العميل يحمل المبلغ بالمحروف، لا رقماً وحده."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()
    pay = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
                   json={"amount": 5000.0, "paid_at": "2026-09-15", "method": "CHEQUE"}).json()

    kv = _kv(api.get(f"/api/documents/sales-payment/{pay['payment_id']}", headers=h).text)
    assert kv["المبلغ كتابةً"] == "خمسة آلاف جنيه مصري فقط لا غير"
    assert kv["المبلغ المحصَّل"] == "5,000.00"


def test_collection_receipt_prints_invoice_status_not_delivery_status(api, customer):
    """`PARTIAL` في الفواتير «مسدَّدة جزئياً»؛ كانت تُطبع «مُسلَّم جزئياً» — وصف بضاعة."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()
    pay = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
                   json={"amount": 5000.0, "paid_at": "2026-09-15"}).json()

    kv = _kv(api.get(f"/api/documents/sales-payment/{pay['payment_id']}", headers=h).text)
    assert kv["حالة الفاتورة"] == "مسدَّدة جزئياً", f"الحالة: {kv['حالة الفاتورة']}"
    assert kv["تاريخ التحصيل"] == "2026-09-15"


def test_collection_receipt_prints_customer_identity(api, customer):
    """السند يُعطى للعميل: اسمه ورقمه الضريبي يجب أن يكونا عليه."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 100.0, "unit_price": 25.0}],
    }).json()
    pay = api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h,
                   json={"amount": 1000.0, "paid_at": "2026-09-15"}).json()

    html = api.get(f"/api/documents/sales-payment/{pay['payment_id']}", headers=h).text
    assert "شركة النيل للتجارة" in html
    assert "123-456-789" in html, "الرقم الضريبي للعميل غائب عن سند القبض"


# --------------------------------------------------------------------------- #
# 3) التفقيط (دالة مستقلة)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "amount,expected",
    [
        (1, "جنيه مصري واحد فقط لا غير"),
        (2, "جنيهان مصريان فقط لا غير"),
        (3, "ثلاثة جنيه مصري فقط لا غير"),
        (11, "أحد عشر جنيه مصري فقط لا غير"),
        (100, "مئة جنيه مصري فقط لا غير"),
        (5000, "خمسة آلاف جنيه مصري فقط لا غير"),
        (11400, "أحد عشر ألف وأربعمئة جنيه مصري فقط لا غير"),
        (21000, "واحد وعشرون ألف جنيه مصري فقط لا غير"),
        (1000000, "مليون جنيه مصري فقط لا غير"),
        (0.01, "قرش واحد فقط لا غير"),
        (0.25, "خمسة وعشرون قرشاً فقط لا غير"),
        (1234.5, "ألف ومئتان وأربعة وثلاثون جنيه مصري وخمسون قرشاً فقط لا غير"),
    ],
)
def test_amount_in_words(amount, expected):
    assert amount_in_words(amount) == expected


# --------------------------------------------------------------------------- #
# 4) كشف الحساب: الأرقام واللغة
# --------------------------------------------------------------------------- #
def test_customer_statement_totals_agree_with_its_own_ledger(api, customer):
    """الكشف يُثبت نفسه: المفوتر − المحصّل = المستحق، ومجموع الأعمار = المستحق."""
    h = _auth(api)
    i1 = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 1000.0, "unit_price": 25.0}],
    }).json()
    api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-11-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 500.0, "unit_price": 25.0}],
    })
    api.post(f"/api/sales-invoices/{i1['id']}/payments", headers=h,
             json={"amount": 5000.0, "paid_at": "2026-09-15"})

    html = api.get(f"/api/documents/customer-statement/{customer['customer_id']}", headers=h).text
    kv = _kv(html)

    def num(text: str) -> float:
        return float(re.sub(r"[^\d.\-]", "", text) or 0)

    invoiced = num(kv["إجمالي المفوتر"])
    collected = num(kv["المحصّل"])
    outstanding = num(kv["الرصيد المستحق"])
    assert invoiced == pytest.approx(28_500.0 + 14_250.0, abs=0.01)
    assert collected == pytest.approx(5_000.0, abs=0.01)
    assert outstanding == pytest.approx(invoiced - collected, abs=0.01)

    aging_total = sum(
        num(kv[k]) for k in ("غير مستحق", "1–30 يوم", "31–60 يوم", "61–90 يوم", "أكثر من 90")
    )
    assert aging_total == pytest.approx(outstanding, abs=0.01), (
        f"مجموع الأعمار {aging_total:,.2f} ≠ المستحق {outstanding:,.2f}"
    )


def test_customer_statement_prints_arabic_invoice_status(api, customer):
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-09-01",
        "payment_terms": "CREDIT", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()
    api.post(f"/api/sales-invoices/{inv['id']}/payments", headers=h, json={"amount": 5000.0})

    html = api.get(f"/api/documents/customer-statement/{customer['customer_id']}", headers=h).text
    heads, rows = _table(html, 1)  # جدول فواتير المبيعات
    assert "الحالة" in heads
    statuses = {r[-1] for r in rows}
    assert "PARTIAL" not in statuses, f"حالة إنجليزية على الورقة: {statuses}"
    assert "مسدَّدة جزئياً" in statuses


# --------------------------------------------------------------------------- #
# 5) الأصناف بالعدد
# --------------------------------------------------------------------------- #
def test_sale_line_keeps_its_own_unit(api, customer):
    """12 قطعة فلتر كانت تُطبع تحت عنوان «الكمية (كجم)» — خطأ وحدة على فاتورة العميل."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-10-01",
        "payment_terms": "CASH", "tax_rate": 14.0,
        "items": [
            {"description": "فلتر زيت", "unit": "PIECE", "qty_kg": 12.0, "unit_price": 150.0},
            {"description": "زيت هيدروليك", "unit": "LITER", "qty_kg": 20.0, "unit_price": 85.0},
        ],
    })
    assert inv.status_code == 200, inv.text

    heads, rows = _table(api.get(f"/api/documents/sales-invoice/{inv.json()['id']}", headers=h).text)
    qty_head = [h for h in heads if h.startswith("الكمية")][0]
    assert "كجم" not in qty_head, f"عنوان الكمية ما زال كجماً: {qty_head}"
    assert "قطعة" in qty_head and "لتر" in qty_head
    assert len(rows) == 2

    s = db_engine.SessionLocal()
    units = [r[0] for r in s.execute(text("select unit from sales_invoice_items order by id"))]
    s.close()
    assert units == ["PIECE", "LITER"], f"الوحدات المحفوظة: {units}"


def test_kilogram_lines_keep_the_kilogram_heading(api, customer):
    """لا نكسر العرض القديم: سطور الكيلو تبقى تحت «الكمية (كجم)»."""
    h = _auth(api)
    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": customer["customer_id"], "invoice_date": "2026-10-01",
        "payment_terms": "CASH", "tax_rate": 14.0,
        "items": [{"finished_product_id": customer["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()

    heads, _ = _table(api.get(f"/api/documents/sales-invoice/{inv['id']}", headers=h).text)
    assert "الكمية (كجم)" in heads


def test_existing_database_gets_the_unit_column(api):
    """الترحيل 32 يضيف العمود لقاعدة قائمة، والافتراضي KG لكل سطر قديم."""
    s = db_engine.SessionLocal()
    ver = s.execute(text("select max(version) from schema_migrations")).scalar()
    cols = {r[1] for r in s.execute(text("pragma table_info(sales_invoice_items)"))}
    s.close()
    assert ver >= 32, f"أعلى ترحيل {ver} — يجب ≥ 32"
    assert "unit" in cols, "عمود الوحدة غير مضاف"
