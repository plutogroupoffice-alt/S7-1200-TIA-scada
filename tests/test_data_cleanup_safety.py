"""2.10.14 — لا حذف لبيانات المستخدم: معاينة أولاً، وتأكيد بالعدد.

الطلب: «البيانات متتهمنيش احذفها». فالضمانات التي تُثبتها هذه الاختبارات:

1. المعاينة لا تكتب شيئاً إطلاقاً.
2. لا حذف بلا `confirm` مطابق للعدد المعروض (409 وإعادة المعاينة).
3. لا يُحذف إلا ما هو **مُعلَن** كمُختلق: موسوم DEMO-YEAR أو معلّق على طرف غير موجود.
4. بيانات المستخدم الحقيقية (عميل، خامة، تركيبة، قيد) لا تُمسّ ولو كان الطلب صحيحاً.
5. المستند المُرحَّل بقيد يُعرض للمراجعة ولا يُحذف (الدفتر مُحصَّن).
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

    db = tmp_path / "cleanup.sqlite3"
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


def _admin(client: TestClient) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "Pluto@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _seed_demo_rows() -> None:
    """قاعدة «مستخدمة»: طرفان مُختلقان + فاتورة عليهما + عميل حقيقي."""
    from pluto_scada.db.models import Customer, SalesInvoice, Supplier

    s = db_engine.SessionLocal()
    sup = Supplier(code="SUP-0001", name="شركة النيل لتجارة الخامات", phone="01001234567", notes="DEMO-YEAR")
    demo_cus = Customer(
        code="CUS-0001", name="مزرعة الأمل لبيض المائدة", phone="01099887766",
        account_status="ACTIVE", notes="DEMO-YEAR",
    )
    real_cus = Customer(code="CUS-REAL", name="عميل المصنع الحقيقي", phone="0122", account_status="ACTIVE")
    s.add_all([sup, demo_cus, real_cus])
    s.commit()
    s.add(
        SalesInvoice(
            invoice_number="INV-DEMO", customer_id=demo_cus.id, subtotal=5000, tax_rate=0,
            tax_amount=0, total=5000, paid_amount=0, status="CREDIT",
            invoice_date="2026-05-01", created_by="tester", notes="DEMO-YEAR",
        )
    )
    s.commit()
    s.close()


def _count(table: str, where: str = "") -> int:
    s = db_engine.SessionLocal()
    sql = f"select count(*) from {table}" + (f" where {where}" if where else "")
    v = s.execute(text(sql)).scalar()
    s.close()
    return int(v)


def test_preview_writes_nothing(api):
    _seed_demo_rows()
    h = _admin(api)
    before = (_count("customers"), _count("suppliers"), _count("sales_invoices"))

    r = api.get("/api/system/data-cleanup/preview", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total_removable"] == 3
    assert (data["total_removable"], data["total_needs_review"]) == (3, 0)
    assert (_count("customers"), _count("suppliers"), _count("sales_invoices")) == before


def test_apply_requires_matching_confirmation(api):
    _seed_demo_rows()
    h = _admin(api)

    missing = api.post("/api/system/data-cleanup/apply", headers=h, json={"dry_run": False})
    assert missing.status_code == 409
    wrong = api.post("/api/system/data-cleanup/apply", headers=h, json={"dry_run": False, "confirm": 99})
    assert wrong.status_code == 409
    # ولم يُحذف شيء
    assert _count("customers") == 2


def test_dry_run_never_deletes(api):
    _seed_demo_rows()
    h = _admin(api)
    r = api.post("/api/system/data-cleanup/apply", headers=h, json={"dry_run": True})
    assert r.status_code == 200
    assert r.json()["applied"] is False
    assert _count("customers") == 2


def test_confirmed_cleanup_removes_only_invented_rows(api):
    _seed_demo_rows()
    h = _admin(api)
    data = api.get("/api/system/data-cleanup/preview", headers=h).json()

    r = api.post(
        "/api/system/data-cleanup/apply",
        headers=h,
        json={"dry_run": False, "confirm": data["total_removable"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["deleted_count"] == 3

    assert _count("suppliers") == 0
    assert _count("sales_invoices") == 0
    # العميل الحقيقي وبيانات المصنع باقية حرفياً
    assert _count("customers") == 1
    assert _count("customers", "name='عميل المصنع الحقيقي'") == 1
    assert _count("materials") == 16
    assert _count("recipes") == 3
    assert _count("spare_parts") == 17
    assert _count("users") == 5


def test_cleanup_is_audited(api):
    _seed_demo_rows()
    h = _admin(api)
    data = api.get("/api/system/data-cleanup/preview", headers=h).json()
    api.post(
        "/api/system/data-cleanup/apply",
        headers=h,
        json={"dry_run": False, "confirm": data["total_removable"]},
    )
    s = db_engine.SessionLocal()
    row = s.execute(text("select new_value from audit_logs where action='DATA_CLEANUP_APPLIED'")).scalar()
    s.close()
    assert row and "مزرعة الأمل" in row


def test_posted_invoice_is_held_for_review_not_deleted(api):
    """الدفتر مُحصَّن: فاتورة مُرحَّلة تبقى وتُعرض للمراجعة."""
    from pluto_scada.db.models import JournalEntry

    _seed_demo_rows()
    h = _admin(api)
    s = db_engine.SessionLocal()
    inv_id = s.execute(text("select id from sales_invoices")).scalar()
    s.add(
        JournalEntry(
            entry_number="JV-D", entry_date="2026-05-01", description="قيد فاتورة مُختلقة",
            total_debit=5000, total_credit=5000, source_type="SALES_INVOICE",
            source_id=inv_id, created_by="tester",
        )
    )
    s.commit()
    s.close()

    data = api.get("/api/system/data-cleanup/preview", headers=h).json()
    assert data["total_needs_review"] >= 1
    group = next(g for g in data["groups"] if g["kind"] == "sales_invoices")
    assert group["rows"][0]["posted"] is True
    assert "مُرحَّل" in group["rows"][0]["reason_ar"]


def test_empty_database_reports_clean(api):
    h = _admin(api)
    data = api.get("/api/system/data-cleanup/preview", headers=h).json()
    assert data["empty"] is True
    assert data["summary_ar"] == "لا توجد بيانات مُختلقة — القاعدة نظيفة"


def test_cleanup_requires_admin_permission(api):
    _seed_demo_rows()
    r = api.post("/api/auth/login", json={"username": "accountant", "password": "Acc@2026"})
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert api.get("/api/system/data-cleanup/preview", headers=headers).status_code == 403
