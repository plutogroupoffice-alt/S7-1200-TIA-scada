"""سند الصرف للمورد · وحدات سطر المرتجع.

إكمال تغطية المستندات التي تُوقَّع: سند الصرف يُوقّعه المستلم بخط يده،
وسطر المرتجع يجب أن يحمل وحدة السطر الأصلي لا «كجم» مفترضة.
"""

from __future__ import annotations

import re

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


def _headers(html: str, index: int = 0) -> list[str]:
    t = re.findall(r"<table>.*?</table>", html, re.S)[index]
    return [re.sub("<.*?>", "", h).strip() for h in re.findall(r"<th>(.*?)</th>", t)]


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "sup_flow.sqlite3"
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


def _received_order(api, h) -> tuple[int, float]:
    """مورد + خامة + أمر شراء مستلم بالكامل. يعيد (supplier_id, صافي القيمة)."""
    s = db_engine.SessionLocal()
    sup = Supplier(code="S-SP", name="مورد الحبوب", phone="0111", contact_person="أحمد")
    mat = Material(code="M-SP", name="ذرة مورد الصرف", unit="KG", min_stock_kg=0.0,
                   avg_cost_per_kg=10.0, is_active=True)
    s.add_all([sup, mat])
    s.commit()
    sup_id, mat_id = sup.id, mat.id
    s.close()

    po = api.post("/api/purchase-orders", headers=h, json={
        "supplier_id": sup_id, "tax_rate": 14.0,
        "items": [{"material_id": mat_id, "qty_kg": 10000.0, "unit_price": 10.0}],
    }).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()
    api.post(f"/api/purchase-orders/{po['id']}/receive", headers=h, json={
        "lines": [{"item_id": item_id, "gross_weight_kg": 10000.0, "tare_weight_kg": 0.0}],
    })
    return sup_id, 100_000.0


# --------------------------------------------------------------------------- #
# 1) تاريخ الصرف
# --------------------------------------------------------------------------- #
def test_supplier_payment_respects_the_payment_date(api):
    """`paid_at` لم يكن موجوداً في الطلب أصلاً: كل سند صرف يأخذ لحظة الإدخال."""
    h = _auth(api)
    sup_id, _ = _received_order(api, h)

    pay = api.post("/api/supplier-payments", headers=h, json={
        "supplier_id": sup_id, "amount": 40000.0, "method": "CHEQUE",
        "reference": "CHQ-77", "paid_at": "2026-09-15",
    })
    assert pay.status_code == 200, pay.text

    s = db_engine.SessionLocal()
    paid_at = s.execute(text("select paid_at from supplier_payments")).scalar()
    entry_day = s.execute(
        text("select entry_date from journal_entries where source_type='SUPPLIER_PAYMENT'")
    ).scalar()
    s.close()
    assert str(paid_at).startswith("2026-09-15"), f"تاريخ السند {paid_at}"
    assert str(entry_day) == "2026-09-15", f"القيد في {entry_day}"


def test_invalid_supplier_payment_date_is_refused(api):
    h = _auth(api)
    sup_id, _ = _received_order(api, h)
    bad = api.post("/api/supplier-payments", headers=h, json={
        "supplier_id": sup_id, "amount": 1000.0, "paid_at": "2026/09/15",
    })
    assert bad.status_code == 400
    assert "تاريخ الصرف" in bad.text


# --------------------------------------------------------------------------- #
# 2) سند الصرف: تفقيط + هوية + رصيد
# --------------------------------------------------------------------------- #
def test_supplier_receipt_prints_words_identity_and_balance(api):
    h = _auth(api)
    sup_id, received = _received_order(api, h)
    pay = api.post("/api/supplier-payments", headers=h, json={
        "supplier_id": sup_id, "amount": 40000.0, "method": "CHEQUE",
        "reference": "CHQ-77", "paid_at": "2026-09-15",
    }).json()

    kv = _kv(api.get(f"/api/documents/supplier-payment/{pay['id']}", headers=h).text)
    assert kv["المبلغ كتابةً"] == "أربعون ألف جنيه مصري فقط لا غير"
    assert kv["المبلغ"] == "40,000.00"
    assert kv["المورد"] == "مورد الحبوب"
    assert kv["مسؤول التواصل"] == "أحمد"
    assert kv["التاريخ"] == "2026-09-15"

    # موقف الحساب يُثبت نفسه: المستحق − المسدَّد = القائم
    assert float(kv["إجمالي المستحق للمورد"].replace(",", "")) == pytest.approx(received, abs=0.01)
    assert float(kv["إجمالي المسدَّد"].replace(",", "")) == pytest.approx(40_000.0, abs=0.01)
    assert float(kv["الرصيد القائم"].replace(",", "")) == pytest.approx(60_000.0, abs=0.01)


