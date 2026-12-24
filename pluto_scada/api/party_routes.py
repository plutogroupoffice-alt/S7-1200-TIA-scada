"""واجهة «ملف الطرف» الموحّدة — مصدر واحد لأرصدة العملاء والموردين وكشوفهم.

كل الشاشات (المخزن، المبيعات، المشتريات، التصنيع لدى الغير، المصروفات) تقرأ من هنا،
فلا يختلف رصيد العميل بين شاشة وأخرى ولا يوجد كشفان برقمين مختلفين.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm
from pluto_scada.services import party_service

router = APIRouter(prefix="/api/parties", tags=["Parties — ملف الطرف الموحّد"])

CUSTOMER_READ_PERMS = ("party.view", "customer.manage", "sales.manage", "toll.invoice", "report.financial")
SUPPLIER_READ_PERMS = ("party.view", "customer.manage", "purchase.view", "purchase.manage", "report.financial")

CUSTOMER_READ = require_any_perm(*CUSTOMER_READ_PERMS)
SUPPLIER_READ = require_any_perm(*SUPPLIER_READ_PERMS)


@router.get("/directory")
def party_directory(ctx: AuthContext = Depends(require_any_perm(*CUSTOMER_READ_PERMS, *SUPPLIER_READ_PERMS)),
                    session: Session = Depends(get_db)):
    rows = []
    for kind, perms, directory in (("customer", CUSTOMER_READ_PERMS, party_service.customers_directory),
                                   ("supplier", SUPPLIER_READ_PERMS, party_service.suppliers_directory)):
        if ctx.permissions.intersection(perms):
            rows.extend({**r, "kind": kind, "party_key": f"{kind}:{r['id']}"} for r in directory(session))
    return sorted(rows, key=lambda r: (r["name"], r["party_key"]))


@router.get("/customers")
def customers_directory(_ctx: AuthContext = Depends(CUSTOMER_READ), session: Session = Depends(get_db)):
    """قائمة العملاء بأرصدتهم — الرقم المعتمد في كل الشاشات."""
    return party_service.customers_directory(session)


@router.get("/suppliers")
def suppliers_directory(_ctx: AuthContext = Depends(SUPPLIER_READ), session: Session = Depends(get_db)):
    """قائمة الموردين بمستحقاتهم (استلامات − دفعات)."""
    return party_service.suppliers_directory(session)


@router.get("/customers/{customer_id}/account")
def customer_account(
    customer_id: int,
    date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    _ctx: AuthContext = Depends(CUSTOMER_READ),
    session: Session = Depends(get_db),
):
    """ملف العميل: الرصيد + كشف الحساب الموحّد + المستندات + أرصدة خاماته."""
    try:
        return party_service.customer_account(session, customer_id, date_from, date_to)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/suppliers/{supplier_id}/account")
def supplier_account(
    supplier_id: int,
    date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    _ctx: AuthContext = Depends(SUPPLIER_READ),
    session: Session = Depends(get_db),
):
    try:
        return party_service.supplier_account(session, supplier_id, date_from, date_to)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/duplicates")
def duplicate_parties(
    kind: str = Query(default="customer", pattern="^(customer|supplier)$"),
    name: str = "",
    phone: Optional[str] = None,
    tax_info: Optional[str] = None,
    exclude_id: Optional[int] = None,
    _ctx: AuthContext = Depends(require_any_perm("customer.manage", "purchase.manage", "inventory.manage")),
    session: Session = Depends(get_db),
):
    """كشف التكرار قبل التسجيل (اسم/هاتف/رقم ضريبي)."""
    return party_service.find_duplicates(session, kind, name, phone, tax_info, exclude_id)


@router.get("/search")
def search_parties(
    kind: str = Query(default="customer", pattern="^(customer|supplier)$"),
    q: str = "",
    _ctx: AuthContext = Depends(CUSTOMER_READ),
    session: Session = Depends(get_db),
):
    return party_service.search_parties(session, kind, q)


# --------------------------------------------------------------------------- #
# منشئ كشف الحساب المطبوع — المستخدم يختار كل شيء: الفترة، الأقسام، الترتيب،
# الرصيد الافتتاحي، التجميع الشهري، الملاحظات، التوقيعات، والختم.
# الأرقام تُحسب من party_service فقط؛ الخيارات تغيّر العرض لا الحساب.
# --------------------------------------------------------------------------- #
class StatementSpec(BaseModel):
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    sections: Optional[list[str]] = None
    sort: str = "asc"  # asc | desc
    group_by: str = ""  # "" | "month"
    hide_zero: bool = False
    show_opening: bool = True
    show_running: bool = True
    show_details: bool = True
    decimals: int = 2
    currency: Optional[str] = None
    title: Optional[str] = None
    notes: Optional[str] = None
    footer_note: Optional[str] = None
    signatures: Optional[list[str]] = None
    show_signatures: bool = True
    stamp: Optional[str] = None
    watermark: bool = False
    watermark_text: Optional[str] = None
    compact: bool = False
    # 2.9.5 — كشف استهلاك خامات العميل في فترة (من الباتشات الفعلية المسلَّمة)
    material_ids: Optional[list[int]] = None
    material_from: Optional[str] = None
    material_to: Optional[str] = None
    material_detail: bool = True


def _statement_response(kind: str, party_id: int, spec: StatementSpec, session: Session):
    from fastapi.responses import HTMLResponse

    from pluto_scada.services import party_statement

    try:
        html = party_statement.build_statement_html(session, kind, party_id, spec.model_dump())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return HTMLResponse(
        content=html,
        headers={
            # لا تُحفظ نسخة قديمة في كاش المتصفح: كل طبعة تُبنى من البيانات اللحظية
            "Cache-Control": "no-store",
            "Content-Disposition": f'inline; filename="statement-{kind}-{party_id}.html"',
        },
    )


@router.post("/customers/{customer_id}/statement")
def print_customer_statement(
    customer_id: int,
    spec: StatementSpec,
    _ctx: AuthContext = Depends(CUSTOMER_READ),
    session: Session = Depends(get_db),
):
    """كشف حساب العميل المطبوع حسب اختيارات المستخدم (A4 عربي)."""
    return _statement_response("customer", customer_id, spec, session)


@router.post("/suppliers/{supplier_id}/statement")
def print_supplier_statement(
    supplier_id: int,
    spec: StatementSpec,
    _ctx: AuthContext = Depends(SUPPLIER_READ),
    session: Session = Depends(get_db),
):
    """كشف حساب المورد المطبوع حسب اختيارات المستخدم (A4 عربي)."""
    return _statement_response("supplier", supplier_id, spec, session)


@router.get("/customers/{customer_id}/materials-options")
def customer_materials_options(
    customer_id: int,
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    _ctx: AuthContext = Depends(CUSTOMER_READ),
    session: Session = Depends(get_db),
):
    """2.9.5 — الخامات التي للعميل حركة استهلاك فعلية عليها في الفترة.

    تُغذّي مربّعات الاختيار في منشئ كشف الحساب: الأدمن/المحاسب يرى **فقط** الخامات
    التي لها أثر حقيقي في السجل، مع عدد الباتشات والكمية، فلا يطبع صنفاً فارغاً.
    """
    from pluto_scada.services import party_statement

    rows = party_statement.customer_material_options(session, customer_id, date_from, date_to)
    return {"customer_id": customer_id, "materials": rows, "count": len(rows)}


@router.get("/statement-sections")
def statement_sections(
    kind: str = Query(default="customer", pattern="^(customer|supplier)$"),
    _ctx: AuthContext = Depends(require_any_perm(*CUSTOMER_READ_PERMS, *SUPPLIER_READ_PERMS)),
):
    """قائمة الأقسام المتاحة في منشئ الكشف (لتُبنى الواجهة من مصدر واحد)."""
    from pluto_scada.services import party_statement

    return {
        "kind": kind,
        "sections": party_statement.section_catalog(kind),
        "defaults": party_statement.default_sections(kind),
    }


@router.get("/customers/material-withdrawals")
def material_withdrawals_across_customers(
    material_id: Optional[int] = None, customer_id: Optional[int] = None,
    date_from: Optional[date] = None, date_to: Optional[date] = None,
    _ctx: AuthContext = Depends(CUSTOMER_READ), session: Session = Depends(get_db),
):
    from pluto_scada.services.party_statement import material_withdrawals

    if date_from and date_to and date_to < date_from:
        raise HTTPException(400, "نهاية الفترة تسبق بدايتها")
    return material_withdrawals(session, customer_id, material_id, str(date_from or ""), str(date_to or ""))


@router.get("/customers/material-consumption")
def customer_material_consumption(
    material_id: Optional[int] = None, customer_id: Optional[int] = None,
    date_from: Optional[date] = None, date_to: Optional[date] = None,
    delivery_status: Optional[str] = Query(default=None, pattern="^(IN_STOCK|PARTIAL|DELIVERED)$"),
    detail: bool = False, material_code: Optional[str] = None,
    _ctx: AuthContext = Depends(CUSTOMER_READ), session: Session = Depends(get_db),
):
    from pluto_scada.services.customer_consumption import consumption_details, consumption_summary

    if date_from and date_to and date_to < date_from:
        raise HTTPException(400, "نهاية الفترة تسبق بدايتها")
    rows = consumption_details(session, customer_id, material_id, str(date_from or ""), str(date_to or ""), delivery_status)
    if material_code is not None:
        rows = [r for r in rows if r["material_code"] == material_code]
    rows = rows if detail else consumption_summary(rows)
    return {"rows": rows, "count": len(rows)}


@router.get("/customers/consumption-timeseries")
def customer_consumption_timeseries(
    period: str = Query(default="day", pattern="^(day|week|month)$"),
    material_id: Optional[int] = None, customer_id: Optional[int] = None,
    recipe_name: Optional[str] = None,
    source: Optional[str] = Query(default=None, pattern="^(PLANT|CUSTOMER|UNKNOWN)$"),
    date_from: Optional[date] = None, date_to: Optional[date] = None,
    delivery_status: Optional[str] = Query(default=None, pattern="^(IN_STOCK|PARTIAL|DELIVERED)$"),
    _ctx: AuthContext = Depends(CUSTOMER_READ), session: Session = Depends(get_db),
):
    """معدلات استهلاك الخامات عبر الزمن: يومي / أسبوعي ISO / شهري — لكل عميل وخامة وملكية."""
    from pluto_scada.services.customer_consumption import consumption_details, consumption_timeseries

    if date_from and date_to and date_to < date_from:
        raise HTTPException(400, "نهاية الفترة تسبق بدايتها")
    details = consumption_details(
        session, customer_id, material_id,
        str(date_from or ""), str(date_to or ""), delivery_status,
    )
    if recipe_name is not None:
        details = [r for r in details if (r.get("recipe_name") or "") == recipe_name]
    if source:
        details = [r for r in details if r.get("source") == source]
    rows = consumption_timeseries(details, period)
    return {"period": period, "rows": rows, "count": len(rows)}
