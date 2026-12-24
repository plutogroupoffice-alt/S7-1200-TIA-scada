"""2.9.5 — كشف استهلاك خامات العميل في فترة (مربّعات اختيار الخامات + التاريخ).

المطلوب كان: في كشف حساب العميل/المورد أقدر أختار «كشف خامات»، ثم أحدّد الخامات، وأضبط
الفترة، ويُطبع استهلاك العميل لكل خامة من **سجل الباتشات الفعلي المسلَّم له** — لا تقدير.

الخصائص المُختبَرة:
1. القسم موجود في كتالوج الأقسام (فتظهر مربّعاته في الواجهة تلقائياً).
2. تحديد خامة واحدة يطبعها ويستبعد غيرها.
3. الفترة تحكم الأرقام: خارج الفترة ⇒ لا صفوف.
4. الإجمالي المطبوع = مجموع المسحوبات الفعلية من السجل (لا رقم مُخترع).
5. مسار «خامات العميل المتاحة» يعطي الكميات وعدد الباتشات لكل خامة.
6. كشف المورد لا يدّعي استهلاكاً لا يخصّه.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.main import app
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.services import party_statement


def _seed_year(session) -> None:
    """يبني عميلاً وخامتين وبعض المسحوبات الفعلية في تواريخ معروفة (بلا الاعتماد على العرض)."""
    from pluto_scada.db.models import (
        Customer,
        CustomerMaterial,
        CustomerMaterialIssue,
        Material,
        TollWorkOrder,
    )

    mat_a = Material(code="M-A", name="خامة ألف", unit="KG")
    mat_b = Material(code="M-B", name="خامة باء", unit="KG")
    session.add_all([mat_a, mat_b])
    session.flush()
    cust = Customer(code="C-TEST", name="عميل الاختبار")
    session.add(cust)
    session.flush()
    cma = CustomerMaterial(customer_id=cust.id, material_id=mat_a.id, code="CA-1", name="خامة ألف", unit="KG")
    cmb = CustomerMaterial(customer_id=cust.id, material_id=mat_b.id, code="CB-1", name="خامة باء", unit="KG")
    session.add_all([cma, cmb])
    session.flush()
    from pluto_scada.db.models import CustomerRecipe

    crecipe = CustomerRecipe(
        customer_id=cust.id, code="CR-TEST", name="تركيبة العميل", batch_size_kg=1000, fee_per_ton=250, is_active=True
    )
    session.add(crecipe)
    session.flush()
    wo = TollWorkOrder(
        order_number="TWO-TEST-1",
        customer_id=cust.id,
        customer_recipe_id=crecipe.id,
        qty_required_kg=1000,
        status="PRODUCED",
    )
    session.add(wo)
    session.flush()
    from datetime import datetime

    rows = [
        (cma.id, "TB-A-1", 100.0, 101.5, datetime(2026, 3, 5, 8, 0)),
        (cma.id, "TB-A-2", 200.0, 198.0, datetime(2026, 4, 10, 9, 0)),
        (cmb.id, "TB-B-1", 50.0, 50.25, datetime(2026, 3, 20, 10, 0)),
        (cma.id, "TB-A-3", 300.0, 300.0, datetime(2025, 12, 31, 23, 0)),  # خارج الفترة
    ]
    for cm_id, ref, planned, actual, issued in rows:
        session.add(
            CustomerMaterialIssue(
                toll_work_order_id=wo.id,
                customer_material_id=cm_id,
                batch_ref=ref,
                qty_theoretical_kg=planned,
                qty_actual_kg=actual,
                issued_at=issued,
            )
        )
    session.commit()
    return cust.id, mat_a.id, mat_b.id


@pytest.fixture()
def seeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    db_path = tmp_path / "stmt.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db_path)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    with db_engine.SessionLocal() as s:
        cid, mat_a, mat_b = _seed_year(s)
    client = TestClient(app)
    tok = client.post("/api/auth/login", json={"username": "accountant", "password": "Acc@2026"}).json()["access_token"]
    return {"c": client, "h": {"Authorization": f"Bearer {tok}"}, "cid": cid, "a": mat_a, "b": mat_b}


def _plain(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_section_is_offered_in_the_builder_catalog(seeded) -> None:
    keys = [s["key"] for s in party_statement.section_catalog("customer")]
    assert "materials_consumption" in keys, "القسم غير معروض في منشئ الكشف"
    label = next(s["label"] for s in party_statement.section_catalog("customer") if s["key"] == "materials_consumption")
    assert "استهلاك" in label


def test_only_selected_materials_are_printed(seeded) -> None:
    c, h = seeded["c"], seeded["h"]
    res = c.post(
        f"/api/parties/customers/{seeded['cid']}/statement",
        headers=h,
        json={
            "sections": ["materials_consumption"],
            "material_ids": [seeded["a"]],
            "date_from": "2026-03-01",
            "date_to": "2026-04-30",
            "material_detail": True,
        },
    )
    assert res.status_code == 200, res.text
    body = _plain(res.text)
    assert "خامة ألف" in body
    assert "خامة باء" not in body, "طُبعت خامة لم تُختَر"


def test_period_limits_the_numbers_and_the_total_is_the_real_sum(seeded) -> None:
    c, h = seeded["c"], seeded["h"]
    res = c.post(
        f"/api/parties/customers/{seeded['cid']}/statement",
        headers=h,
        json={
            "sections": ["materials_consumption"],
            "material_ids": [seeded["a"]],
            "date_from": "2026-03-01",
            "date_to": "2026-06-30",
            "material_detail": True,
        },
    )
    body = _plain(res.text)
    # 101.5 + 198.0 = 299.5 مستهلكاً فعلياً · 100 + 200 = 300 مطلوباً نظرياً
    assert "299.500" in body, body[:800]
    assert "TB-A-3" not in body, "باتش خارج الفترة تسرّب إلى التفصيل"
    assert "2025-12-31" not in body, "تاريخ خارج الفترة ظهر في الكشف"


def test_no_selection_means_all_materials(seeded) -> None:
    c, h = seeded["c"], seeded["h"]
    res = c.post(
        f"/api/parties/customers/{seeded['cid']}/statement",
        headers=h,
        json={"sections": ["materials_consumption"], "date_from": "2026-03-01", "date_to": "2026-06-30"},
    )
    body = _plain(res.text)
    assert "خامة ألف" in body and "خامة باء" in body


def test_empty_period_prints_an_honest_empty_line(seeded) -> None:
    c, h = seeded["c"], seeded["h"]
    res = c.post(
        f"/api/parties/customers/{seeded['cid']}/statement",
        headers=h,
        json={"sections": ["materials_consumption"], "date_from": "2024-01-01", "date_to": "2024-01-31"},
    )
    assert res.status_code == 200
    assert "لا استهلاك خامات مسجَّل" in _plain(res.text)


def test_materials_options_endpoint_returns_counts(seeded) -> None:
    c, h = seeded["c"], seeded["h"]
    res = c.get(
        f"/api/parties/customers/{seeded['cid']}/materials-options?date_from=2026-03-01&date_to=2026-06-30",
        headers=h,
    )
    assert res.status_code == 200, res.text
    data = res.json()
    by_id = {m["material_id"]: m for m in data["materials"]}
    assert by_id[seeded["a"]]["actual_kg"] == pytest.approx(299.5)
    assert by_id[seeded["a"]]["batch_count"] == 2
    assert by_id[seeded["b"]]["batch_count"] == 1


def test_supplier_statement_does_not_claim_customer_consumption(seeded) -> None:
    from pluto_scada.db.models import Supplier

    with db_engine.SessionLocal() as s:
        sup = Supplier(code="S-TEST", name="مورد الاختبار")
        s.add(sup)
        s.commit()
        sid = sup.id
    res = seeded["c"].post(
        f"/api/parties/suppliers/{sid}/statement",
        headers=seeded["h"],
        json={"sections": ["materials_consumption"]},
    )
    assert res.status_code == 200, res.text
    body = _plain(res.text)
    # لا يُطبع أي ادّعاء استهلاك في كشف المورد: القسم غير متاح له أصلاً في الكتالوج
    assert "استهلاك الخامات" not in body, "كشف المورد ادّعى استهلاك خامات لا يخصّه"
    assert "لا ينطبق على كشف المورد" not in body or "استهلاك الخامات" not in body


def test_cross_customer_withdrawals_respect_all_filters_and_match_statement(seeded):
    c,h=seeded['c'],seeded['h']
    params=dict(date_from='2026-03-01',date_to='2026-04-30',customer_id=seeded['cid'],material_id=seeded['a'])
    data=c.get('/api/parties/customers/material-withdrawals',headers=h,params=params).json()
    row,=data['rows'];assert (row['customer_id'],row['actual_kg'],row['variance_kg'],row['batches'])==(seeded['cid'],299.5,-0.5,2)
    detail=c.get(f"/api/parties/customers/{seeded['cid']}/materials-options",headers=h,params=params).json()['materials']
    expected=next(m for m in detail if m['material_id']==seeded['a'])
    assert data['totals']['actual_kg']==expected['actual_kg'] and data['totals']['batches']==expected['batch_count']
    assert not c.get('/api/parties/customers/material-withdrawals',headers=h,params=dict(params,customer_id=999999)).json()['rows']
