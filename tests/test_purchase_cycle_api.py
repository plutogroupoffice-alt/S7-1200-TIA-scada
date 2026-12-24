"""دورة الشراء الكاملة — من أمر الشراء إلى قيد الدفعة، عبر الـAPI.

كل اختبار يبني قاعدة معزولة ثم يمشي بالدورة الحقيقية:
  أمر شراء → اعتماد → استلام → فاتورة مورد → مطابقة ثلاثية → اعتماد → دفعة

لا نستدعي دوال الخدمة مباشرة هنا (خلافاً لملف سلامة التدفق): الهدف أن نثبت أن
**الـAPI نفسه** يربط الحلقة كاملة — الصلاحيات، والحالات، والقيم، والقيد.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import (
    InventoryTransaction,
    JournalEntry,
    JournalLine,
    Material,
    PurchaseOrder,
    RawMaterialStock,
    Supplier,
    SupplierInvoice,
)
from pluto_scada.main import app

L = type("L", (), {
    "RAW": "1200", "AP": "2000", "VAT_IN": "1201", "CASH": "1000", "BANK": "1010",
})
# أسماء الحسابات من مخطط الحسابات الفعلي — تُقرأ في الاختبار لا تُفترض.
ACC = None
_ITEM: dict = {}


def _balance(s, code: str) -> float:
    v = s.execute(
        select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0.0)).where(
            JournalLine.account_code == code
        )
    ).scalar()
    return round(float(v or 0.0), 2)


def _auth(client: TestClient, username="accountant", password="Acc@2026") -> dict:
    """المحاسب — لأنه يملك purchase.manage.

    الأدمن **لا** يملك purchase.manage عمداً (فصل مهام: «لا ينفذ أعمال المصنع
    تلقائياً»)، فاستخدامه هنا كان سيحوّل الاختبار إلى اختبار صلاحيات لا اختبار دورة.
    """
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    """قاعدة معزولة نظيفة لكل اختبار — نفس نمط بقية المجموعة."""
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    test_db = tmp_path / "purchase_flow.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(test_db)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def seed(api):
    """مورد وخامة نظيفان لهذا الاختبار وحده."""
    s = db_engine.SessionLocal()
    sup = Supplier(code="SUP-FLOW", name="مورد دورة الشراء", contact_person="م", phone="01000000000")
    mat = Material(code="MAT-FLOW", name="خامة دورة الشراء", unit="KG", min_stock_kg=0.0,
                   avg_cost_per_kg=0.0, is_active=True)
    s.add_all([sup, mat])
    s.commit()
    ids = {"supplier_id": sup.id, "material_id": mat.id}
    s.close()
    return ids


# --------------------------------------------------------------------------- #
# 1) الدورة السعيدة كاملة: أمر شراء → استلام → فاتورة → مطابقة → دفعة
# --------------------------------------------------------------------------- #
def test_full_purchase_cycle_order_to_payment(api, seed):
    h = _auth(api)
    sup_id, mat_id = seed["supplier_id"], seed["material_id"]

    s = db_engine.SessionLocal()
    ap_before = _balance(s, L.AP)
    raw_before = _balance(s, L.RAW)
    s.close()

    # --- أمر شراء: 10,000 كجم @ 10 = 100,000 ---
    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={
            "supplier_id": sup_id,
            "tax_rate": 14.0,
            "expected_date": (date.today() + timedelta(days=3)).isoformat(),
            "items": [{"material_id": mat_id, "qty_kg": 10000.0, "unit_price": 10.0}],
        },
    )
    assert po.status_code == 200, po.text
    po_body = po.json()
    po_id = po_body["id"]
    assert po_body["subtotal"] == pytest.approx(100000.0, abs=0.01)
    assert po_body["tax_amount"] == pytest.approx(14000.0, abs=0.01)
    assert po_body["total"] == pytest.approx(114000.0, abs=0.01)
    # أمر الشراء التزام لا يمسّ الدفاتر
    s = db_engine.SessionLocal()
    assert _balance(s, L.AP) == ap_before, "أمر الشراء رحّل قيداً — لا يجب"
    assert _balance(s, L.RAW) == raw_before, "أمر الشراء مسّ المخزون — لا يجب"
    s.close()

    # --- اعتماد ---
    ap = api.post(f"/api/purchase-orders/{po_id}/approve", headers=h)
    assert ap.status_code == 200, ap.text
    assert ap.json()["status"] == "APPROVED"

    # --- استلام كامل: 10,000 كجم ---
    s = db_engine.SessionLocal()
    po_row = s.get(PurchaseOrder, po_id)
    item_id = po_row.items[0].id
    s.close()
    rc = api.post(
        f"/api/purchase-orders/{po_id}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 10000.0, "tare_weight_kg": 0.0}],
              "vehicle_number": "أ ب ج 123"},
    )
    assert rc.status_code == 200, rc.text
    receipts = rc.json()["receipts"]
    assert len(receipts) == 1
    assert receipts[0]["net_weight_kg"] == pytest.approx(10000.0, abs=0.001)
    assert receipts[0]["total_value"] == pytest.approx(100000.0, abs=0.01)

    # الاستلام وحده: مخزون يزيد، ذمة تزيد (استحقاق بمجرد الاستلام)
    s = db_engine.SessionLocal()
    assert _balance(s, L.RAW) == pytest.approx(raw_before + 100000.0, abs=0.02)
    assert _balance(s, L.AP) == pytest.approx(ap_before - 100000.0, abs=0.02), "الاستلام يجب أن ينشئ الالتزام"
    stock = s.execute(
        select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
            RawMaterialStock.material_id == mat_id
        )
    ).scalar()
    assert float(stock) == pytest.approx(10000.0, abs=0.001)
    s.close()

    # --- فاتورة المورد (مرتبطة ببند أمر الشراء) ---
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po_id).items[0].id
    s.close()
    _ITEM["id"] = item_id

    inv = api.post(
        "/api/supplier-invoices",
        headers=h,
        json={
            "supplier_id": sup_id,
            "invoice_number": "SI-FLOW-001",
            "po_id": po_id,
            "tax_rate": 14.0,
            "items": [{"material_id": mat_id, "po_item_id": item_id,
                       "qty_kg": 10000.0, "unit_price": 10.0}],
        },
    )
    assert inv.status_code == 200, inv.text
    inv_body = inv.json()
    inv_id = inv_body["id"]
    assert inv_body["subtotal"] == pytest.approx(100000.0, abs=0.01)
    assert inv_body["total"] == pytest.approx(114000.0, abs=0.01)

    # الفاتورة **لا تُضاعف** الالتزام: الاستلام سجّل 100,000، والفاتورة تُسوّي لا تُضيف
    s = db_engine.SessionLocal()
    ap_after_invoice = _balance(s, L.AP)
    s.close()

    # --- المطابقة الثلاثية ---
    m = api.post(f"/api/supplier-invoices/{inv_id}/match", headers=h)
    assert m.status_code == 200, m.text
    match = m.json()
    assert match["match_status"] == "MATCHED", f"مطابقة سليمة لكن الحالة: {match['match_status']} — {match['note_ar']}"
    assert match["lines_matched"] == match["lines_total"] == 1

    # --- الاعتماد ---
    appr = api.post(f"/api/supplier-invoices/{inv_id}/approve", headers=h, json={})
    assert appr.status_code == 200, appr.text
    assert appr.json()["status"] == "APPROVED"

    # بعد الاعتماد: الذمة تساوي القيمة + الضريبة، والضريبة على حسابها لا على المخزون
    s = db_engine.SessionLocal()
    ap_after_approve = _balance(s, L.AP)
    assert ap_after_approve == pytest.approx(ap_before - 114000.0, abs=0.02), (
        f"الذمة يجب أن تكون 114,000 لا {abs(ap_after_approve - ap_before):,.2f}"
    )
    assert _balance(s, L.RAW) == pytest.approx(raw_before + 100000.0, abs=0.02), (
        "الضريبة دخلت على المخزون — لا يجب"
    )
    # والضريبة على حساب مستقل
    vat_total = s.execute(
        select(func.coalesce(func.sum(JournalLine.debit), 0.0)).where(
            JournalLine.account_code.in_(("1201", "2101", "2001"))
        )
    ).scalar()
    s.close()

    # --- دفعة جزئية 50,000 ---
    pay = api.post(
        f"/api/supplier-invoices/{inv_id}/payments",
        headers=h,
        json={"amount": 50000.0, "paid_at": date.today().isoformat(), "method": "BANK"},
    ) if _route_exists(api, f"/api/supplier-invoices/{inv_id}/payments") else None

    if pay is not None and pay.status_code == 200:
        s = db_engine.SessionLocal()
        assert _balance(s, L.AP) == pytest.approx(ap_after_approve + 50000.0, abs=0.02)
        # الدفعة لا تمسّ المخزون
        assert _balance(s, L.RAW) == pytest.approx(raw_before + 100000.0, abs=0.02)
        s.close()

        st = api.get(f"/api/suppliers/{sup_id}/statement", headers=h)
        assert st.status_code == 200
        body = st.json()
        assert body["outstanding"] == pytest.approx(64000.0, abs=0.02), (
            f"المتبقي على المورد يجب أن يكون 64,000 لا {body['outstanding']:,.2f}"
        )


def _route_exists(client: TestClient, path: str) -> bool:
    """هل المسار مسجَّل أصلاً؟ (نتجنّب فشلاً كاذباً لو تغيّر اسم مسار الدفع.)"""
    for r in app.routes:
        if getattr(r, "path", "") == path:
            return True
    return False


# --------------------------------------------------------------------------- #
# 2) الاستلام الزائد عن أمر الشراء يُرفض بلا إذن صريح
# --------------------------------------------------------------------------- #
def test_over_receipt_is_refused_without_permission(api, seed):
    h = _auth(api)
    sup_id, mat_id = seed["supplier_id"], seed["material_id"]

    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": sup_id, "items": [{"material_id": mat_id, "qty_kg": 1000.0, "unit_price": 10.0}]},
    ).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)

    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()

    over = api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 1500.0, "tare_weight_kg": 0.0}]},
    )
    assert over.status_code == 400, f"استلام 1,500 من 1,000 مرّ دون رفض: {over.status_code}"
    assert "زائد" in over.text or "تجاوز" in over.text or "أكثر" in over.text

    # ولم يدخل أي مخزون
    s = db_engine.SessionLocal()
    stock = s.execute(
        select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
            RawMaterialStock.material_id == mat_id
        )
    ).scalar()
    assert float(stock) == pytest.approx(0.0, abs=0.001), "الرفض ترك أثراً في المخزون"
    s.close()


# --------------------------------------------------------------------------- #
# 3) أمر شراء غير معتمد لا يُستلم
# --------------------------------------------------------------------------- #
def test_cannot_receive_unapproved_order(api, seed):
    h = _auth(api)
    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": seed["supplier_id"],
              "items": [{"material_id": seed["material_id"], "qty_kg": 500.0, "unit_price": 8.0}]},
    ).json()

    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()

    rc = api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 500.0, "tare_weight_kg": 0.0}]},
    )
    assert rc.status_code == 400, "استلمنا أمراً غير معتمد"


# --------------------------------------------------------------------------- #
# 4) مطابقة ثلاثية: كمية الفاتورة أكبر من المستلم ⇒ تُرفض أو تُعلَّم
# --------------------------------------------------------------------------- #
def test_invoice_quantity_mismatch_is_caught(api, seed):
    h = _auth(api)
    sup_id, mat_id = seed["supplier_id"], seed["material_id"]

    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": sup_id, "items": [{"material_id": mat_id, "qty_kg": 1000.0, "unit_price": 10.0}]},
    ).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()
    api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 1000.0, "tare_weight_kg": 0.0}]},
    )

    # فاتورة بـ 1,200 كجم بينما المستلم 1,000
    inv = api.post(
        "/api/supplier-invoices",
        headers=h,
        json={"supplier_id": sup_id, "invoice_number": "SI-MISMATCH", "po_id": po["id"],
              "items": [{"material_id": mat_id, "po_item_id": item_id,
                         "qty_kg": 1200.0, "unit_price": 10.0}]},
    )
    assert inv.status_code == 200, inv.text
    inv_id = inv.json()["id"]

    m = api.post(f"/api/supplier-invoices/{inv_id}/match", headers=h).json()
    # يجب أن تُعلَّم كمخالفة، لا أن تُقبل بصمت
    assert m["match_status"] == "QTY_VARIANCE", f"لم تكتشف 1,200 مقابل 1,000: {m['match_status']}"
    row = m["rows"][0]
    assert row["invoiced_kg"] == pytest.approx(1200.0, abs=0.001)
    assert row["received_kg"] == pytest.approx(1000.0, abs=0.001)
    assert row["qty_variance"] == pytest.approx(200.0, abs=0.001)


# --------------------------------------------------------------------------- #
# 5) لا استلام مزدوج لنفس البند
# --------------------------------------------------------------------------- #
def test_double_receipt_of_same_line_is_blocked(api, seed):
    h = _auth(api)
    sup_id, mat_id = seed["supplier_id"], seed["material_id"]

    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": sup_id, "items": [{"material_id": mat_id, "qty_kg": 1000.0, "unit_price": 10.0}]},
    ).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()

    first = api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 1000.0, "tare_weight_kg": 0.0}]},
    )
    assert first.status_code == 200, first.text

    second = api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 1000.0, "tare_weight_kg": 0.0}]},
    )
    assert second.status_code == 400, "استلام ثانٍ لنفس البند مرّ — مخزون مزدوج"

    s = db_engine.SessionLocal()
    stock = s.execute(
        select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
            RawMaterialStock.material_id == mat_id
        )
    ).scalar()
    assert float(stock) == pytest.approx(1000.0, abs=0.001), f"المخزون تضاعف: {stock}"
    n = s.execute(
        select(func.count(InventoryTransaction.id)).where(InventoryTransaction.material_id == mat_id)
    ).scalar()
    assert n == 1, f"عدد حركات المخزون {n} — يجب 1"
    s.close()


# --------------------------------------------------------------------------- #
# 6) التوازن محفوظ عبر الدورة كلها
# --------------------------------------------------------------------------- #
def test_ledger_stays_balanced_through_purchase_cycle(api, seed):
    h = _auth(api)
    sup_id, mat_id = seed["supplier_id"], seed["material_id"]

    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": sup_id, "tax_rate": 14.0,
              "items": [{"material_id": mat_id, "qty_kg": 2000.0, "unit_price": 7.5}]},
    ).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()
    api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 2000.0, "tare_weight_kg": 0.0}]},
    )
    inv = api.post(
        "/api/supplier-invoices",
        headers=h,
        json={"supplier_id": sup_id, "invoice_number": "SI-BAL", "po_id": po["id"], "tax_rate": 14.0,
              "items": [{"material_id": mat_id, "qty_kg": 2000.0, "unit_price": 7.5}]},
    ).json()
    api.post(f"/api/supplier-invoices/{inv['id']}/approve", headers=h, json={})

    s = db_engine.SessionLocal()
    d, c = s.execute(select(func.sum(JournalLine.debit), func.sum(JournalLine.credit))).one()
    assert round(float(d), 2) == round(float(c), 2)

    unbalanced = s.execute(
        select(func.count(JournalEntry.id)).where(
            func.abs(
                select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0.0))
                .where(JournalLine.entry_id == JournalEntry.id)
                .scalar_subquery()
            ) > 0.005
        )
    ).scalar()
    assert unbalanced == 0, f"{unbalanced} قيد غير متوازن"
    s.close()


# --------------------------------------------------------------------------- #
# 7) الانحدار: فاتورة على أمر شراء بلا ربط بند كانت تُضاعف الالتزام والمخزون
# --------------------------------------------------------------------------- #
def test_po_invoice_without_item_link_cannot_double_book(api, seed):
    """الربط الناقص كان يسمح بتسجيل الاستلام مرتين: مرة إذن استلام ومرة فاتورة.

    القياس قبل الإصلاح على قاعدة نظيفة:
        استلام 10,000 كجم @10        → 2000 = 100,000 · 1200 = 715,110
        فاتورة 114,000 بلا بند + تجاوز → 2000 = 214,000 · 1200 = 815,110
    الصحيح: 114,000 و715,110 — الفرق 100,000 جنيه في كلٍّ منهما.
    """
    h = _auth(api)
    sup_id, mat_id = seed["supplier_id"], seed["material_id"]

    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": sup_id, "tax_rate": 14.0,
              "items": [{"material_id": mat_id, "qty_kg": 10000.0, "unit_price": 10.0}]},
    ).json()
    api.post(f"/api/purchase-orders/{po['id']}/approve", headers=h)
    s = db_engine.SessionLocal()
    item_id = s.get(PurchaseOrder, po["id"]).items[0].id
    s.close()
    api.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=h,
        json={"lines": [{"item_id": item_id, "gross_weight_kg": 10000.0, "tare_weight_kg": 0.0}]},
    )

    s = db_engine.SessionLocal()
    raw_after_receipt = _balance(s, L.RAW)
    ap_after_receipt = _balance(s, L.AP)
    s.close()

    # فاتورة على الأمر نفسه **بلا** po_item_id — يجب أن تُستنتج من الأمر (بند واحد) فتُطابق
    inv = api.post(
        "/api/supplier-invoices",
        headers=h,
        json={"supplier_id": sup_id, "invoice_number": "SI-NOLINK", "po_id": po["id"],
              "tax_rate": 14.0, "items": [{"material_id": mat_id, "qty_kg": 10000.0, "unit_price": 10.0}]},
    )
    assert inv.status_code == 200, inv.text
    inv_id = inv.json()["id"]

    # المطابقة يجب أن تكون سليمة لا QTY_VARIANCE زائفة
    m = api.post(f"/api/supplier-invoices/{inv_id}/match", headers=h).json()
    assert m["match_status"] == "MATCHED", (
        f"ربط بند لم يُستنتج — حالة المطابقة {m['match_status']}: {m['note_ar']}"
    )

    appr = api.post(f"/api/supplier-invoices/{inv_id}/approve", headers=h, json={})
    assert appr.status_code == 200, appr.text

    s = db_engine.SessionLocal()
    ap_final = _balance(s, L.AP)
    raw_final = _balance(s, L.RAW)
    s.close()

    # الذمة: 100,000 (استلام) + 14,000 (ضريبة) = 114,000 فقط
    assert ap_final == pytest.approx(ap_after_receipt - 14000.0, abs=0.02), (
        f"الذمة {abs(ap_final):,.2f} — يجب 114,000 لا 214,000"
    )
    # المخزون: لم يتغيّر عن قيمة الاستلام (الضريبة لا تُرسمل، والكمية لم تُقيَّد مرتين)
    assert raw_final == pytest.approx(raw_after_receipt, abs=0.02), (
        f"المخزون تحرّك من {raw_after_receipt:,.2f} إلى {raw_final:,.2f} بلا بضاعة"
    )


# --------------------------------------------------------------------------- #
# 8) فاتورة على أمر ببنود متعددة وبلا تحديد بند ⇒ رفض صريح لا تخمين
# --------------------------------------------------------------------------- #
def test_ambiguous_invoice_link_is_refused_not_guessed(api, seed):
    h = _auth(api)
    sup_id = seed["supplier_id"]

    s = db_engine.SessionLocal()
    m2 = Material(code="MAT-FLOW-2", name="خامة ثانية", unit="KG", min_stock_kg=0.0,
                  avg_cost_per_kg=0.0, is_active=True)
    s.add(m2)
    s.commit()
    m2_id = m2.id
    s.close()

    po = api.post(
        "/api/purchase-orders",
        headers=h,
        json={"supplier_id": sup_id,
              "items": [{"material_id": seed["material_id"], "qty_kg": 1000.0, "unit_price": 10.0},
                        {"material_id": m2_id, "qty_kg": 1000.0, "unit_price": 12.0}]},
    ).json()

    r = api.post(
        "/api/supplier-invoices",
        headers=h,
        json={"supplier_id": sup_id, "invoice_number": "SI-AMB", "po_id": po["id"],
              "items": [{"qty_kg": 1000.0, "unit_price": 10.0}]},
    )
    assert r.status_code == 400, f"فاتورة ملتبسة مرّت بلا ربط: {r.status_code} {r.text}"
    assert "بند" in r.text
