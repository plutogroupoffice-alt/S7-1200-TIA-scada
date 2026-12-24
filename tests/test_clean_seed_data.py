"""المراجعة النهائية لبيانات التأسيس — قاعدة جديدة يجب أن تكون نظيفة ومتوازنة.

2.10.13 أزال ثلاثة مصادر لتلوّث البيانات:

1. `main.py` كان يزرع في الخلفية «سنة كاملة» مُختلقة (موردون وعملاء بأسماء
   وهمية، فواتير، رواتب، توقفات معدات) موسومة DEMO-YEAR.
2. `install_seed_template` كان ينسخ `demo_year.db` فوق قاعدة التثبيت الجديد
   قبل فتح أي اتصال.
3. `demo_seed.py` كان يُنشئ موردين وعملاء بأسماء أشخاص وأرقام هواتف مخترعة.

هذه الاختبارات تُثبِّت الحالة النظيفة: كتالوج فقط، وكل رقم في الدفاتر يقابله
مخزون حقيقي.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada.db import engine as db_engine
from pluto_scada.main import app


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "clean.sqlite3"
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


def _scalar(sql: str) -> float:
    s = db_engine.SessionLocal()
    v = s.execute(text(sql)).scalar()
    s.close()
    return round(float(v or 0.0), 2)


def _count(table: str) -> int:
    s = db_engine.SessionLocal()
    v = s.execute(text(f"select count(*) from {table}")).scalar()
    s.close()
    return int(v)


# --------------------------------------------------------------------------- #
# 1) لا بيانات مُختلقة
# --------------------------------------------------------------------------- #
def test_no_invented_suppliers_or_customers(api):
    """المصنع يضيف مورّديه وعملاءه الحقيقيين — البذرة لا تخترع أسماء."""
    assert _count("suppliers") == 0
    assert _count("customers") == 0
    # ولا خامة مربوطة بمورد وهمي
    assert _count("materials where supplier_id is not null") == 0


def test_no_demo_year_marker_or_documents(api):
    """لا وسم بيانات عرض ولا مستندات لم تحدث."""
    s = db_engine.SessionLocal()
    markers = s.execute(
        text("select count(*) from system_settings where key in ('demo_dataset_version','demo_seed_version')")
    ).scalar()
    s.close()
    # وسم الكتالوج مقبول، ووسم «سنة العرض» مرفوض لأنه يعني وجود مستندات مُختلقة
    s = db_engine.SessionLocal()
    year_marker = s.execute(
        text("select count(*) from system_settings where key='demo_dataset_version'")
    ).scalar()
    s.close()
    assert year_marker == 0
    for table in ("sales_invoices", "purchase_orders", "production_batches", "journal_entries"):
        if table == "journal_entries":
            continue
        assert _count(table) == 0, f"{table} يجب أن يبدأ فارغاً"


def test_only_opening_entries_in_a_fresh_ledger(api):
    """قيود قاعدة جديدة: افتتاح الخامات + افتتاح قطع الغيار فقط، بتاريخ 2000-01-01."""
    s = db_engine.SessionLocal()
    rows = s.execute(
        text("select source_type, entry_date, count(*) from journal_entries group by 1,2")
    ).all()
    s.close()
    kinds = {r[0] for r in rows}
    assert kinds <= {"OPENING_BALANCE"}, kinds
    assert all(str(r[1]) == "2000-01-01" for r in rows)


# --------------------------------------------------------------------------- #
# 2) كل رقم في الدفاتر يقابله مخزون حقيقي
# --------------------------------------------------------------------------- #
def test_trial_balance_is_balanced(api):
    debit = _scalar("select coalesce(sum(debit),0) from journal_lines")
    credit = _scalar("select coalesce(sum(credit),0) from journal_lines")
    assert debit == credit == 634710.00


def test_raw_store_matches_ledger_1200(api):
    """16 خامة × 615,110.00 جنيه = رصيد 1200 حرفياً."""
    store = _scalar("select coalesce(sum(current_qty_kg * avg_cost_per_kg),0) from raw_material_stock")
    assert store == 615110.00
    assert _scalar("select coalesce(sum(debit-credit),0) from journal_lines where account_code='1200'") == store


def test_spare_store_matches_ledger_1215(api):
    """17 قطعة غيار × 19,600.00 جنيه = رصيد 1215 حرفياً (كان صفراً)."""
    store = _scalar("select coalesce(sum(quantity_on_hand * unit_price),0) from spare_parts")
    assert store == 19600.00
    assert _scalar("select coalesce(sum(debit-credit),0) from journal_lines where account_code='1215'") == store


def test_capital_matches_posted_assets(api):
    """رأس المال = الافتتاح المقيَّد، والأرباح المحتجزة تبقى صفراً في شركة لم تعمل بعد."""
    capital = _scalar("select coalesce(sum(credit-debit),0) from journal_lines where account_code='3000'")
    assert capital == 634710.00
    assert _scalar("select coalesce(sum(debit-credit),0) from journal_lines where account_code='3100'") == 0.0


def test_opening_balances_appear_as_opening_not_as_current_month(api):
    """الافتتاح بتاريخ 2000-01-01 لا بتاريخ اليوم: لا يُحمَّل على الشهر الحالي."""
    s = db_engine.SessionLocal()
    dates = [
        str(r[0])[:10]
        for r in s.execute(text("select created_at from inventory_transactions where reference_type='OPENING_BALANCE'"))
    ]
    s.close()
    assert len(dates) == 16
    assert set(dates) == {"2000-01-01"}


# --------------------------------------------------------------------------- #
# 3) الكتالوج نفسه متماسك
# --------------------------------------------------------------------------- #
def test_every_recipe_totals_exactly_one_ton(api):
    s = db_engine.SessionLocal()
    rows = s.execute(
        text(
            "select r.name, round(sum(ri.qty_per_ton_kg),3) "
            "from recipes r join recipe_versions rv on rv.recipe_id=r.id "
            "join recipe_items ri on ri.recipe_version_id=rv.id group by rv.id"
        )
    ).all()
    s.close()
    assert len(rows) == 3
    for name, total in rows:
        assert float(total) == 1000.0, f"{name} = {total}"


def test_no_negative_stock_anywhere(api):
    assert _count("raw_material_stock where current_qty_kg < 0") == 0
    assert _count("spare_parts where quantity_on_hand < 0") == 0


def test_store_value_never_drifts_from_ledger_after_issue(api):
    """صرف قطعة بعد التأسيس: 1215 ينقص بقيمتها بالضبط، لا أكثر ولا أقل."""
    from fastapi.testclient import TestClient as _TC  # noqa: F401

    r = api.post(
        "/api/auth/login", json={"username": "manager", "password": "Manager@2026"}
    )
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    s = db_engine.SessionLocal()
    pid, price = s.execute(text("select id, unit_price from spare_parts order by id limit 1")).one()
    s.close()

    before_store = _scalar("select coalesce(sum(quantity_on_hand * unit_price),0) from spare_parts")
    before_gl = _scalar("select coalesce(sum(debit-credit),0) from journal_lines where account_code='1215'")

    out = api.post(f"/api/spare-parts/{pid}/stock?txn_type=ISSUE", headers=headers, json={"qty": 2})
    assert out.status_code == 200, out.text

    after_store = _scalar("select coalesce(sum(quantity_on_hand * unit_price),0) from spare_parts")
    after_gl = _scalar("select coalesce(sum(debit-credit),0) from journal_lines where account_code='1215'")
    assert round(before_gl - after_gl, 2) == round(float(price) * 2, 2)
    assert after_store == after_gl


# --------------------------------------------------------------------------- #
# 4) تنقية قاعدة قائمة من البيانات التي لا مستند لها
# --------------------------------------------------------------------------- #
def test_untraceable_documents_are_removed_but_catalogue_is_kept(api):
    """مورد/عميل/فاتورة بلا مستند حقيقي تُحذف، والكتالوج والدفاتر السليمة تبقى."""
    from pluto_scada.db.models import Customer, JournalEntry, SalesInvoice, Supplier
    from pluto_scada.db.demo_dataset import purge_untraceable_data

    s = db_engine.SessionLocal()
    # سيناريو تثبيت قديم: طرف مُختلق، ثم فاتورة عليه، وقد يُحذف الطرف أولاً.
    sup = Supplier(code="SUP-0001", name="شركة النيل لتجارة الخامات", phone="01001234567")
    cust = Customer(code="CUS-0001", name="مزرعة الأمل لبيض المائدة", phone="01099887766",
                    account_status="ACTIVE")
    s.add_all([sup, cust])
    s.commit()
    s.add(
        SalesInvoice(
            invoice_number="INV-1", customer_id=cust.id, subtotal=10000, tax_rate=0,
            tax_amount=0, total=10000, paid_amount=0, status="CREDIT",
            invoice_date="2026-05-01", created_by="tester",
        )
    )
    s.commit()
    # قاعدة تثبيت قديم تحمل طرفاً مُختلقاً موسوماً DEMO-YEAR، والفاتورة عليه.
    s.execute(text("update customers set notes='DEMO-YEAR'"))
    s.execute(text("update suppliers set notes='DEMO-YEAR'"))
    s.commit()
    inv_id = s.execute(text("select id from sales_invoices")).scalar()
    s.add(
        JournalEntry(
            entry_number="JV-1", entry_date="2026-05-01", description="بيع بلا مستند",
            total_debit=10000, total_credit=10000, source_type="SALES_INVOICE",
            source_id=inv_id, created_by="tester",
        )
    )
    s.commit()

    out = purge_untraceable_data(s, log=lambda *_: None)
    s.commit()
    s.close()
    removed, blocked = out["removed"], out["blocked_posted"]

    assert removed.get("suppliers") == 1
    # العميل له فاتورة مُرحَّلة بقيد، والدفتر مُحصَّن ضد الحذف: يُترك العميل
    # بدل كسر الدفاتر، ويُبلَّغ عنه صراحةً.
    assert blocked.get("customers") == 1
    assert _count("suppliers") == 0
    # الكتالوج لم يُمسّ
    assert _count("materials") == 16
    assert _count("recipes") == 3
    assert _count("spare_parts") == 17
    # والدفاتر بقيت متوازنة بعد حذف القيد اليتيم
    debit = _scalar("select coalesce(sum(debit),0) from journal_lines")
    credit = _scalar("select coalesce(sum(credit),0) from journal_lines")
    assert debit == credit


def test_installed_database_probe_passes_and_detects_dirt(tmp_path):
    """سكربت فحص الدخان: يمرّ على قاعدة نظيفة، ويفشل على قاعدة فيها بيانات مُختلقة."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database

    db = tmp_path / "probe.db"
    config_patch = db
    old = config.DB_PATH
    try:
        config.DB_PATH = config_patch
        db_engine.reconfigure_engine(db)
        bootstrap_database()
    finally:
        config.DB_PATH = old

    script = Path(__file__).resolve().parents[1] / "tools" / "probe_clean_db.py"
    clean = subprocess.run([sys.executable, str(script), str(db)], capture_output=True, text=True)
    assert clean.returncode == 0, clean.stdout
    report = json.loads(clean.stdout.strip().splitlines()[-1])
    assert report["clean"] is True
    assert report["problems"] == []

    # نُدخل طرفاً مُختلقاً: الفحص يجب أن يفشل ويشرح السبب
    import sqlite3

    con = sqlite3.connect(db)
    con.execute(
        "insert into suppliers (code, name, phone, is_active, created_at) "
        "values ('SUP-0001','شركة النيل','0100',1,'2026-01-01 00:00:00')"
    )
    con.commit()
    con.close()
    dirty = subprocess.run([sys.executable, str(script), str(db)], capture_output=True, text=True)
    assert dirty.returncode == 1
    bad = json.loads(dirty.stdout.strip().splitlines()[-1])
    assert bad["clean"] is False
    assert any("suppliers" in p for p in bad["problems"])
