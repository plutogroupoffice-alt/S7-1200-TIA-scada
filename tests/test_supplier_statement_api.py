"""كشف حساب المورد — هل تُوفَّق الورقة نفسها؟

الحالات الثلاث التي وُجدت مكسورة:
1. الاستلام على أمر شراء لم يكن يقبل تاريخاً: كل إذن يأخذ لحظة الإدخال.
2. الورقة تعرض أربعة أرقام لا يُوفَّق بينها: القارئ يحسب (استلامات − مدفوع)
   ويجد رقماً آخر مكتوباً، لأن ضريبة المدخلات دين على المورد وغير معروضة.
3. لا قسم أعمار للمستحق، خلافاً لكشف العميل.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import Material, PurchaseOrder, Supplier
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


def _tables(html: str):
    out = []
    for t in re.findall(r"<table>.*?</table>", html, re.S):
        heads = [re.sub("<.*?>", "", h).strip() for h in re.findall(r"<th>(.*?)</th>", t)]
        rows = []
        for row in re.findall(r"<tr>(.*?)</tr>", t.split("</thead>", 1)[-1], re.S):
            cells = [re.sub("<.*?>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if cells:
                rows.append(cells)
        out.append((heads, rows))
    return out


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "sup_stmt.sqlite3"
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


def _supplier(api) -> tuple[dict, int, int]:
    """مورد وخامة معرَّفان لهذا الاختبار."""
    h = _auth(api)
    s = db_engine.SessionLocal()
    sup = Supplier(code="S-ST", name="مورد الكشف", phone="0111", contact_person="أحمد")
    mat = Material(code="M-ST", name="ذرة كشف المورد", unit="KG", min_stock_kg=0.0,
                   avg_cost_per_kg=10.0, is_active=True)
    s.add_all([sup, mat])
    s.commit()
    sid, mid = sup.id, mat.id
    s.close()
    return h, sid, mid


def _receive(api, h, supplier_id: int, material_id: int, *, kg: float, price: float,
             day: str | None = None) -> dict:
    po = api.post("/api/purchase-orders", headers=h, json={
        "supplier_id": supplier_id,
        "items": [{"material_id": material_id, "qty_kg": kg, "unit_price": price}],
    }).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()
    body = {"lines": [{"item_id": item_id, "gross_weight_kg": kg, "tare_weight_kg": 0.0}]}
    if day:
        body["received_at"] = day
    rc = api.post(f"/api/purchase-orders/{po['id']}/receive", headers=h, json=body)
    assert rc.status_code == 200, rc.text
    return {"po": po, "item_id": item_id, "receipt_id": rc.json()["receipts"][0]["id"]}


# --------------------------------------------------------------------------- #
# 1) تاريخ الاستلام على أمر الشراء
# --------------------------------------------------------------------------- #
def test_po_receipt_accepts_the_arrival_date(api):
    """إذن الاستلام على أمر شراء كان يأخذ لحظة الإدخال دائماً.

    الأثر: شحنة وصلت 2026-09-15 تُقيَّد في ديسمبر — تقرير سبتمبر يقول «لا
    استلامات»، والمخزون يمتد شهراً بلا رصيد مقابل.
    """
    h, sid, mid = _supplier(api)
    _receive(api, h, sid, mid, kg=10000.0, price=10.0, day="2026-09-15")

    s = db_engine.SessionLocal()
    received_at = s.execute(text("select received_at from raw_material_receipts")).scalar()
    entry_day = s.execute(
        text("select entry_date from journal_entries where source_type='GOODS_RECEIPT'")
    ).scalar()
    s.close()
    assert str(received_at).startswith("2026-09-15"), f"تاريخ الإذن {received_at}"
    assert str(entry_day) == "2026-09-15", f"قيد الاستلام في {entry_day}"


def test_po_receipt_rejects_a_bad_date(api):
    """تاريخ غير صالح يُرفض — لا يُقبل بصمت ولا يتحول إلى «الآن»."""
    h, sid, mid = _supplier(api)
    po = api.post("/api/purchase-orders", headers=h, json={
        "supplier_id": sid,
        "items": [{"material_id": mid, "qty_kg": 1000.0, "unit_price": 10.0}],
    }).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()

    bad = api.post(f"/api/purchase-orders/{po['id']}/receive", headers=h, json={
        "lines": [{"item_id": item_id, "gross_weight_kg": 1000.0}],
        "received_at": "15-09-2026",
    })
    assert bad.status_code == 400, bad.text
    assert "تاريخ" in bad.text


# --------------------------------------------------------------------------- #
# 2) الكشف يُوفَّق نفسه
# --------------------------------------------------------------------------- #
def test_supplier_statement_reconciles_with_vat(api):
    """استلام 150,000 + ضريبة 14,000 − مدفوع 40,000 = 124,000.

    قبل الإصلاح: الورقة تعرض 150,000 و40,000 و«مستحق 124,000» بلا سطر ضريبة —
    فالقارئ يحسب 110,000 ولا يجد تفسيراً للفرق على الورق.
    """
    h, sid, mid = _supplier(api)
    first = _receive(api, h, sid, mid, kg=10000.0, price=10.0, day="2026-09-15")
    _receive(api, h, sid, mid, kg=5000.0, price=10.0, day="2026-10-02")

    inv = api.post("/api/supplier-invoices", headers=h, json={
        "supplier_id": sid, "invoice_number": "SI-ST-1",
        "po_id": first["po"]["id"], "tax_rate": 14.0, "invoice_date": "2026-09-16",
        "items": [{"material_id": mid, "po_item_id": first["item_id"],
                   "qty_kg": 10000.0, "unit_price": 10.0}],
    }).json()
    api.post(f"/api/supplier-invoices/{inv['id']}/approve", headers=h, json={})

    pay = api.post("/api/supplier-payments", headers=h, json={
        "supplier_id": sid, "amount": 40000.0, "method": "BANK", "paid_at": "2026-09-20",
    })
    assert pay.status_code == 200, pay.text

    kv = _kv(api.get(f"/api/documents/supplier-statement/{sid}", headers=h).text)
    received = _num(kv["قيمة الاستلامات المعتمدة"])
    vat = _num(kv["ضريبة مدخلات على فواتير الموردين"])
    paid = _num(kv["إجمالي المدفوع"])
    outstanding = _num(kv["الرصيد المستحق للمورد"])

    assert received == pytest.approx(150_000.0, abs=0.01)
    assert vat == pytest.approx(14_000.0, abs=0.01)
    assert paid == pytest.approx(40_000.0, abs=0.01)
    assert outstanding == pytest.approx(received + vat - paid, abs=0.01), (
        f"الورقة لا تُوفَّق: {received:,.2f} + {vat:,.2f} − {paid:,.2f} ≠ {outstanding:,.2f}"
    )


def test_supplier_statement_aging_sums_to_outstanding(api):
    """مجموع سلال الأعمار = المستحق بالضبط (نفس شرط كشف العميل)."""
    h, sid, mid = _supplier(api)
    _receive(api, h, sid, mid, kg=10000.0, price=10.0, day="2026-09-15")
    _receive(api, h, sid, mid, kg=5000.0, price=10.0, day="2026-11-20")
    api.post("/api/supplier-payments", headers=h, json={
        "supplier_id": sid, "amount": 30000.0, "method": "BANK", "paid_at": "2026-10-01",
    })

    kv = _kv(api.get(f"/api/documents/supplier-statement/{sid}", headers=h).text)
    keys = ("غير مستحق", "1–30 يوم", "31–60 يوم", "61–90 يوم", "أكثر من 90")
    for k in keys:
        assert k in kv, f"سلة الأعمار «{k}» غائبة عن الكشف"
    total = sum(_num(kv[k]) for k in keys)
    assert total == pytest.approx(_num(kv["الرصيد المستحق للمورد"]), abs=0.01), (
        f"مجموع الأعمار {total:,.2f} ≠ المستحق {_num(kv['الرصيد المستحق للمورد']):,.2f}"
    )


# --------------------------------------------------------------------------- #
# 3) تواريخ المستندات على الورقة
# --------------------------------------------------------------------------- #
def test_supplier_statement_prints_document_dates(api):
    """أذون الاستلام تحمل تاريخ الوصول، لا تاريخ بناء الورقة."""
    h, sid, mid = _supplier(api)
    _receive(api, h, sid, mid, kg=10000.0, price=10.0, day="2026-09-15")
    _receive(api, h, sid, mid, kg=5000.0, price=10.0, day="2026-11-20")

    heads, rows = _tables(api.get(f"/api/documents/supplier-statement/{sid}", headers=h).text)[0]
    assert "التاريخ" in heads
    dates = [r[1] for r in rows]
    assert dates == ["2026-09-15", "2026-11-20"], f"تواريخ الأذون: {dates}"


# --------------------------------------------------------------------------- #
# 4) لا أكواد إنجليزية على الورقة
# --------------------------------------------------------------------------- #
def test_supplier_statement_prints_arabic_match_status(api):
    """`UNMATCHED` / `MATCHED` تُطبع بالعربية مثل بقية المستندات."""
    h, sid, mid = _supplier(api)
    first = _receive(api, h, sid, mid, kg=1000.0, price=10.0, day="2026-09-15")
    api.post("/api/supplier-invoices", headers=h, json={
        "supplier_id": sid, "invoice_number": "SI-ST-2",
        "po_id": first["po"]["id"], "tax_rate": 0.0, "invoice_date": "2026-09-16",
        "items": [{"material_id": mid, "po_item_id": first["item_id"],
                   "qty_kg": 1000.0, "unit_price": 10.0}],
    })

    html = api.get(f"/api/documents/supplier-statement/{sid}", headers=h).text
    _, inv_rows = _tables(html)[1]
    states = {c for r in inv_rows for c in r}
    assert not (states & {"UNMATCHED", "MATCHED", "PENDING", "APPROVED"}), (
        f"أكواد إنجليزية على الورقة: {states}"
    )