# --------------------------------------------------------------------------- #
# 3) المرتجع يحمل وحدة السطر الأصلي
# --------------------------------------------------------------------------- #
@pytest.fixture()
def sold_by_piece(api):
    h = _auth(api)
    s = db_engine.SessionLocal()
    cu = Customer(code="C-RT", name="عميل مرتجع", phone="0100")
    r = Recipe(code="R-RT", name="تركيبة", status="APPROVED", default_batch_size_kg=1000)
    s.add_all([cu, r])
    s.flush()
    fp = FinishedProduct(product_code="FP-RT", recipe_id=r.id, quantity_kg=5000.0,
                         cost_total=65000.0, unit_cost_per_kg=13.0, production_date="2026-01-05",
                         sales_status="AVAILABLE", is_simulated=False)
    s.add(fp)
    s.flush()
    cid, fid = cu.id, fp.id
    s.commit()
    s.close()

    inv = api.post("/api/sales-invoices", headers=h, json={
        "customer_id": cid, "invoice_date": "2026-10-01", "payment_terms": "CASH",
        "tax_rate": 14.0,
        "items": [{"finished_product_id": fid, "description": "فلتر زيت",
                   "unit": "PIECE", "qty_kg": 20.0, "unit_price": 150.0}],
    }).json()
    return {"h": h, "customer_id": cid, "fp_id": fid, "invoice": inv}


def test_sales_return_line_inherits_the_invoice_unit(api, sold_by_piece):
    """مرتجع 5 قطع فلتر كان يُطبع ويُخزَّن «5 كجم»."""
    d = sold_by_piece
    ret = api.post("/api/sales-returns", headers=d["h"], json={
        "invoice_id": d["invoice"]["id"], "customer_id": d["customer_id"],
        "return_date": "2026-10-05", "reason": "تالف", "restock": True,
        "items": [{"finished_product_id": d["fp_id"], "description": "فلتر زيت",
                   "qty_kg": 5.0, "unit_price": 150.0}],
    })
    assert ret.status_code == 200, ret.text
    return_id = ret.json()["id"]

    s = db_engine.SessionLocal()
    unit = s.execute(text("select unit from sales_return_items")).scalar()
    s.close()
    assert unit == "PIECE", f"وحدة سطر المرتجع {unit} — يجب PIECE"

    html = api.get(f"/api/documents/sales-return/{return_id}", headers=d["h"]).text
    kv = _kv(html)
    assert any("قطعة" in k for k in kv), f"عنوان الكمية ما زال: {[k for k in kv if 'الكمية' in k]}"
    heads = _headers(html)
    assert "الكمية (قطعة)" in heads, heads


def test_kilogram_return_keeps_the_kilogram_heading(api, sold_by_piece):
    """لا نكسر السلوك القديم: مرتجع بالكيلو يبقى «الكمية (كجم)»."""
    d = sold_by_piece
    # فاتورة كيلو منفصلة على نفس المنتج
    inv = api.post("/api/sales-invoices", headers=d["h"], json={
        "customer_id": d["customer_id"], "invoice_date": "2026-10-02",
        "payment_terms": "CASH", "tax_rate": 14.0,
        "items": [{"finished_product_id": d["fp_id"], "qty_kg": 400.0, "unit_price": 25.0}],
    }).json()
    ret = api.post("/api/sales-returns", headers=d["h"], json={
        "invoice_id": inv["id"], "customer_id": d["customer_id"],
        "return_date": "2026-10-06", "reason": "جودة", "restock": True,
        "items": [{"finished_product_id": d["fp_id"], "description": "منتج تام",
                   "qty_kg": 50.0, "unit_price": 25.0}],
    }).json()

    html = api.get(f"/api/documents/sales-return/{ret['id']}", headers=d["h"]).text
    assert "الكمية (كجم)" in _headers(html)


def test_return_unit_migration_is_registered(api):
    s = db_engine.SessionLocal()
    ver = s.execute(text("select max(version) from schema_migrations")).scalar()
    cols = {r[1] for r in s.execute(text("pragma table_info(sales_return_items)"))}
    s.close()
    assert ver >= 32
    assert "unit" in cols, "عمود الوحدة غير مضاف إلى سطور المرتجع"
