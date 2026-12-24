"""هويّات محاسبية يجب أن تُقفل دائماً — مراجعة 2.10.6.

كل اختبار هنا يحرس رقماً كان مكسوراً في بيانات حقيقية، ويُثبّت القاعدة التي تمنع
عودة الكسر بدل إصلاح الحالة الواحدة:

* كل تغيير في كمية المخزون يجب أن يقابله قيد في دفتر الأستاذ (كان يُغيَّر بلا قيد).
* رصيد المورد في الشاشة = رصيده في الدفتر: الاستلامات + ضريبة المدخلات − السداد.
* المدفوع + المستحق = الصافي، والمرتجع يُنقِص الذمة لا يُضاف إليها.
* تكلفة التركيبة = مجموع بنودها دون تقريب وسيط يتراكم.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.db.models import (
    InventoryTransaction,
    JournalEntry,
    JournalLine,
    Material,
    Recipe,
    RecipeItem,
    RecipeVersion,
    Supplier,
    SupplierInvoice,
)
from pluto_scada.services import costing_service, ledger_service, party_service
from pluto_scada.services.inventory_service import record_stock_adjustment_or_count


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "identities.db")
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "bkp")
    db_engine.reconfigure_engine(tmp_path / "identities.db")
    bootstrap_database()
    return tmp_path / "identities.db"


def _session():
    return db_engine.SessionLocal()


def _material(s, code: str = "M-ID-1", cost: float = 15.052) -> Material:
    mat = Material(name=f"خامة {code}", code=code, avg_cost_per_kg=cost, min_stock_kg=0.0)
    s.add(mat)
    s.flush()
    return mat


# --------------------------------------------------------------------------- #
# 1) تسويات المخزون تصل إلى الدفتر
# --------------------------------------------------------------------------- #
def test_stock_adjustment_posts_a_journal_entry(db) -> None:
    s = _session()
    mat = _material(s)
    before = s.scalar(select(func.count(JournalEntry.id))) or 0

    txn = record_stock_adjustment_or_count(
        s,
        material_id=mat.id,
        warehouse_location="مخزن الخامات",
        mode="ADJUSTMENT",
        qty_value_kg=10.0,
        reason="اختبار: زيادة جرد",
        username="admin",
        user_role="admin",
    )

    after = s.scalar(select(func.count(JournalEntry.id))) or 0
    assert after == before + 1, "تسوية المخزون لم تُنشئ قيداً — الأصول تفارق الدفاتر"

    entry = s.scalar(
        select(JournalEntry).where(
            JournalEntry.source_type == "INVENTORY_ADJUSTMENT", JournalEntry.source_id == txn.id
        )
    )
    assert entry is not None
    # القيد متوازن، ومدينه بيساوي قيمة الحركة بالضبط
    assert entry.total_debit == pytest.approx(entry.total_credit, abs=0.005)
    assert entry.total_debit == pytest.approx(float(txn.total_value), abs=0.005)

    lines = {ln.account_code: ln for ln in s.scalars(select(JournalLine).where(JournalLine.entry_id == entry.id))}
    assert lines[ledger_service.RAW_INVENTORY].debit == pytest.approx(float(txn.total_value), abs=0.005)
    s.close()


def test_stock_shortage_hits_the_variance_account_not_cogs(db) -> None:
    s = _session()
    mat = _material(s, code="M-ID-2", cost=20.0)
    # رصيد قائم أولاً، ثم عجز — لا يمكن أن يصبح الرصيد سالباً
    record_stock_adjustment_or_count(
        s, material_id=mat.id, warehouse_location="مخزن الخامات", mode="ADJUSTMENT",
        qty_value_kg=50.0, reason="رصيد افتتاحي للاختبار", username="admin", user_role="admin",
    )
    txn = record_stock_adjustment_or_count(
        s,
        material_id=mat.id,
        warehouse_location="مخزن الخامات",
        mode="ADJUSTMENT",
        qty_value_kg=-5.0,
        reason="اختبار: عجز جرد",
        username="admin",
        user_role="admin",
    )
    entry = s.scalar(
        select(JournalEntry).where(
            JournalEntry.source_type == "INVENTORY_ADJUSTMENT", JournalEntry.source_id == txn.id
        )
    )
    assert entry is not None
    lines = {ln.account_code: ln for ln in s.scalars(select(JournalLine).where(JournalLine.entry_id == entry.id))}
    # العجز يُحمَّل على 5910 (فروق المخزون) لا على 5000 (تكلفة المبيعات) ولا 5900
    # (عجز النقدية): الفرق قد يكون تلفاً أو سرقة أو خطأ وزن، وليس بضاعة بيعت،
    # وليس نقصاً في صندوق أمين الخزينة.
    assert ledger_service.INVENTORY_VARIANCE in lines
    assert ledger_service.COGS not in lines
    assert ledger_service.CASH_VARIANCE not in lines
    assert lines[ledger_service.RAW_INVENTORY].credit == pytest.approx(100.0, abs=0.01)
    s.close()


def test_physical_count_posts_the_difference_only(db) -> None:
    s = _session()
    mat = _material(s, code="M-ID-3", cost=10.0)
    # رصيد افتتاحي 100 كجم بقيد
    record_stock_adjustment_or_count(
        s, material_id=mat.id, warehouse_location="مخزن الخامات", mode="ADJUSTMENT",
        qty_value_kg=100.0, reason="افتتاحي", username="admin", user_role="admin",
    )
    # جرد فعلي 92 كجم => فرق −8 كجم
    txn = record_stock_adjustment_or_count(
        s, material_id=mat.id, warehouse_location="مخزن الخامات", mode="PHYSICAL_COUNT",
        qty_value_kg=92.0, reason="محضر جرد فعلي", username="admin", user_role="admin",
    )
    assert float(txn.qty_change_kg) == pytest.approx(-8.0, abs=0.001)
    entry = s.scalar(
        select(JournalEntry).where(
            JournalEntry.source_type == "INVENTORY_ADJUSTMENT", JournalEntry.source_id == txn.id
        )
    )
    assert entry is not None
    # القيد بقيمة الفرق لا بقيمة الرصيد كله
    assert entry.total_debit == pytest.approx(80.0, abs=0.02)
    s.close()


def test_negligible_value_makes_no_entry(db) -> None:
    """تسوية بلا قيمة (صفر) لا تُنشئ قيداً فارغاً يلوّث الدفتر."""
    s = _session()
    mat = _material(s, code="M-ID-4", cost=0.0)
    before = s.scalar(select(func.count(JournalEntry.id))) or 0
    record_stock_adjustment_or_count(
        s, material_id=mat.id, warehouse_location="مخزن الخامات", mode="ADJUSTMENT",
        qty_value_kg=7.5, reason="خامة بلا تكلفة", username="admin", user_role="admin",
    )
    assert (s.scalar(select(func.count(JournalEntry.id))) or 0) == before
    s.close()


# --------------------------------------------------------------------------- #
# 2) رصيد المورد في الشاشة = رصيده في الدفتر
# --------------------------------------------------------------------------- #
def test_supplier_balance_matches_the_ledger(db) -> None:
    s = _session()
    sup = Supplier(code="S-ID-1", name="مورد هويّة", is_active=True)
    s.add(sup)
    s.flush()
    # فاتورة مورد: ضريبة مدخلات 140 على بضاعة 1,000
    inv = SupplierInvoice(
        invoice_number="SUP-ID-1", invoice_date=date(2026, 2, 1), supplier_id=sup.id,
        subtotal=1000.0, tax_amount=140.0, total=1140.0, status="APPROVED",
    )
    s.add(inv)
    s.flush()
    ledger_service.post_entry(
        s,
        entry_date="2026-02-01",
        description="فاتورة مورد اختبار",
        lines=[(ledger_service.VAT_INPUT, 140.0, 0.0), (ledger_service.AP, 0.0, 140.0)],
        source_type="SUPPLIER_INVOICE",
        source_id=inv.id,
        reference=inv.invoice_number,
        username="tester",
    )
    # استلام بضاعة 1,000
    ledger_service.post_entry(
        s,
        entry_date="2026-02-01",
        description="استلام خامة اختبار",
        lines=[(ledger_service.RAW_INVENTORY, 1000.0, 0.0), (ledger_service.AP, 0.0, 1000.0)],
        source_type="RAW_MATERIAL_RECEIPT",
        source_id=1,
        username="tester",
    )

    ledger_ap = 0.0
    for ln in s.scalars(select(JournalLine).where(JournalLine.account_code == ledger_service.AP)):
        ledger_ap += float(ln.credit) - float(ln.debit)

    detail = party_service.supplier_account(s, sup.id)
    assert detail["totals"]["invoices_tax_total"] == pytest.approx(140.0, abs=0.01)
    assert detail["totals"]["outstanding"] == pytest.approx(ledger_ap, abs=0.01), (
        "رصيد المورد في الكشف يخالف دفتر الأستاذ — فرق الضريبة 140 يظهر هنا"
    )
    s.close()


def test_directory_supplier_balance_matches_ledger(db) -> None:
    s = _session()
    sup = Supplier(code="S-ID-2", name="مورد دليل", is_active=True)
    s.add(sup)
    s.flush()
    s.add(
        SupplierInvoice(
            invoice_number="SUP-ID-2", invoice_date=date(2026, 2, 2), supplier_id=sup.id,
            subtotal=500.0, tax_amount=70.0, total=570.0, status="APPROVED",
        )
    )
    s.flush()
    rows = [r for r in party_service.suppliers_directory(s) if r["id"] == sup.id]
    assert rows, "المورد غير موجود في الدليل"
    assert rows[0]["outstanding"] == pytest.approx(70.0, abs=0.01)
    assert rows[0]["invoices_tax_total"] == pytest.approx(70.0, abs=0.01)
    s.close()


def test_rejected_invoice_tax_is_not_a_liability(db) -> None:
    s = _session()
    sup = Supplier(code="S-ID-3", name="مورد مرفوض", is_active=True)
    s.add(sup)
    s.flush()
    s.add(
        SupplierInvoice(
            invoice_number="SUP-ID-3", invoice_date=date(2026, 2, 3), supplier_id=sup.id,
            subtotal=500.0, tax_amount=70.0, total=570.0, status="REJECTED",
        )
    )
    s.flush()
    rows = [r for r in party_service.suppliers_directory(s) if r["id"] == sup.id]
    assert rows[0]["outstanding"] == pytest.approx(0.0, abs=0.01)
    s.close()


# --------------------------------------------------------------------------- #
# 3) تكلفة التركيبة: لا تقريب وسيط
# --------------------------------------------------------------------------- #
def _recipe_with_items(s, costs_and_pcts, code: str = "R-ID-1") -> Recipe:
    rec = Recipe(code=code, name=f"تركيبة {code}", status="APPROVED", default_batch_size_kg=1000.0)
    s.add(rec)
    s.flush()
    rv = RecipeVersion(recipe_id=rec.id, version_no=1, status="APPROVED", total_percentage=100.0)
    s.add(rv)
    s.flush()
    for i, (cost, pct) in enumerate(costs_and_pcts):
        mat = Material(name=f"خامة {code}-{i}", code=f"{code}-{i}", avg_cost_per_kg=cost, min_stock_kg=0.0)
        s.add(mat)
        s.flush()
        s.add(
            RecipeItem(
                recipe_version_id=rv.id, material_id=mat.id, percentage=pct,
                qty_per_ton_kg=10.0 * pct, target_qty_per_batch_kg=10.0 * pct,
                unit_cost_snapshot=cost,
            )
        )
    s.flush()
    return rec


def test_recipe_cost_has_no_intermediate_rounding(db) -> None:
    """مثال عددي: تقريب كل بند إلى قرشين كان يُنتج −0.01 جنيهاً على الطن."""
    s = _session()
    # بنود بأجزاء من القرش: 33.3333% × 3 بنود بسعر 0.7777
    rec = _recipe_with_items(s, [(0.7777, 33.3333), (0.7777, 33.3333), (0.7777, 33.3334)], code="R-ID-2")
    out = costing_service.recipe_cost_sheet(s, recipe_id=rec.id)
    lines = [ln for ln in out["lines"] if ln.get("source") != "MANUFACTURING"]
    exact = sum(ln["qty_per_ton_kg"] * ln["unit_cost_per_kg"] for ln in lines)
    assert out["materials_cost_per_ton"] == pytest.approx(exact, abs=0.005)
    # ولا يخالف مجموع البنود المعروضة بأكثر من قرش واحد
    assert abs(sum(ln["cost_per_ton"] for ln in lines) - out["materials_cost_per_ton"]) < 0.01
    s.close()


def test_recipe_totals_add_up(db) -> None:
    s = _session()
    rec = _recipe_with_items(s, [(12.5, 40.0), (7.25, 35.0), (3.1, 25.0)], code="R-ID-3")
    out = costing_service.recipe_cost_sheet(s, recipe_id=rec.id)
    assert out["total_cost_per_ton"] == pytest.approx(
        out["materials_cost_per_ton"] + out["manufacturing_cost_per_ton"], abs=0.01
    )
    assert out["cost_per_kg"] == pytest.approx(out["total_cost_per_ton"] / 1000.0, abs=1e-4)
    # كل 1% = 10 كجم في الطن => 40% × 12.5 + 35% × 7.25 + 25% × 3.1 جنيه/كجم
    expected = (400.0 * 12.5) + (350.0 * 7.25) + (250.0 * 3.1)
    assert out["materials_cost_per_ton"] == pytest.approx(expected, abs=0.02)
    s.close()


# --------------------------------------------------------------------------- #
# 4) حساب فروق المخزون منفصل عن فروق الخزينة
# --------------------------------------------------------------------------- #
def test_inventory_variance_account_is_distinct_from_cash(db) -> None:
    """عجز البضاعة مسؤولية أمين المخزن، وعجز النقدية مسؤولية أمين الخزينة.

    خلطهما كان يجعل تقرير «عجز الخزينة» يحمل بضاعة لا نقدية — وهو تصنيف خاطئ
    يُخفي مسؤولية الفقدان الحقيقية.
    """
    assert ledger_service.INVENTORY_VARIANCE == "5910"
    assert ledger_service.CASH_VARIANCE == "5900"
    assert ledger_service.INVENTORY_VARIANCE != ledger_service.CASH_VARIANCE

    s = _session()
    # الحساب يُنشأ تلقائياً عند أول استخدام (self-healing chart)
    name = ledger_service._account_name(s, ledger_service.INVENTORY_VARIANCE)
    assert name == "فروق وعجز المخزون", name
    s.close()


def test_correction_entry_balances_when_transactions_are_mixed(db) -> None:
    """القيد التصحيحي: زيادة افتتاحية مدين 1200/دائن 3000، وعجز مدين 5910/دائن 1200.

    القيد يجب أن يتوازن، وأثره الصافي على 1200 = الزيادة − العجز.
    """
    s = _session()
    opening, shortage = 615110.00, 75351.01
    entry = ledger_service.post_entry(
        s,
        entry_date="2025-12-07",
        description="اختبار قيد تصحيحي للمخزون",
        lines=[
            (ledger_service.RAW_INVENTORY, opening, 0.0),
            (ledger_service.CAPITAL, 0.0, opening),
            (ledger_service.INVENTORY_VARIANCE, shortage, 0.0),
            (ledger_service.RAW_INVENTORY, 0.0, shortage),
        ],
        source_type="INVENTORY_OPENING_CORRECTION",
        source_id=0,
        username="tester",
    )
    assert entry is not None
    assert entry.total_debit == pytest.approx(entry.total_credit, abs=0.005)
    assert entry.total_debit == pytest.approx(opening + shortage, abs=0.005)

    s.flush()  # autoflush مُعطَّل في هذا المشروع: السطور معلّقة حتى flush صريح
    lines = list(s.scalars(select(JournalLine).where(JournalLine.entry_id == entry.id)))
    inv = [ln for ln in lines if ln.account_code == ledger_service.RAW_INVENTORY]
    net_1200 = sum(float(ln.debit) - float(ln.credit) for ln in inv)
    assert net_1200 == pytest.approx(opening - shortage, abs=0.01)
    assert net_1200 == pytest.approx(539758.99, abs=0.01)
    s.close()


# --------------------------------------------------------------------------- #
# 5) تاريخ الاستلام معامل صريح لا وقت إدخال
# --------------------------------------------------------------------------- #
def test_receipt_accepts_an_explicit_received_date(db) -> None:
    """إذن الاستلام يجب أن يحمل تاريخ **الشحنة**، لا وقت إدخال الإذن.

    كان الحقل يُترك للافتراضي (الآن)، فكُتبت سنة كاملة من الاستلامات بتاريخ واحد،
    وأصبح كل تقرير شهري يقول «لا استلام في يناير» بينما يناير استهلك 15 ألف كجم.
    """
    from datetime import datetime

    from pluto_scada.services.inventory_service import create_raw_material_receipt

    s = _session()
    mat = _material(s, code="M-DATE-1", cost=10.0)
    # 2.10.13 — الكتالوج النظيف لا يُنشئ موردين مُختلقين: الاختبار يُنشئ مورده.
    sup = s.scalar(select(Supplier).where(Supplier.code == "T-SUP"))
    if sup is None:
        sup = Supplier(code="T-SUP", name="مورد اختبار", phone="01000000000")
        s.add(sup)
        s.flush()
    rcpt = create_raw_material_receipt(
        s,
        supplier_id=sup.id,
        material_id=mat.id,
        gross_weight_kg=1000.0,
        tare_weight_kg=0.0,
        unit_price_per_kg=10.0,
        received_at="2026-03-04",
        username="tester",
        user_role="warehouse",
    )
    s.flush()
    assert rcpt.received_at is not None
    assert rcpt.received_at.strftime("%Y-%m-%d") == "2026-03-04"
    assert isinstance(rcpt.received_at, datetime)
    # الحركة تتبع الإذن في التاريخ
    txn = s.scalar(
        select(InventoryTransaction).where(
            InventoryTransaction.reference_type == "RECEIPT",
            InventoryTransaction.reference_id == rcpt.id,
        )
    )
    assert txn is not None
    s.close()


def test_bad_received_date_is_rejected_not_silently_today(db) -> None:
    """تاريخ غير صالح يُرفض صراحةً — لا يُسجَّل بصمت على تاريخ اليوم."""
    from pluto_scada.services.inventory_service import _parse_received_at

    assert _parse_received_at(None) is None
    assert _parse_received_at("") is None
    assert _parse_received_at("2026-03-04").strftime("%Y-%m-%d") == "2026-03-04"
    assert _parse_received_at("2026-03-04T18:00").strftime("%H:%M") == "18:00"
    with pytest.raises(ValueError):
        _parse_received_at("04/03/2026")


def test_seed_passes_the_real_shipment_date(db) -> None:
    """بذرة البيانات نفسها يجب أن تمرّر تاريخ الشحنة — الجذر الحقيقي للعيب.

    إصلاح القراءة لا يكفي: لو بقي المُولِّد يترك `received_at` فارغاً، فأي قاعدة
    جديدة ستُبنى بالعيب نفسه. هذا الاختبار يحرس المُولِّد لا البيانات.
    """
    import inspect

    from pluto_scada.db import demo_dataset

    src = inspect.getsource(demo_dataset)
    assert "received_at=day.strftime" in src, "مُولِّد البيانات لا يمرّر تاريخ الاستلام"
    s = _session()
    _material(s, code="M-DATE-2")
    s.close()
