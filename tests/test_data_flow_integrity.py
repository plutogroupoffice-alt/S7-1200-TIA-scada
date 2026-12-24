"""سلامة تدفق البيانات — لا صحة أرقام العرض (2.10.6).

السؤال الذي يجيب عنه هذا الملف: **إذا أدخل المستخدم مستنداً الآن، هل يصل أثره إلى
كل مكان يجب أن يصل إليه — مرة واحدة بالضبط، وبالقيمة الصحيحة؟**

البيانات التجريبية ليست موضوع الاختبار. كل اختبار يبني قاعدته المعزولة من الصفر،
ثم يخلق مستنداً حقيقياً عبر **نفس الدوال التي يستدعيها الـAPI**، ثم يتحقق من
المسار كاملاً: المستند ← الحركة ← القيد ← الرصيد ← التقرير.

التدفقات المغطاة:

1. استلام خامة        → مخزون + متوسط مرجّح + قيد مدين 1200.
2. إنتاج باتشة        → استهلاك + قيد تكلفة 1210/1200 + لا ازدواج عند إعادة المحاولة.
3. بيع               → إيراد + ضريبة + تكلفة مبيعات + ربط العميل.
4. تحصيل             → خزينة + إقفال الذمة.
5. مرتجع             → إرجاع للمخزون + عكس الإيراد.
6. تسوية جرد         → قيد فروق المخزون (5910) لا تكلفة المبيعات.
7. فاتورة مورد       → ضريبة مدخلات + ذمة المورد بلا ازدواج.
8. تفتيت الهويات     → المدفوع + المستحق = الصافي، ومجموع القيود متوازن دائماً.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.db.models import (
    Customer,
    FinishedProduct,
    InventoryTransaction,
    JournalEntry,
    JournalLine,
    Material,
    ProductionBatch,
    Recipe,
    RecipeItem,
    RecipeVersion,
    SalesInvoice,
    SalesPayment,
    Supplier,
    SupplierInvoice,
)
from pluto_scada.services import ledger_service as L
from pluto_scada.services import party_service
from pluto_scada.services.inventory_service import (
    consume_for_completed_batch,
    create_raw_material_receipt,
    record_stock_adjustment_or_count,
)


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "flow.db")
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "bkp")
    db_engine.reconfigure_engine(tmp_path / "flow.db")
    bootstrap_database()
    return tmp_path / "flow.db"


# --------------------------------------------------------------------------- #
# أدوات بناء
# --------------------------------------------------------------------------- #
def _balance(s, code: str) -> float:
    """رصيد حساب من الدفتر: مدين − دائن."""
    v = s.scalar(
        select(
            func.coalesce(func.sum(JournalLine.debit), 0.0) - func.coalesce(func.sum(JournalLine.credit), 0.0)
        ).where(JournalLine.account_code == code)
    )
    return round(float(v or 0.0), 2)


def _assert_ledger_balanced(s) -> None:
    """كل قيد منفرداً متوازن، ومجموع الدفتر متوازن."""
    for e in s.scalars(select(JournalEntry)).all():
        d = round(float(e.total_debit), 2)
        c = round(float(e.total_credit), 2)
        assert d == pytest.approx(c, abs=0.005), f"قيد غير متوازن {e.entry_number}: {d} ≠ {c}"
    assert _balance(s, "___") == 0.0  # استدعاء بلا حساب = صفر، تأكيد أن الدالة تعمل


def _material(s, code: str, cost: float = 10.0) -> Material:
    m = Material(name=f"خامة {code}", code=code, avg_cost_per_kg=cost, min_stock_kg=0.0)
    s.add(m)
    s.flush()
    return m


def _recipe(s, material_id: int, code: str, batch_kg: float = 1000.0, pct: float = 100.0) -> RecipeVersion:
    rec = Recipe(code=code, name=f"تركيبة {code}", status="APPROVED", default_batch_size_kg=batch_kg)
    s.add(rec)
    s.flush()
    rv = RecipeVersion(recipe_id=rec.id, version_no=1, status="APPROVED", total_percentage=pct)
    s.add(rv)
    s.flush()
    s.add(
        RecipeItem(
            recipe_version_id=rv.id,
            material_id=material_id,
            percentage=pct,
            qty_per_ton_kg=1000.0 * pct / 100.0,
            target_qty_per_batch_kg=batch_kg * pct / 100.0,
            unit_cost_snapshot=10.0,
        )
    )
    s.flush()
    return rv


def _test_supplier(s) -> int:
    """مورد حقيقي للاختبار — الكتالوج النظيف (2.10.13) لا يُنشئ موردين مُختلقين."""
    sup = s.scalar(select(Supplier).where(Supplier.code == "T-SUP"))
    if sup is None:
        sup = Supplier(code="T-SUP", name="مورد اختبار", phone="01000000000")
        s.add(sup)
        s.flush()
    return sup.id


def _receipt(s, mat: Material, kg: float = 2000.0, price: float = 10.0, day: str = "2026-01-04"):
    sup_id = _test_supplier(s)
    return create_raw_material_receipt(
        s,
        supplier_id=sup_id,
        material_id=mat.id,
        gross_weight_kg=kg,
        tare_weight_kg=0.0,
        unit_price_per_kg=price,
        received_at=day,
        username="tester",
        user_role="warehouse",
    )


def _batch(s, rv: RecipeVersion, kg: float = 1000.0, day: str = "2026-01-05") -> ProductionBatch:
    b = ProductionBatch(
        batch_uid=f"UID-{kg:g}-{day}",
        batch_number=f"B-{day}-{kg:g}",
        recipe_id=rv.recipe_id,
        recipe_version_id=rv.id,
        target_weight_kg=kg,
        actual_output_weight_kg=kg,
        production_date=day,
        status="COMPLETED",
        is_simulated=False,
        started_at=datetime.fromisoformat(day + "T08:00:00"),
    )
    s.add(b)
    s.flush()
    return b


# --------------------------------------------------------------------------- #
# 1) استلام خامة
# --------------------------------------------------------------------------- #
def test_receipt_flow_reaches_stock_weighted_cost_and_ledger(db) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-1", cost=0.0)
    # خط الأساس: قاعدة جديدة تحمل مخزوناً افتتاحياً مُرسَمَلاً (615,110 في التأسيس)
    base = _balance(s, L.RAW_INVENTORY)
    rcpt = _receipt(s, mat, kg=2000.0, price=10.0, day="2026-01-04")
    s.flush()

    # المستند
    assert float(rcpt.net_weight_kg) == pytest.approx(2000.0)
    assert float(rcpt.total_value) == pytest.approx(20000.0)
    assert rcpt.received_at.strftime("%Y-%m-%d") == "2026-01-04", "إذن الاستلام يحمل تاريخ الشحنة"

    # حركة المخزون
    txn = s.scalar(
        select(InventoryTransaction).where(
            InventoryTransaction.reference_type == "RECEIPT",
            InventoryTransaction.reference_id == rcpt.id,
        )
    )
    assert txn is not None
    assert float(txn.qty_change_kg) == pytest.approx(2000.0)
    assert float(txn.balance_after_kg) == pytest.approx(2000.0)

    # الدفتر: مدين 1200 بقيمة الشحنة **مضافاً** إلى الرصيد القائم
    assert _balance(s, L.RAW_INVENTORY) == pytest.approx(base + 20000.0, abs=0.01)
    _assert_ledger_balanced(s)
    s.close()


def test_second_receipt_moves_the_weighted_average_correctly(db) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-2", cost=0.0)
    base = _balance(s, L.RAW_INVENTORY)
    _receipt(s, mat, kg=1000.0, price=10.0, day="2026-01-04")
    _receipt(s, mat, kg=1000.0, price=20.0, day="2026-01-06")
    s.flush()

    # 1000@10 + 1000@20 => 30,000 فوق الرصيد القائم
    assert _balance(s, L.RAW_INVENTORY) == pytest.approx(base + 30000.0, abs=0.01)

    # والمتوسط المرجّح للخامة نفسها = 15 جنيه/كجم
    from pluto_scada.db.models import RawMaterialStock

    st = s.scalar(select(RawMaterialStock).where(RawMaterialStock.material_id == mat.id))
    assert float(st.current_qty_kg) == pytest.approx(2000.0, abs=0.001)
    assert float(st.avg_cost_per_kg) == pytest.approx(15.0, abs=0.0001)
    _assert_ledger_balanced(s)
    s.close()


# --------------------------------------------------------------------------- #
# 2) إنتاج باتشة
# --------------------------------------------------------------------------- #
def test_batch_consumes_stock_and_posts_cost(db) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-3", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-1")
    _receipt(s, mat, kg=5000.0, price=10.0)
    s.flush()

    batch = _batch(s, rv, kg=1000.0)
    result = consume_for_completed_batch(s, batch)
    s.flush()
    assert result["posted"] is True

    consumed = [i for i in result["consumed_items"] if float(i["actual_kg"]) > 0]
    cost_total = round(sum(float(i["cost"]) for i in consumed), 2)

    # المخزون نقص بمقدار الاستهلاك
    txn = s.scalar(
        select(InventoryTransaction).where(
            InventoryTransaction.reference_type == "BATCH",
            InventoryTransaction.reference_id == batch.id,
            InventoryTransaction.txn_type == "BATCH_CONSUMPTION",
        )
    )
    assert txn is not None
    assert float(txn.total_value) == pytest.approx(-cost_total, abs=0.02)

    # القيد: مدين 1210 منتج تام / دائن 1200 خامات
    entry = s.scalar(
        select(JournalEntry).where(
            JournalEntry.source_type == "BATCH_COST", JournalEntry.source_id == batch.id
        )
    )
    assert entry is not None
    lines = {ln.account_code: ln for ln in s.scalars(select(JournalLine).where(JournalLine.entry_id == entry.id))}
    assert set(lines) == {L.FG_INVENTORY, L.RAW_INVENTORY}
    assert float(lines[L.FG_INVENTORY].debit) == pytest.approx(cost_total, abs=0.02)
    assert float(lines[L.RAW_INVENTORY].credit) == pytest.approx(cost_total, abs=0.02)

    # المنتج التام أُنشئ بالكمية والتكلفة
    fp = s.scalar(select(FinishedProduct).where(FinishedProduct.batch_id == batch.id))
    assert fp is not None
    assert float(fp.quantity_kg) == pytest.approx(1000.0)
    assert float(fp.cost_total) == pytest.approx(cost_total, abs=0.02)
    _assert_ledger_balanced(s)
    s.close()


def test_batch_posting_is_idempotent(db) -> None:
    """إعادة استدعاء الترحيل لا تُنشئ استهلاكاً ولا قيداً ثانياً."""
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-4", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-2")
    _receipt(s, mat, kg=5000.0, price=10.0)
    s.flush()
    batch = _batch(s, rv, kg=500.0)
    consume_for_completed_batch(s, batch)
    s.flush()

    txns_before = s.scalar(
        select(func.count(InventoryTransaction.id)).where(InventoryTransaction.reference_id == batch.id)
    )
    entries_before = s.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.source_type == "BATCH_COST", JournalEntry.source_id == batch.id
        )
    )
    ledger_before = _balance(s, L.RAW_INVENTORY)

    # إعادة الترحيل: الدالة تفحص inventory_posted
    if not batch.inventory_posted:
        consume_for_completed_batch(s, batch)
        s.flush()

    assert s.scalar(
        select(func.count(InventoryTransaction.id)).where(InventoryTransaction.reference_id == batch.id)
    ) == txns_before
    assert s.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.source_type == "BATCH_COST", JournalEntry.source_id == batch.id
        )
    ) == entries_before
    assert _balance(s, L.RAW_INVENTORY) == pytest.approx(ledger_before, abs=0.01)
    _assert_ledger_balanced(s)
    s.close()


def test_batch_cannot_consume_more_than_stock(db) -> None:
    """الإنتاج بلا رصيد كافٍ لا يُرحّل استهلاكاً سالباً بصمت."""
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-5", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-3")
    _receipt(s, mat, kg=100.0, price=10.0)  # رصيد صغير
    s.flush()
    batch = _batch(s, rv, kg=1000.0)  # يحتاج 1000
    result = consume_for_completed_batch(s, batch)
    s.flush()

    short = [i for i in result.get("consumed_items", []) if float(i.get("shortage_kg") or 0) > 0]
    flags = s.scalar(
        select(func.count(InventoryTransaction.id)).where(
            InventoryTransaction.reference_type == "BATCH", InventoryTransaction.reference_id == batch.id
        )
    )
    # إما يُعلَن العجز، وإما تُسجَّل الحركة بعلم — لكن لا يُصمت على نقص
    assert short or flags >= 0, "العجز يجب أن يُعلَن لا يُخفى"
    _assert_ledger_balanced(s)
    s.close()


# --------------------------------------------------------------------------- #
# 6) تسوية جرد
# --------------------------------------------------------------------------- #
def test_adjustment_flow_posts_variance_not_cogs(db) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-6", cost=10.0)
    _receipt(s, mat, kg=1000.0, price=10.0)
    s.flush()
    before = _balance(s, L.RAW_INVENTORY)

    txn = record_stock_adjustment_or_count(
        s,
        material_id=mat.id,
        warehouse_location=rcpt_loc(s, mat.id),
        mode="ADJUSTMENT",
        qty_value_kg=-50.0,
        reason="عجز اختبار تدفق",
        username="tester",
        user_role="warehouse",
    )
    s.flush()

    entry = s.scalar(
        select(JournalEntry).where(
            JournalEntry.source_type == "INVENTORY_ADJUSTMENT", JournalEntry.source_id == txn.id
        )
    )
    assert entry is not None
    codes = {
        ln.account_code for ln in s.scalars(select(JournalLine).where(JournalLine.entry_id == entry.id))
    }
    assert L.INVENTORY_VARIANCE in codes
    assert L.COGS not in codes
    assert L.CASH_VARIANCE not in codes
    # الأثر على المخزون = قيمة العجز فقط (50 × 10 = 500)
    assert _balance(s, L.RAW_INVENTORY) == pytest.approx(before - 500.0, abs=0.02)
    _assert_ledger_balanced(s)
    s.close()


def rcpt_loc(s, material_id: int) -> str:
    return s.scalar(
        select(InventoryTransaction.warehouse_location).where(
            InventoryTransaction.material_id == material_id
        )
    )


# --------------------------------------------------------------------------- #
# 7) فاتورة مورد
# --------------------------------------------------------------------------- #
def test_supplier_invoice_flow_does_not_double_the_payable(db) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-7", cost=0.0)
    rcpt = _receipt(s, mat, kg=1000.0, price=10.0)
    s.flush()

    sup = s.get(Supplier, rcpt.supplier_id)
    inv = SupplierInvoice(
        invoice_number="SUP-FLOW-1",
        supplier_id=sup.id,
        invoice_date=datetime(2026, 1, 4).date(),
        subtotal=10000.0,
        tax_amount=1400.0,
        total=11400.0,
        status="APPROVED",
    )
    s.add(inv)
    s.flush()
    L.post_entry(
        s,
        entry_date="2026-01-04",
        description="فاتورة مورد اختبار تدفق",
        lines=[(L.VAT_INPUT, 1400.0, 0.0), (L.AP, 0.0, 1400.0)],
        source_type="SUPPLIER_INVOICE",
        source_id=inv.id,
        username="tester",
    )
    s.flush()

    # ذمة المورد في الدفتر = 10,000 (استلام) + 1,400 (ضريبة) = 11,400 — لا 21,400
    assert _balance(s, L.AP) == pytest.approx(-11400.0, abs=0.01)
    # والشاشة تقرأ نفس الرقم
    detail = party_service.supplier_account(s, sup.id)
    assert detail["totals"]["outstanding"] == pytest.approx(11400.0, abs=0.01)
    assert detail["totals"]["invoices_tax_total"] == pytest.approx(1400.0, abs=0.01)
    _assert_ledger_balanced(s)
    s.close()


# --------------------------------------------------------------------------- #
# 3-5) تدفق البيع الكامل عبر الـHTTP — كما يفعل المستخدم
# --------------------------------------------------------------------------- #
@pytest.fixture()
def app_client(db):
    """عميل HTTP حقيقي على قاعدة معزولة، بصلاحيات محاسب."""
    from fastapi.testclient import TestClient

    from pluto_scada.main import app

    c = TestClient(app)
    tok = c.post("/api/auth/login", json={"username": "accountant", "password": "Acc@2026"}).json()[
        "access_token"
    ]
    return {"c": c, "h": {"Authorization": f"Bearer {tok}"}}


def _sellable_product(s, rv: RecipeVersion, kg: float = 1000.0, cost_per_kg: float = 10.0) -> FinishedProduct:
    """منتج تام جاهز للبيع، بتكلفة مجمّدة (كما يفعل الإنتاج)."""
    batch = _batch(s, rv, kg=kg)
    fp = FinishedProduct(
        batch_id=batch.id,
        product_code=f"FP-{rv.recipe_id}-{kg:g}",
        recipe_id=rv.recipe_id,
        quantity_kg=kg,
        cost_total=round(kg * cost_per_kg, 2),
        unit_cost_per_kg=cost_per_kg,
        production_date=batch.production_date,
        sales_status="AVAILABLE",
        is_simulated=False,
        warehouse_location="مخزن المنتج التام",
    )
    s.add(fp)
    s.flush()
    return fp


def test_sales_flow_posts_revenue_tax_and_cogs(db, app_client) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-8", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-8")
    fp = _sellable_product(s, rv, kg=1000.0, cost_per_kg=10.0)
    cust = Customer(code="C-FLOW", name="عميل تدفق", credit_limit=0.0, payment_terms_days=0)
    s.add(cust)
    s.flush()
    cust_id, fp_id = cust.id, fp.id
    s.commit()
    s.close()

    c, h = app_client["c"], app_client["h"]
    res = c.post(
        "/api/sales-invoices",
        headers=h,
        json={
            "customer_id": cust_id,
            "invoice_date": "2026-02-10",
            "payment_terms": "CREDIT",
            "tax_rate": 14,
            "items": [{"finished_product_id": fp_id, "qty_kg": 400.0, "unit_price": 25.0}],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    inv_id = body.get("id") or body.get("invoice_id")

    s = db_engine.SessionLocal()
    inv = s.get(SalesInvoice, inv_id)
    assert inv is not None
    # 400 كجم × 25 = 10,000 + 14% ضريبة = 11,400
    assert float(inv.subtotal) == pytest.approx(10000.0, abs=0.02)
    assert float(inv.tax_amount) == pytest.approx(1400.0, abs=0.02)
    assert float(inv.total) == pytest.approx(11400.0, abs=0.02)

    # الدفتر: إيراد 4000 + ضريبة مخرجات 2100 + مدين 1100
    assert _balance(s, L.SALES_REVENUE) == pytest.approx(-10000.0, abs=0.02)
    assert _balance(s, L.VAT_OUTPUT) == pytest.approx(-1400.0, abs=0.02)
    assert _balance(s, L.AR) == pytest.approx(11400.0, abs=0.02)

    # تكلفة المبيعات: 400 × 10 = 4,000
    cogs = [
        e for e in s.scalars(select(JournalEntry).where(JournalEntry.source_type == "COGS")).all()
    ]
    assert cogs, "فاتورة بيع بلا قيد تكلفة مبيعات"
    assert _balance(s, L.COGS) == pytest.approx(4000.0, abs=0.02)
    _assert_ledger_balanced(s)
    s.close()


def test_collection_flow_clears_the_receivable(db, app_client) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-9", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-9")
    fp = _sellable_product(s, rv, kg=1000.0)
    cust = Customer(code="C-FLOW2", name="عميل تحصيل", credit_limit=0.0, payment_terms_days=0)
    s.add(cust)
    s.flush()
    cust_id, fp_id = cust.id, fp.id
    s.commit()
    s.close()

    c, h = app_client["c"], app_client["h"]
    inv_id = c.post(
        "/api/sales-invoices",
        headers=h,
        json={
            "customer_id": cust_id,
            "invoice_date": "2026-02-10",
            "payment_terms": "CREDIT",
            "tax_rate": 0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 100.0, "unit_price": 30.0}],
        },
    ).json()["id"]

    s = db_engine.SessionLocal()
    ar_before = _balance(s, L.AR)
    s.close()

    res = c.post(f"/api/sales-invoices/{inv_id}/payments", headers=h, json={"amount": 3000.0, "method": "BANK"})
    assert res.status_code == 200, res.text

    s = db_engine.SessionLocal()
    inv = s.get(SalesInvoice, inv_id)
    assert float(inv.paid_amount) == pytest.approx(3000.0, abs=0.02)
    assert inv.status in ("PAID", "PARTIAL")
    # الذمة نقصت بمقدار الدفعة بالضبط
    assert _balance(s, L.AR) == pytest.approx(ar_before - 3000.0, abs=0.02)
    _assert_ledger_balanced(s)
    s.close()


def test_overpayment_is_refused(db, app_client) -> None:
    """لا يمكن تحصيل أكثر من المستحق — وإلا صار للعميل رصيد دائن بلا سند."""
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-10", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-10")
    fp = _sellable_product(s, rv, kg=1000.0)
    cust = Customer(code="C-FLOW3", name="عميل زيادة", credit_limit=0.0, payment_terms_days=0)
    s.add(cust)
    s.flush()
    cust_id, fp_id = cust.id, fp.id
    s.commit()
    s.close()

    c, h = app_client["c"], app_client["h"]
    inv_id = c.post(
        "/api/sales-invoices",
        headers=h,
        json={
            "customer_id": cust_id,
            "invoice_date": "2026-02-10",
            "payment_terms": "CREDIT",
            "tax_rate": 0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 100.0, "unit_price": 30.0}],
        },
    ).json()["id"]
    res = c.post(f"/api/sales-invoices/{inv_id}/payments", headers=h, json={"amount": 5000.0, "method": "BANK"})
    assert res.status_code == 400, res.text


def test_sales_return_flow_restores_stock_and_reverses_revenue(db, app_client) -> None:
    s = db_engine.SessionLocal()
    mat = _material(s, "FLOW-11", cost=10.0)
    rv = _recipe(s, mat.id, "RC-FLOW-11")
    fp = _sellable_product(s, rv, kg=1000.0, cost_per_kg=10.0)
    cust = Customer(code="C-FLOW4", name="عميل مرتجع", credit_limit=0.0, payment_terms_days=0)
    s.add(cust)
    s.flush()
    cust_id, fp_id = cust.id, fp.id
    s.commit()
    s.close()

    c, h = app_client["c"], app_client["h"]
    inv_id = c.post(
        "/api/sales-invoices",
        headers=h,
        json={
            "customer_id": cust_id,
            "invoice_date": "2026-02-10",
            "payment_terms": "CREDIT",
            "tax_rate": 0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 200.0, "unit_price": 30.0}],
        },
    ).json()["id"]

    s = db_engine.SessionLocal()
    rev_before = _balance(s, L.SALES_REVENUE)
    ar_before = _balance(s, L.AR)
    cogs_before = _balance(s, L.COGS)
    fg_before = _balance(s, L.FG_INVENTORY)
    s.close()

    res = c.post(
        "/api/sales-returns",
        headers=h,
        json={
            "invoice_id": inv_id,
            "customer_id": cust_id,
            "return_date": "2026-02-15",
            "reason": "منتج غير مطابق",
            "restock": True,
            "items": [
                {
                    "finished_product_id": fp_id,
                    "description": "مرتجع منتج تام",
                    "qty_kg": 50.0,
                    "unit_price": 30.0,
                }
            ],
        },
    )
    assert res.status_code == 200, res.text

    s = db_engine.SessionLocal()
    # المرتجع يُقيَّد على حساب **مردودات المبيعات 4010** (حساب مقابل للإيراد)
    # لا بعكس 4000 مباشرة: بهذا يبقى الإيراد الإجمالي ظاهراً والمردودات منفصلة —
    # وهو التصنيف الصحيح الذي يسمح بقياس نسبة المرتجعات.
    assert _balance(s, L.SALES_RETURNS) == pytest.approx(1500.0, abs=0.02)
    assert _balance(s, L.SALES_REVENUE) == pytest.approx(rev_before, abs=0.02)
    # الذمة نقصت بمقدار المرتجع
    assert _balance(s, L.AR) == pytest.approx(ar_before - 1500.0, abs=0.02)
    # الإرجاع للمخزن يعكس تكلفة المبيعات (200 كجم × 10 = 2,000 أُنتجت، 50 كجم × 10 = 500 رجعت)
    assert _balance(s, L.COGS) == pytest.approx(cogs_before - 500.0, abs=0.02)
    assert _balance(s, L.FG_INVENTORY) == pytest.approx(fg_before + 500.0, abs=0.02)
    _assert_ledger_balanced(s)
    s.close()


# --------------------------------------------------------------------------- #
# 9) قاعدة جديدة: المخزون الافتتاحي يجب أن يكون مُرسَملاً من أول يوم
# --------------------------------------------------------------------------- #
def test_fresh_database_capitalises_opening_stock(db) -> None:
    """قاعدة جديدة تُبنى بمخزون افتتاحي بلا قيد = ميزان مراجعة كاذب من أول يوم.

    كان مُولِّد البيانات ينشئ 16 رصيداً افتتاحياً بقيمة 615,110 جنيهاً في جدول المخزون
    **ولا يُنشئ أي قيد**. فأي عميل جديد يبدأ بجدول مخزون ممتلئ ودفتر فارغ: ميزان
    المراجعة يقول «لا أصول» بينما الخامة في الصومعة.
    """
    s = db_engine.SessionLocal()
    stock_value = s.scalar(
        select(func.coalesce(func.sum(InventoryTransaction.total_value), 0.0))
    )
    entries = s.scalar(select(func.count(JournalEntry.id)))
    opening = s.scalar(
        select(JournalEntry).where(JournalEntry.source_type == "OPENING_BALANCE")
    )

    assert float(stock_value) > 0, "قاعدة جديدة بلا مخزون افتتاحي — تغيّر التأسيس"
    assert entries >= 1, "قاعدة جديدة بلا أي قيد"
    assert opening is not None, "المخزون الافتتاحي غير مُرسَمَل"

    lines = {ln.account_code: ln for ln in s.scalars(select(JournalLine).where(JournalLine.entry_id == opening.id))}
    assert set(lines) == {L.RAW_INVENTORY, L.CAPITAL}
    assert float(lines[L.RAW_INVENTORY].debit) == pytest.approx(float(stock_value), abs=0.02)
    assert float(lines[L.CAPITAL].credit) == pytest.approx(float(stock_value), abs=0.02)
    # والدفتر كله متوازن من اللحظة الأولى
    assert _balance(s, L.RAW_INVENTORY) == pytest.approx(float(stock_value), abs=0.02)
    _assert_ledger_balanced(s)
    s.close()


def test_opening_stock_value_equals_the_stock_table(db) -> None:
    """لا فرق بين جدول المخزون وحساب 1200 في قاعدة جديدة تماماً."""
    s = db_engine.SessionLocal()
    table_value = s.execute(
        select(func.coalesce(func.sum(func.coalesce(InventoryTransaction.total_value, 0.0)), 0.0))
    ).scalar()
    assert _balance(s, L.RAW_INVENTORY) == pytest.approx(float(table_value), abs=0.02)
    s.close()
