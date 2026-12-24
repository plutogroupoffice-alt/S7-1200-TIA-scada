"""2.10.0 — مركز الفواتير: جدول واحد للقراءة، ونموذج واحد للكتابة.

المطلوب من المستخدم: «مكان واحد أطلع منه فاتورة لأي عميل — مصنع أو تصنيع للغيr —
وأحدّد فيه نوع الدفع (كاش/جزئي/آجل) ونوع المستند (فاتورة/مرتجع)، والجدول يكون واحداً
أفلتره أنا بالنوع والحالة والفترة.»

الخصائص المُختبَرة هنا:
1. كل مستند يظهر في الجدول **مرة واحدة بالضبط** (لا تكرار ولا سقوط).
2. إجماليات الجدول = إجماليات الجداول المصدر (لا رقم ثانٍ).
3. الفلترة تحدث في الخادم على النوع/نوع العميل/حالة الدفع/الفترة/البحث.
4. النموذج الواحد يُصدر: مبيعات كاش · مبيعات جزئي · مبيعات آجل · مرتجع · أجرة تصنيع.
5. الكاش يُسدَّد فعلاً (حالة PAID + سطر دفعة)، والآجل لا يُنشئ دفعة كاذبة.
6. «نوع العميل» حارس: لا فاتورة مبيعات على عميل تصنيع بالخطأ.
7. التصدير إكسل ملف حقيقي يحمل نفس صفوف الجدول المفلتر.
8. من لا يملك صلاحية المال لا يقرأ ولا يُصدر.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.main import app
from pluto_scada.runtime.scada_runtime import runtime_instance


def _seed(session):
    """عميل مصنع + عميل تصنيع + مستندات في الجداول الثلاثة (بلا اعتماد على بيانات العرض)."""
    from pluto_scada.db.models import Customer, SalesInvoice, SalesReturn, TollFeeInvoice

    plant = Customer(code="C-PLANT", name="عميل مصنع اختبار", customer_type="WHOLESALE")
    toll = Customer(code="C-TOLL", name="عميل تصنيع اختبار", customer_type="TOLL")
    session.add_all([plant, toll])
    session.flush()

    inv_paid = SalesInvoice(
        invoice_number="INV-T-1", customer_id=plant.id, invoice_date="2026-03-01",
        payment_terms="CASH", subtotal=1000.0, tax_amount=140.0, total=1140.0,
        paid_amount=1140.0, status="PAID", created_by="accountant",
    )
    inv_credit = SalesInvoice(
        invoice_number="INV-T-2", customer_id=plant.id, invoice_date="2026-04-10",
        payment_terms="CREDIT", due_date="2026-05-10", subtotal=2000.0, tax_amount=280.0,
        total=2280.0, paid_amount=0.0, status="CREDIT", created_by="accountant",
    )
    fee = TollFeeInvoice(
        invoice_number="TLF-T-1", customer_id=toll.id, invoice_date="2026-04-15",
        qty_kg=5000.0, fee_per_kg=250.0, subtotal=1250.0, tax_amount=0.0,
        total=1250.0, paid_amount=0.0, status="CREDIT", kind="FEE", created_by="accountant",
    )
    material = TollFeeInvoice(
        invoice_number="TLM-T-1", customer_id=toll.id, invoice_date="2026-05-02",
        qty_kg=800.0, fee_per_kg=15.0, subtotal=600.0, tax_amount=0.0,
        total=600.0, paid_amount=600.0, status="PAID", kind="MATERIAL", created_by="accountant",
    )
    ret = SalesReturn(
        return_number="RET-T-1", customer_id=plant.id, return_date="2026-05-20",
        total_amount=300.0, total_qty_kg=250.0, restock=True, status="RECORDED",
        created_by="accountant",
    )
    session.add_all([inv_paid, inv_credit, fee, material, ret])
    session.commit()
    return {
        "plant": plant.id,
        "toll": toll.id,
        "sales_total": round(1140.0 + 2280.0, 2),
        "toll_total": round(1250.0 + 600.0, 2),
        "returns_total": 300.0,
    }


@pytest.fixture()
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    db_path = tmp_path / "hub.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db_path)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    with db_engine.SessionLocal() as s:
        info = _seed(s)

    def login(user: str, pwd: str) -> dict:
        c = TestClient(app)
        tok = c.post("/api/auth/login", json={"username": user, "password": pwd}).json()["access_token"]
        return {"c": c, "h": {"Authorization": f"Bearer {tok}"}}

    acc = login("accountant", "Acc@2026")
    store = login("warehouse", "Store@2026")
    return {**info, "c": acc["c"], "h": acc["h"], "store_c": store["c"], "store_h": store["h"]}


# --------------------------------------------------------------------------- #
# القراءة: جدول واحد
# --------------------------------------------------------------------------- #
def test_every_document_appears_exactly_once(hub) -> None:
    res = hub["c"].get("/api/invoices", headers=hub["h"])
    assert res.status_code == 200, res.text
    body = res.json()
    numbers = [r["number"] for r in body["rows"]]
    assert sorted(numbers) == sorted(["INV-T-1", "INV-T-2", "TLF-T-1", "TLM-T-1", "RET-T-1"]), numbers
    assert len(numbers) == len(set(numbers)), "مستند مكرّر في الجدول"
    types = {r["number"]: r["doc_type"] for r in body["rows"]}
    assert types["INV-T-1"] == "SALES"
    assert types["TLF-T-1"] == "TOLL_FEE"
    assert types["TLM-T-1"] == "TOLL_MATERIAL"
    assert types["RET-T-1"] == "RETURN"


def test_totals_equal_the_source_tables(hub) -> None:
    body = hub["c"].get("/api/invoices", headers=hub["h"]).json()
    summary = body["summary"]
    assert summary["invoiced"] == pytest.approx(hub["sales_total"] + hub["toll_total"], abs=0.02)
    assert summary["returns"] == pytest.approx(hub["returns_total"], abs=0.02)
    assert summary["net"] == pytest.approx(hub["sales_total"] + hub["toll_total"] - hub["returns_total"], abs=0.02)
    assert summary["paid"] == pytest.approx(1140.0 + 600.0, abs=0.02)
    # 2.10.6 — المستحق = الصافي − المدفوع (لا الإجمالي − المدفوع).
    # كان الاختبار يتوقع 2280+1250 = 3530 أي أنه يقارن الإجمالي لا الصافي، فيُثبّت
    # الخطأ: المرتجع (300) كان يُخصم من الصافي ولا يُخصم من المستحق، فتصير المعادلة
    # المدفوع + المستحق = الإجمالي بينما الصافي أقل بـ300 — دفتران لا يتقابلان.
    assert summary["outstanding"] == pytest.approx(summary["net"] - summary["paid"], abs=0.02)
    assert summary["outstanding"] == pytest.approx((3420.0 + 1850.0 - 300.0) - (1140.0 + 600.0), abs=0.02)
    # المعادلة المحاسبية التي يجب أن تُقفل دائماً مهما تغيّرت البيانات
    assert summary["paid"] + summary["outstanding"] == pytest.approx(summary["net"], abs=0.02)
    assert summary["count"] == 5


def test_filters_are_applied_by_the_server(hub) -> None:
    c, h = hub["c"], hub["h"]
    only_returns = c.get("/api/invoices", headers=h, params={"doc_type": "RETURN"}).json()
    assert [r["number"] for r in only_returns["rows"]] == ["RET-T-1"]

    only_toll = c.get("/api/invoices", headers=h, params={"customer_type": "TOLL"}).json()
    assert {r["number"] for r in only_toll["rows"]} == {"TLF-T-1", "TLM-T-1"}

    open_docs = c.get("/api/invoices", headers=h, params={"pay_status": "OPEN"}).json()
    assert {r["number"] for r in open_docs["rows"]} == {"INV-T-2", "TLF-T-1"}

    period = c.get("/api/invoices", headers=h, params={"date_from": "2026-04-01", "date_to": "2026-04-30"}).json()
    assert {r["number"] for r in period["rows"]} == {"INV-T-2", "TLF-T-1"}

    searched = c.get("/api/invoices", headers=h, params={"q": "TLM"}).json()
    assert [r["number"] for r in searched["rows"]] == ["TLM-T-1"]

    # المجاميع تحترم الفلتر — لا رقم ثابت فوق الجدول
    assert only_toll["summary"]["invoiced"] == pytest.approx(hub["toll_total"], abs=0.02)
    assert only_returns["summary"]["net"] == pytest.approx(-hub["returns_total"], abs=0.02)


def test_customer_dropdown_is_split_by_type(hub) -> None:
    rows = hub["c"].get("/api/invoices/customers", headers=hub["h"]).json()
    by_code = {r["code"]: r["customer_type"] for r in rows}
    assert by_code["C-PLANT"] == "PLANT"
    assert by_code["C-TOLL"] == "TOLL"


# --------------------------------------------------------------------------- #
# الكتابة: نموذج واحد
# --------------------------------------------------------------------------- #
def _sales_payload(hub, **over) -> dict:
    payload = {
        "customer_id": hub["plant"],
        "customer_type": "PLANT",
        "doc_type": "SALES",
        "payment_mode": "CASH",
        "payment_method": "CASH",
        "tax_rate": 0,
        "lines": [{"description": "منتج تام اختبار", "qty_kg": 100, "unit_price": 10}],
    }
    payload.update(over)
    return payload


def test_cash_invoice_is_collected_fully(hub) -> None:
    res = hub["c"].post("/api/invoices", headers=hub["h"], json=_sales_payload(hub))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["doc_type"] == "SALES"
    assert body["total"] == pytest.approx(1000.0, abs=0.02)
    assert body["collected"] == pytest.approx(1000.0, abs=0.02)
    assert body["remaining"] == pytest.approx(0.0, abs=0.02)

    table = hub["c"].get("/api/invoices", headers=hub["h"], params={"q": body["number"]}).json()
    row = table["rows"][0]
    assert row["pay_status"] == "PAID"
    assert row["can_pay"] is False


def test_partial_invoice_keeps_the_remainder_open(hub) -> None:
    res = hub["c"].post(
        "/api/invoices", headers=hub["h"], json=_sales_payload(hub, payment_mode="PARTIAL", paid_now=250)
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["collected"] == pytest.approx(250.0, abs=0.02)
    assert body["remaining"] == pytest.approx(750.0, abs=0.02)
    row = hub["c"].get("/api/invoices", headers=hub["h"], params={"q": body["number"]}).json()["rows"][0]
    assert row["pay_status"] == "PARTIAL"
    assert row["can_pay"] is True


def test_credit_invoice_creates_no_fake_payment(hub) -> None:
    res = hub["c"].post("/api/invoices", headers=hub["h"], json=_sales_payload(hub, payment_mode="CREDIT"))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["collected"] == 0
    row = hub["c"].get("/api/invoices", headers=hub["h"], params={"q": body["number"]}).json()["rows"][0]
    assert row["pay_status"] == "CREDIT"
    assert row["paid"] == 0


def test_return_from_the_same_form_creates_a_credit_note(hub) -> None:
    payload = {
        "customer_id": hub["plant"],
        "customer_type": "PLANT",
        "doc_type": "RETURN",
        "return_reason": "بضاعة تالفة",
        "restock": True,
        "lines": [{"description": "مرتجع اختبار", "qty_kg": 20, "unit_price": 10}],
    }
    res = hub["c"].post("/api/invoices", headers=hub["h"], json=payload)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["doc_type"] == "RETURN"
    assert body["total"] == pytest.approx(200.0, abs=0.02)
    row = hub["c"].get("/api/invoices", headers=hub["h"], params={"q": body["number"]}).json()["rows"][0]
    assert row["is_return"] is True
    assert row["remaining"] == 0


def test_toll_fee_invoice_from_the_same_form(hub) -> None:
    payload = {
        "customer_id": hub["toll"],
        "customer_type": "TOLL",
        "doc_type": "TOLL_FEE",
        "payment_mode": "CREDIT",
        "fee_per_kg": 300,
        "tax_rate": 0,
        "lines": [{"qty_kg": 1000, "unit_price": 300}],
    }
    res = hub["c"].post("/api/invoices", headers=hub["h"], json=payload)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["doc_type"] == "TOLL_FEE"
    assert body["total"] == pytest.approx(300000.0, abs=0.5)


def test_material_invoice_without_unbilled_supplies_is_refused_honestly(hub) -> None:
    payload = {
        "customer_id": hub["toll"],
        "customer_type": "TOLL",
        "doc_type": "TOLL_MATERIAL",
        "material_id": 999999,
    }
    res = hub["c"].post("/api/invoices", headers=hub["h"], json=payload)
    assert res.status_code == 400
    assert "لا توجد" in res.json()["detail"]


def test_customer_type_is_a_guard(hub) -> None:
    res = hub["c"].post(
        "/api/invoices",
        headers=hub["h"],
        json=_sales_payload(hub, customer_id=hub["toll"], customer_type="PLANT"),
    )
    assert res.status_code == 400
    assert "عميل تصنيع" in res.json()["detail"]


# --------------------------------------------------------------------------- #
# التصدير والصلاحيات
# --------------------------------------------------------------------------- #
def test_export_is_a_real_filtered_workbook(hub) -> None:
    from openpyxl import load_workbook

    res = hub["c"].get("/api/invoices/export.xlsx", headers=hub["h"], params={"customer_type": "TOLL"})
    assert res.status_code == 200, res.text
    assert res.content[:2] == b"PK", "ليس ملف xlsx"
    wb = load_workbook(io.BytesIO(res.content))
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assert headers[:4] == ["رقم المستند", "نوع المستند", "نوع العميل", "العميل"]
    exported = [
        ws.cell(row=r, column=1).value
        for r in range(2, ws.max_row + 1)
        if (ws.cell(row=r, column=1).value or "").count("-") >= 2
    ]
    assert set(exported) == {"TLF-T-1", "TLM-T-1"}


def test_no_money_permission_means_no_hub(hub) -> None:
    assert hub["store_c"].get("/api/invoices", headers=hub["store_h"]).status_code == 403
    res = hub["store_c"].post("/api/invoices", headers=hub["store_h"], json=_sales_payload(hub))
    assert res.status_code == 403


def test_sales_permission_cannot_issue_a_toll_invoice(hub) -> None:
    """فصل الصلاحيات: من يملك مال المبيعات فقط لا يُصدر فاتورة أجرة تصنيع."""
    from fastapi import HTTPException

    from pluto_scada.api.deps import AuthContext
    from pluto_scada.api.invoices_routes import _require

    # نموذج الأدوار الخمسة: لا دور باسم "sales" — المحاسب يملك sales.manage بلا toll.manage
    # إلا إذا أُضيفت له صراحةً، وهذا بالضبط ما نتحقق منه.
    ctx = AuthContext(
        user_id=9,
        username="accountant",
        full_name="مالك المبيعات فقط",
        role_code="accountant",
        role_name_ar="المحاسب",
        permissions={"sales.manage"},
    )
    with pytest.raises(HTTPException) as exc:
        _require(ctx, "toll.manage", "TOLL_FEE")
    assert exc.value.status_code == 403
    assert "toll.manage" in exc.value.detail
