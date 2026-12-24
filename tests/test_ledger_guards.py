"""حرّاس الدفتر: ما لا يجوز أن يحدث في نظام محاسبي — لا يحدث.

كل اختبار هنا يقابل ملاحظة من مراجعة المحاسبة والإدارة (2.3.3):

* القيود اليومية لا تُعدَّل يدوياً من مركز البيانات (ولا حتى لمدير النظام).
* الفاتورة الآجلة (CREDIT) مقفولة مثل المسدَّدة — قيمتها لا تُعدَّل بعد الترحيل.
* المرتجع بحالته الفعلية RECORDED مقفول (كان القفل على حالات لا توجد).
* التحصيلات والمدفوعات لا تُحذف (حذفها يفصل الذمم عن الدفتر).
* بيانات المحاكاة (is_simulated) لا تمسّ الدفتر الحقيقي.
* المنتج التام يُقيَّم بخاماته، وتكلفة التحويل لا تُخصم من مخزون الخامات.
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
    JournalEntry,
    Material,
    ProductionBatch,
    RecipeItem,
    RecipeVersion,
    SalesInvoice,
    SalesPayment,
    SalesReturn,
    Supplier,
)
from pluto_scada.services import record_admin
from pluto_scada.services.record_admin import SPECS_BY_KEY, delete_record, update_record

def _supplier(session):
    """مورد حقيقي للاختبار (الكتالوج النظيف لا يُنشئ موردين).

    كانت الاختبارات تأخذ `select(Supplier.id).limit(1)` اعتماداً على مورد مُختلق
    من البذرة. بعد 2.10.13 لم يبق موردون مُختلقون، فالاختبار يُنشئ ما يحتاجه.
    """
    sup = session.scalar(select(Supplier).where(Supplier.code == "T-SUP"))
    if sup is None:
        sup = Supplier(code="T-SUP", name="مورد اختبار", phone="01000000000")
        session.add(sup)
        session.flush()
    return sup.id


ADMIN = type("Ctx", (), {"username": "admin", "role_code": "admin", "permissions": set()})()
FINANCE = type(
    "Ctx",
    (),
    {
        "username": "acc",
        "role_code": "accountant",
        "permissions": {"report.financial", "sales.manage", "inventory.manage", "purchase.manage"},
    },
)()


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "guards.db")
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "bkp")
    db_engine.reconfigure_engine(tmp_path / "guards.db")
    bootstrap_database()
    return tmp_path / "guards.db"


# --------------------------------------------------------------------------- helpers
def _customer(s) -> Customer:
    c = Customer(code="C-GUARD", name="عميل اختبار الحرّاس", credit_limit=0.0, payment_terms_days=0)
    s.add(c)
    s.flush()
    return c


def _invoice(s, customer_id: int, number: str = "INV-G-0001") -> SalesInvoice:
    inv = SalesInvoice(
        invoice_number=number, invoice_date="2026-01-05", customer_id=customer_id,
        payment_terms="CREDIT", subtotal=1000.0, total=1140.0, paid_amount=0.0,
        status="CREDIT", created_by="test",
    )
    s.add(inv)
    s.flush()
    return inv


def _material(s, name: str, code: str, cost: float = 10.0) -> Material:
    mat = Material(name=name, code=code, avg_cost_per_kg=cost, min_stock_kg=0.0)
    s.add(mat)
    s.flush()
    return mat


def _recipe(s, material_id: int, code: str, qty_per_batch: float = 1000.0) -> RecipeVersion:
    from pluto_scada.db.models import Recipe

    rec = Recipe(code=code, name=f"تركيبة {code}", status="APPROVED", default_batch_size_kg=qty_per_batch)
    s.add(rec)
    s.flush()
    rv = RecipeVersion(recipe_id=rec.id, version_no=1, status="APPROVED", total_percentage=100.0)
    s.add(rv)
    s.flush()
    s.add(
        RecipeItem(
            recipe_version_id=rv.id, material_id=material_id, percentage=100.0,
            qty_per_ton_kg=1000.0, target_qty_per_batch_kg=qty_per_batch, unit_cost_snapshot=10.0,
        )
    )
    s.flush()
    return rv


def _journal_entry(s) -> JournalEntry:
    from pluto_scada.db.models import JournalLine

    entry = JournalEntry(
        entry_number=f"JV-T-{s.scalar(select(func.count(JournalEntry.id))) or 0:04d}",
        entry_date="2026-01-01", description="قيد اختبار", source_type="MANUAL",
        total_debit=100.0, total_credit=100.0, created_by="test",
    )
    s.add(entry)
    s.flush()
    s.add(JournalLine(entry_id=entry.id, account_code="1000", account_name="نقدية", debit=100.0, credit=0.0))
    s.add(JournalLine(entry_id=entry.id, account_code="4000", account_name="إيراد", debit=0.0, credit=100.0))
    s.flush()
    return entry


# ----------------------------------------------------------------------------- tests
def test_journal_entry_cannot_be_edited(db):
    """كان مركز البيانات يسمح بتعديل debit/credit/account_code — وهذا يهدّ الميزان."""
    with db_engine.db_session() as s:
        entry = _journal_entry(s)
        spec = SPECS_BY_KEY["journal_entries"]
        assert record_admin.editable_columns(spec) == []
        with pytest.raises(PermissionError):
            update_record(s, spec, entry, {"description": "تلاعب"}, ADMIN, force=True)
        assert entry.description == "قيد اختبار"


def test_credit_invoice_totals_are_not_editable(db):
    with db_engine.db_session() as s:
        cust = _customer(s)
        inv = _invoice(s, cust.id)
        spec = SPECS_BY_KEY["sales_invoices"]
        assert "total" not in record_admin.editable_columns(spec)
        assert "paid_amount" not in record_admin.editable_columns(spec)
        # مدير النظام بلا تأكيد: مقفولة
        with pytest.raises(PermissionError):
            update_record(s, spec, inv, {"notes": "x"}, ADMIN)
        # ومع التأكيد: لا مبلغ يتغيّر
        update_record(s, spec, inv, {"total": 1.0, "notes": "ملاحظة"}, ADMIN, force=True)
        assert inv.total == pytest.approx(1140.0)
        assert inv.notes == "ملاحظة"


def test_recorded_return_is_locked(db):
    with db_engine.db_session() as s:
        cust = _customer(s)
        inv = _invoice(s, cust.id, "INV-G-0002")
        ret = SalesReturn(
            return_number="RET-G-0001", invoice_id=inv.id, customer_id=cust.id,
            return_date="2026-01-09", total_amount=10.0, total_qty_kg=1.0, reason="تالف",
            restock=False, status="RECORDED", created_by="test",
        )
        s.add(ret)
        s.flush()
        with pytest.raises(PermissionError):
            update_record(s, SPECS_BY_KEY["sales_returns"], ret, {"notes": "x"}, FINANCE)


def test_payments_cannot_be_deleted(db):
    """حذف تحصيل كان يترك invoice.paid_amount على حاله → ذمم بلا دفتر."""
    with db_engine.db_session() as s:
        cust = _customer(s)
        inv = _invoice(s, cust.id, "INV-G-0003")
        pay = SalesPayment(
            invoice_id=inv.id, amount=500.0, method="CASH", paid_at=datetime(2026, 1, 10, 9, 0),
            received_by="acc",
        )
        s.add(pay)
        s.flush()
        with pytest.raises(PermissionError):
            delete_record(s, SPECS_BY_KEY["sales_payments"], pay, ADMIN, force=True)
        assert SPECS_BY_KEY["sales_payments"].no_delete is True
        assert SPECS_BY_KEY["supplier_payments"].no_delete is True


def test_simulated_receipt_never_reaches_the_ledger(db):
    from pluto_scada.services.inventory_service import create_raw_material_receipt

    with db_engine.db_session() as s:
        mat = _material(s, "ذرة محاكاة", "MT-SIM-1")
        supplier_id = _supplier(s)
        create_raw_material_receipt(
            s, supplier_id=supplier_id, material_id=mat.id, gross_weight_kg=1100.0,
            tare_weight_kg=100.0, unit_price_per_kg=10.0, is_simulated=True, username="test",
        )
        assert s.scalar(
            select(func.count(JournalEntry.id)).where(JournalEntry.source_type == "GOODS_RECEIPT")
        ) == 0


def test_simulated_batch_never_reaches_the_ledger(db):
    from pluto_scada.services.inventory_service import (
        consume_for_completed_batch,
        create_raw_material_receipt,
    )

    with db_engine.db_session() as s:
        mat = _material(s, "خامة محاكاة", "MT-SIM-2")
        rv = _recipe(s, material_id=mat.id, code="RC-SIM")
        supplier_id = _supplier(s)
        create_raw_material_receipt(
            s, supplier_id=supplier_id, material_id=mat.id, gross_weight_kg=2100.0,
            tare_weight_kg=100.0, unit_price_per_kg=10.0,
            username="test",
        )
        batch = ProductionBatch(
            batch_uid="SIM-1", batch_number="SIM-B-1", recipe_id=rv.recipe_id, recipe_version_id=rv.id,
            target_weight_kg=1000.0, actual_output_weight_kg=1000.0, production_date="2026-01-03",
            status="COMPLETED", is_simulated=True, started_at=datetime(2026, 1, 3, 8, 0),
        )
        s.add(batch)
        s.flush()
        assert consume_for_completed_batch(s, batch)["posted"] is True
        assert s.scalar(
            select(func.count(JournalEntry.id)).where(JournalEntry.source_type == "BATCH_COST")
        ) == 0


def test_batch_cost_does_not_take_conversion_out_of_raw_inventory(db):
    """Dr 1210 / Cr 1200 = تكلفة الخامات فقط — لا عمالة ولا كهرباء من رصيد الخامات."""
    from pluto_scada.services.inventory_service import (
        consume_for_completed_batch,
        create_raw_material_receipt,
    )

    with db_engine.db_session() as s:
        mat = _material(s, "خامة تكلفة", "MT-COST-1", cost=10.0)
        rv = _recipe(s, material_id=mat.id, code="RC-COST")
        supplier_id = _supplier(s)
        create_raw_material_receipt(
            s, supplier_id=supplier_id, material_id=mat.id, gross_weight_kg=2100.0,
            tare_weight_kg=100.0, unit_price_per_kg=10.0, username="test",
        )
        batch = ProductionBatch(
            batch_uid="COST-1", batch_number="COST-B-1", recipe_id=rv.recipe_id, recipe_version_id=rv.id,
            target_weight_kg=1000.0, actual_output_weight_kg=1000.0, production_date="2026-01-04",
            status="COMPLETED", is_simulated=False, started_at=datetime(2026, 1, 4, 8, 0),
        )
        s.add(batch)
        s.flush()
        result = consume_for_completed_batch(s, batch)
        materials_cost = round(sum(i["cost"] for i in result["consumed_items"]), 2)

        entry = s.scalar(
            select(JournalEntry).where(
                JournalEntry.source_type == "BATCH_COST", JournalEntry.source_id == batch.id
            )
        )
        assert entry is not None
        lines = {line.account_code: (line.debit, line.credit) for line in entry.lines}
        assert lines["1210"][0] == pytest.approx(materials_cost)
        assert lines["1200"][1] == pytest.approx(materials_cost)
        assert set(lines) == {"1210", "1200"}
