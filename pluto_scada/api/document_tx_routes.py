"""مستندات الحركات القابلة للطباعة (A4) — الدفعة الثانية.

كل مستند هنا يُطبع من الشاشة التي أنشأته بنفس أرقامها: أذون الاستلام، فواتير الموردين،
سندات التحصيل والصرف، المرتجعات، أوامر الصيانة، حركات المخزن، تيكت وزن الباتشة،
أوامر التصنيع لدى الغير، وكشف حساب المورد.

المبدأ الثابت: المستند يقرأ من قاعدة البيانات مباشرة (لا حساب ثانٍ)، ويحمل ترويسة المصنع
من الإعدادات، ولا يُتاح إلا لصلاحية الشاشة الأصلية.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.db.models import (
    Customer,
    InventoryTransaction,
    MaintenancePart,
    MaintenanceRecord,
    ProductionBatch,
    RawMaterialReceipt,
    SalesInvoice,
    SalesPayment,
    SalesReturn,
    SalesReturnItem,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    TollCollection,
    TollWorkOrder,
)
from pluto_scada.api.document_routes import _invoice_status_ar, _lines_unit_ar
from pluto_scada.services.finance_report_service import render_finance_html

router = APIRouter(prefix="/api", tags=["documents"])

STATUS_AR = {
    "APPROVED": "معتمد",
    "PENDING": "منتظر",
    "REJECTED": "مرفوض",
    "REVERSED": "معكوس",
    "CANCELLED": "ملغي",
    "RECORDED": "مسجَّل",
    "OPEN": "مفتوح",
    "CLOSED": "مغلق",
    "MATCHED": "مطابق",
    "UNMATCHED": "غير مطابق",
    "PRICE_VARIANCE": "فرق سعر",
    "QTY_VARIANCE": "فرق كمية",
    "OVER_RECEIPT": "زيادة استلام",
    "NO_ORDER": "بلا أمر شراء",
    "RECEIPT": "استلام",
    "BATCH_CONSUMPTION": "استهلاك باتشة",
    "ADJUSTMENT": "تسوية",
    "PHYSICAL_COUNT": "جرد فعلي",
    "REVERSAL": "عكس قيد",
    "COMPLETED": "مكتملة",
    "IN_PROGRESS": "جارية",
    "ABORTED": "ملغاة",
    "INCOMPLETE": "غير مكتملة",
    "RELEASED": "صادر للتنفيذ",
    "PRODUCED": "مُنتَج",
    "CASH": "نقدي",
    "BANK": "تحويل بنكي",
    "CHEQUE": "شيك",
    "CORRECTIVE": "إصلاحية",
    "PREVENTIVE": "وقائية",
    "EXTERNAL": "ورشة خارجية",
}
METHOD_AR = {"CASH": "نقدي", "BANK": "تحويل بنكي", "CHEQUE": "شيك"}


def _ar(code: Any) -> str:
    return STATUS_AR.get(str(code or "").upper(), str(code or ""))


def _factory(session: Session) -> dict[str, str]:
    from pluto_scada.services.finance_report_service import _factory as factory_info

    # لا نكتب بيانات مصنع من عندنا: ما لم يُدخله المستخدم يبقى فارغاً ويظهر «بلوتو جروب»
    return factory_info(session)


def _money(v: Any) -> float:
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _build(session: Session, title: str, subtitle: str, sections: list[dict[str, Any]]) -> HTMLResponse:
    return HTMLResponse(
        content=render_finance_html(
            title=title, subtitle=subtitle, sections=sections, factory=_factory(session)
        )
    )


# --------------------------------------------------------------------------- #
# 1) إذن استلام خامات (تذكرة الميزان)
# --------------------------------------------------------------------------- #
def _po_number(session, po_id) -> str:
    """رقم أمر الشراء من مُعرِّفه — الإذن يخزّن المُعرِّف لا العلاقة."""
    if not po_id:
        return "—"
    from pluto_scada.db.models import PurchaseOrder

    po = session.get(PurchaseOrder, int(po_id))
    return po.po_number if po is not None else "—"


@router.get("/documents/raw-receipt/{receipt_id}", response_class=HTMLResponse)
def raw_receipt_print(
    receipt_id: int,
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "inventory.manage", "purchase.view")),
    session: Session = Depends(get_db),
):
    r = session.get(RawMaterialReceipt, receipt_id)
    if r is None:
        raise HTTPException(status_code=404, detail="إذن الاستلام غير موجود")
    sections = [
        {
            "kind": "kv",
            "title": "بيانات الإذن",
            "items": [
                ("رقم الإذن", r.receipt_number),
                ("التاريخ", r.received_at.strftime("%Y-%m-%d %H:%M")),
                ("المورد", r.supplier.name if r.supplier else ""),
                ("هاتف المورد", getattr(r.supplier, "phone", None) or "—"),
                ("الخامة", r.material.name if r.material else ""),
                ("كود الخامة", getattr(r.material, "code", None) or "—"),
                ("رقم فاتورة المورد", r.supplier_invoice or "—"),
                # `RawMaterialReceipt` يحمل `purchase_order_id` فقط، بلا علاقة ORM باسم
                # `purchase_order` — فكان `getattr(..., "purchase_order", None)` يُرجع None
                # دائماً ويُطبع «—» في **كل** إذن استلام، فيصل المخزن ورقة لا تُربط بأمرها.
                ("أمر الشراء", _po_number(session, r.purchase_order_id)),
                ("رقم السيارة", r.vehicle_number or "—"),
                ("اسم السائق", r.driver_name or "—"),
                ("مكان التخزين", r.warehouse_location),
                ("الحالة", _ar(r.status)),
            ],
        },
        {
            "kind": "table",
            "title": "أوزان الميزان",
            "columns": ["الوزن القائم (كجم)", "وزن الفارغ (كجم)", "الصافي (كجم)", "سعر الكيلو", "القيمة"],
            "rows": [
                [
                    _money(r.gross_weight_kg),
                    _money(r.tare_weight_kg),
                    _money(r.net_weight_kg),
                    _money(r.unit_price_per_kg),
                    _money(r.total_value),
                ]
            ],
        },
    ]
    return _build(session, "إذن استلام خامات", f"{r.receipt_number} · {r.supplier.name if r.supplier else ''}", sections)


# --------------------------------------------------------------------------- #
# 2) فاتورة مورد
# --------------------------------------------------------------------------- #
@router.get("/documents/supplier-invoice/{invoice_id}", response_class=HTMLResponse)
def supplier_invoice_print(
    invoice_id: int,
    _ctx: AuthContext = Depends(require_any_perm("purchase.view", "purchase.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    inv = session.get(SupplierInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="فاتورة المورد غير موجودة")
    sections = [
        {
            "kind": "kv",
            "title": "بيانات الفاتورة",
            "items": [
                ("رقم الفاتورة", inv.invoice_number),
                ("التاريخ", inv.invoice_date.strftime("%Y-%m-%d")),
                ("المورد", inv.supplier.name if inv.supplier else ""),
                ("أمر الشراء", inv.po_number if getattr(inv, "po_number", None) else "—"),
                ("مطابقة الأصناف", _ar(inv.match_status)),
                ("ملاحظة المطابقة", inv.match_note or "—"),
                ("نسبة السماحية", f"{_money(inv.tolerance_pct)}%"),
                ("الحالة", _ar(inv.status)),
                ("أُنشئت بواسطة", inv.created_by or "—"),
                ("اعتُمدت بواسطة", inv.approved_by or "—"),
            ],
        },
        {
            "kind": "kv",
            "title": "الإجماليات",
            "items": [
                ("الإجمالي قبل الضريبة", _money(inv.subtotal)),
                (f"ضريبة {_money(inv.tax_rate):g}%", _money(inv.tax_amount)),
                ("الإجمالي", _money(inv.total)),
            ],
        },
    ]
    return _build(session, "فاتورة مورد", f"{inv.invoice_number} · {inv.supplier.name if inv.supplier else ''}", sections)


# --------------------------------------------------------------------------- #
# 3) سند صرف لمورد
# --------------------------------------------------------------------------- #
def _supplier_balance(session, supplier_id: int) -> tuple[float, float]:
    """(المستحق, المسدَّد) للمورد — نفس تعريف بطاقة المورد وشاشة الأستاذ.

    المستحق = مجموع قيم أذون الاستلام، والمسدَّد = مجموع سندات الصرف.
    """
    from sqlalchemy import func as _f

    from pluto_scada.db.models import RawMaterialReceipt, SupplierPayment as _SP

    received = session.scalar(
        select(_f.coalesce(_f.sum(RawMaterialReceipt.total_value), 0.0)).where(
            RawMaterialReceipt.supplier_id == supplier_id
        )
    )
    paid = session.scalar(
        select(_f.coalesce(_f.sum(_SP.amount), 0.0)).where(_SP.supplier_id == supplier_id)
    )
    return round(float(received or 0.0), 2), round(float(paid or 0.0), 2)


@router.get("/documents/supplier-payment/{payment_id}", response_class=HTMLResponse)
def supplier_payment_print(
    payment_id: int,
    _ctx: AuthContext = Depends(require_any_perm("purchase.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    from pluto_scada.services.tafqit import amount_in_words

    p = session.get(SupplierPayment, payment_id)
    if p is None:
        raise HTTPException(status_code=404, detail="سند الصرف غير موجود")
    sup = session.get(Supplier, p.supplier_id)

    # رصيد المورد من نفس مصدر الشاشة — لا حساب ثانٍ على الورق.
    received, paid = _supplier_balance(session, p.supplier_id)

    sections = [
        {
            "kind": "kv",
            "title": "بيانات المورد",
            "items": [
                ("المورد", sup.name if sup else ""),
                ("كود المورد", getattr(sup, "code", None) or "—"),
                ("هاتف المورد", getattr(sup, "phone", None) or "—"),
                ("مسؤول التواصل", getattr(sup, "contact_person", None) or "—"),
            ],
        },
        {
            "kind": "kv",
            "title": "بيانات السند",
            "items": [
                ("رقم السند", p.payment_number),
                ("التاريخ", _paid_day(p)),
                ("المبلغ", f"{_money(p.amount):,.2f}"),
                # تفقيط: سند صرف يُوقّعه المستلم بخط يده — الرقم وحده لا يكفي
                ("المبلغ كتابةً", amount_in_words(_money(p.amount))),
                ("طريقة السداد", METHOD_AR.get(p.method, p.method)),
                ("المرجع / رقم الشيك", p.reference or "—"),
                ("صُرف بواسطة", p.paid_by or "—"),
                ("ملاحظات", p.notes or "—"),
            ],
        },
        {
            "kind": "kv",
            "title": "موقف الحساب بعد الصرف",
            "items": [
                ("إجمالي المستحق للمورد", received),
                ("إجمالي المسدَّد", paid),
                ("الرصيد القائم", round(received - paid, 2)),
            ],
        },
    ]
    return _build(session, "سند صرف لمورد", f"{p.payment_number} · {sup.name if sup else ''}", sections)


# --------------------------------------------------------------------------- #
# 4) سند تحصيل من عميل (دفعة على فاتورة بيع)
# --------------------------------------------------------------------------- #
def _words(amount: float) -> str:
    """تفقيط المبلغ — يُستخدم في كل سند قبض/صرف."""
    from pluto_scada.services.tafqit import amount_in_words

    return amount_in_words(amount)


def _sales_paid_total(session: Session, invoice_id: int) -> float:
    """مجموع ما قُبض فعلاً على الفاتورة من سندات القبض.

    2.10.16 — المرجع لا يكون `sales_invoices.paid_amount` وحده: السند يُطبع
    أحياناً من مسار لا يكون فيه الحقل محدَّثاً/مثبَّتاً بعد، فيظهر السند
    وكأنه لم يُقبض. المجموع من السندات نفسها هو الحقيقة المحاسبية.
    """
    from sqlalchemy import func as _f

    from pluto_scada.db.models import SalesPayment as _SP

    total = session.scalar(
        select(_f.coalesce(_f.sum(_SP.amount), 0.0)).where(_SP.invoice_id == invoice_id)
    )
    return round(float(total or 0.0), 2)


def _status_after(inv, paid: float) -> str:
    """حالة الفاتورة بعد احتساب كل السندات — لا حالة مخزَّنة قد تكون قديمة."""
    if inv is None:
        return ""
    total = _money(inv.total)
    if getattr(inv, "status", None) == "CANCELLED":
        return "CANCELLED"
    if paid <= 0.005:
        return "UNPAID"
    if paid + 0.01 >= total:
        return "PAID"
    return "PARTIAL"


def _day(value) -> str:
    """تاريخ بلا وقت — السند الورقي يطبع «2026-12-01» لا «2026-12-01 00:00:00».

    2.10.16 — كان تمرير كائن التاريخ كما هو يُظهر الوقت والثواني في كل سند
    مُصدَّر من هذه الوحدة، والوقت فيها دائماً أصفار مضلِّلة.
    """
    if value is None:
        return "—"
    when = value.date() if hasattr(value, "date") else value
    return when.strftime("%Y-%m-%d") if hasattr(when, "strftime") else str(when)


def _paid_day(payment) -> str:
    """يوم التحصيل وحده — السند يُوقَّع على تاريخ، لا على ساعة إدخال.

    كان يُطبع `%Y-%m-%d %H:%M` فيظهر «00:00» لكل دفعة مؤرَّخة يدوياً.
    """
    when = getattr(payment, "paid_at", None)
    if when is None:
        return "—"
    return when.strftime("%Y-%m-%d")


@router.get("/documents/sales-payment/{payment_id}", response_class=HTMLResponse)
def sales_payment_print(
    payment_id: int,
    _ctx: AuthContext = Depends(require_any_perm("sales.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    p = session.get(SalesPayment, payment_id)
    if p is None:
        raise HTTPException(status_code=404, detail="سند التحصيل غير موجود")
    inv = session.get(SalesInvoice, p.invoice_id)
    cust = session.get(Customer, inv.customer_id) if inv else None
    remaining = _money(_money(inv.total) - _money(inv.paid_amount)) if inv else 0.0
    from pluto_scada.services.tafqit import amount_in_words
    # 2.10.16 — المدفوع الفعلي = مجموع سندات هذه الفاتورة، والمتبقي منه.
    paid_after = _money(_sales_paid_total(session, inv.id)) if inv else 0.0
    if inv is not None:
        remaining = _money(_money(inv.total) - paid_after)

    sections = [
        {
            "kind": "kv",
            "title": "بيانات العميل",
            "items": [
                ("العميل", cust.name if cust else ""),
                ("كود العميل", getattr(cust, "code", None) or "—"),
                ("هاتف العميل", getattr(cust, "phone", None) or "—"),
                ("الرقم الضريبي", (getattr(cust, "tax_info", "") or "").strip() or "—"),
            ],
        },
        {
            "kind": "kv",
            "title": "بيانات التحصيل",
            "items": [
                ("رقم الفاتورة", inv.invoice_number if inv else "—"),
                ("تاريخ الفاتورة", _day(inv.invoice_date) if inv else "—"),
                ("المبلغ المحصَّل", f"{_money(p.amount):,.2f}"),
                # التفقيط: سند يُوقّعه العميل بخط يده لا يحتمل رقماً وحده —
                # المبلغ بالمحروف يقطع أي تأويل أو تحريف للرقم.
                ("المبلغ كتابةً", amount_in_words(_money(p.amount))),
                ("طريقة السداد", METHOD_AR.get(p.method, p.method)),
                ("المرجع / رقم الشيك", p.reference or "—"),
                ("تاريخ التحصيل", _paid_day(p)),
                ("استُلم بواسطة", p.received_by or "—"),
            ],
        },
        {
            "kind": "kv",
            # 2.10.16 — السند كان يطبع رقماً يناقض نفسه.
            #
            # مقيس على قاعدة نظيفة: تحصيل 5,000.00 على فاتورة 12,000.00 كان
            # يطبع «إجمالي المدفوع 0.00 / المتبقي 12,000.00» — أي أن السند
            # نفسه لا يُحتسب. المرجع الصحيح مجموع سندات القبض الفعلية، لا حقل
            # `paid_amount` لحظة توليد الصفحة.
            "title": "موقف الفاتورة بعد التحصيل",
            "items": [
                ("إجمالي الفاتورة", _money(inv.total) if inv else 0.0),
                ("إجمالي المدفوع (كل السندات)", paid_after),
                ("منها هذا السند", _money(p.amount)),
                ("المتبقي بعد هذا السند", remaining),
                ("حالة الفاتورة", _invoice_status_ar(_status_after(inv, paid_after) if inv else None)),
            ],
        },
    ]
    return _build(session, "سند تحصيل", f"تحصيل من {cust.name if cust else ''} — {_money(p.amount):,.2f}", sections)


# --------------------------------------------------------------------------- #
# 5) مرتجع مبيعات
# --------------------------------------------------------------------------- #
@router.get("/documents/sales-return/{return_id}", response_class=HTMLResponse)
def sales_return_print(
    return_id: int,
    _ctx: AuthContext = Depends(require_any_perm("sales.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    r = session.get(SalesReturn, return_id)
    if r is None:
        raise HTTPException(status_code=404, detail="المرتجع غير موجود")
    items = session.scalars(
        select(SalesReturnItem).where(SalesReturnItem.return_id == r.id).order_by(SalesReturnItem.id)
    ).all()
    r_customer = session.get(Customer, r.customer_id)
    r_invoice = session.get(SalesInvoice, r.invoice_id) if r.invoice_id else None
    sections = [
        {
            "kind": "kv",
            "title": "بيانات المرتجع",
            "items": [
                ("رقم المرتجع", r.return_number),
                ("التاريخ", r.return_date),
                ("العميل", r_customer.name if r_customer else ""),
                ("الفاتورة الأصلية", r_invoice.invoice_number if r_invoice else "—"),
                (f"إجمالي الكمية ({_lines_unit_ar(items)})", _money(r.total_qty_kg)),
                ("إجمالي القيمة", f"{_money(r.total_amount):,.2f}"),
                ("أُعيد للمخزن", "نعم" if r.restock else "لا"),
                ("الحالة", _ar(r.status)),
                ("أنشأه", r.created_by),
                ("السبب", r.reason or "—"),
            ],
        },
        {
            "kind": "table",
            "title": "الأصناف المرتجعة",
            "columns": ["البيان", f"الكمية ({_lines_unit_ar(items)})", "سعر الوحدة", "الإجمالي"],
            "rows": [[i.description, _money(i.qty_kg), _money(i.unit_price), _money(i.total)] for i in items],
        },
    ]
    return _build(session, "مرتجع مبيعات", f"{r.return_number} · {r_customer.name if r_customer else ''}", sections)


# --------------------------------------------------------------------------- #
# 6) أمر صيانة
# --------------------------------------------------------------------------- #
def _equipment_label(equipment) -> str:
    """اسم المعدة للطباعة — `equipment` جدول له `name_ar`/`name_en` بلا `name`."""
    if equipment is None:
        return "—"
    return (
        getattr(equipment, "name_ar", None)
        or getattr(equipment, "name_en", None)
        or getattr(equipment, "code", None)
        or "—"
    )


@router.get("/documents/maintenance-record/{record_id}", response_class=HTMLResponse)
def maintenance_record_print(
    record_id: int,
    _ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    rec = session.get(MaintenanceRecord, record_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="أمر الصيانة غير موجود")
    parts = session.scalars(
        select(MaintenancePart).where(MaintenancePart.record_id == rec.id).order_by(MaintenancePart.id)
    ).all()
    total = sum(_money(getattr(p, "qty", 0)) * _money(getattr(p, "unit_price", 0)) for p in parts)
    sections = [
        {
            "kind": "kv",
            "title": "بيانات أمر الصيانة",
            "items": [
                ("رقم الأمر", rec.record_number),
                # `Equipment` لا يملك عمود `name` — له `name_ar`/`name_en`. كان أمر الصيانة
            # كله يسقط بـ 500 AttributeError ولا يُطبع إطلاقاً.
            ("المعدة", _equipment_label(rec.equipment)),
                ("النوع", _ar(rec.record_type)),
                ("الفني", rec.technician_name or "—"),
                ("الورشة الخارجية", rec.external_company or "—"),
                ("بدأ في", rec.started_at.strftime("%Y-%m-%d %H:%M")),
                ("انتهى في", rec.finished_at.strftime("%Y-%m-%d %H:%M") if rec.finished_at else "—"),
                ("الحالة", _ar(rec.status)),
                ("أنشأه", rec.created_by),
                ("وصف العمل", rec.work_description or "—"),
            ],
        },
        {
            "kind": "table",
            "title": "قطع الغيار المستخدمة",
            "columns": ["القطعة", "المصدر", "الكمية", "الوحدة", "سعر الوحدة", "القيمة"],
            "rows": [
                [
                    p.part_name,
                    "من المخزن" if p.source == "STOCK" else "من الورشة",
                    _money(p.qty),
                    p.unit,
                    _money(p.unit_price),
                    _money(_money(p.qty) * _money(p.unit_price)),
                ]
                for p in parts
            ],
        },
        {
            "kind": "kv",
            "title": "الإجماليات",
            # التفصيل ثم الإجمالي: الورقة كانت تعرض «إجمالي قيمة قطع الغيار» فقط،
            # فتظهر صيانة ورشة خارجية بصفر تكلفة، وأجرة الفني غير مرئية.
            "items": [
                ("قيمة قطع الغيار", _money(total)),
                ("أجرة الفني / الورشة", _money(getattr(rec, "labor_cost", 0.0))),
                ("إجمالي تكلفة أمر الصيانة", _money(total) + _money(getattr(rec, "labor_cost", 0.0))),
            ],
        },
    ]
    return _build(session, "أمر صيانة", f"{rec.record_number} · {_equipment_label(rec.equipment)}", sections)


# --------------------------------------------------------------------------- #
# 7) سند حركة مخزنية
# --------------------------------------------------------------------------- #
@router.get("/documents/inventory-transaction/{txn_id}", response_class=HTMLResponse)
def inventory_transaction_print(
    txn_id: int,
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "inventory.manage")),
    session: Session = Depends(get_db),
):
    t = session.get(InventoryTransaction, txn_id)
    if t is None:
        raise HTTPException(status_code=404, detail="الحركة المخزنية غير موجودة")
    sections = [
        {
            "kind": "kv",
            "title": "بيانات الحركة",
            "items": [
                ("رقم الحركة", t.txn_number),
                ("التاريخ", t.created_at.strftime("%Y-%m-%d %H:%M")),
                ("نوع الحركة", _ar(t.txn_type)),
                ("الخامة", t.material.name if t.material else ""),
                ("كود الخامة", getattr(t.material, "code", None) or "—"),
                ("المخزن", t.warehouse_location),
                ("الكمية (كجم)", _money(t.qty_change_kg)),
                ("الرصيد بعد الحركة (كجم)", _money(t.balance_after_kg)),
                ("تكلفة الكيلو", _money(t.unit_cost_per_kg)),
                ("القيمة", _money(t.total_value)),
                ("المرجع", f"{t.reference_type or '—'} / {t.reference_id or '—'}"),
                ("نُفِّذت بواسطة", t.performed_by or "—"),
                ("معكوسة؟", "نعم" if t.is_reversed else "لا"),
                ("السبب", t.reason or "—"),
            ],
        }
    ]
    return _build(session, "سند حركة مخزنية", f"{t.txn_number} · {t.material.name if t.material else ''}", sections)


# --------------------------------------------------------------------------- #
# 8) تيكت وزن الباتشة
# --------------------------------------------------------------------------- #
@router.get("/documents/batch-ticket/{batch_id}", response_class=HTMLResponse)
def batch_ticket_print(
    batch_id: int,
    _ctx: AuthContext = Depends(require_any_perm("workorder.view", "report.production", "inventory.view")),
    session: Session = Depends(get_db),
):
    b = session.get(ProductionBatch, batch_id)
    if b is None:
        raise HTTPException(status_code=404, detail="الباتشة غير موجودة")
    w = getattr(b, "weights", None)
    cons = sorted(getattr(b, "consumptions", []) or [], key=lambda x: x.id)
    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "بيانات الباتشة",
            "items": [
                ("رقم الباتشة", b.batch_number),
                ("تاريخ الإنتاج", b.production_date),
                ("بدأت", b.started_at.strftime("%H:%M:%S")),
                ("انتهت", b.ended_at.strftime("%H:%M:%S") if b.ended_at else "—"),
                ("المدة (ثانية)", b.duration_s if b.duration_s is not None else "—"),
                ("الخط", b.production_line),
                ("التركيبة", b.recipe.name if b.recipe else "—"),
                ("العميل", b.customer.name if b.customer else "—"),
                ("أمر التشغيل", b.work_order.order_number if b.work_order else "—"),
                ("المشغّل", b.operator_name or "—"),
                ("الوزن المستهدف (كجم)", _money(b.target_weight_kg)),
                ("الوزن الفعلي (كجم)", _money(b.actual_output_weight_kg)),
                ("الحالة", _ar(b.status)),
                ("جودة البيانات", b.data_quality_flag or "سليمة"),
            ],
        },
    ]
    if w is not None:
        sections.append(
            {
                "kind": "table",
                "title": "قياسات الميزان",
                "columns": ["نقطة القياس", "الوزن (كجم)"],
                "rows": [
                    ["الوزن المستهدف (SP)", _money(w.weight_sp_kg)],
                    ["الوزن الفعّال", _money(w.effective_sp_kg)],
                    ["لحظة القطع", _money(w.cutoff_wt_kg)],
                    ["لحظة التوقف", _money(w.stop_snap_wt_kg) if w.stop_snap_wt_kg is not None else "—"],
                    ["الصافي الفعلي", _money(w.actual_net_wt_kg)],
                    ["المضاف يدوياً", _money(w.manual_added_wt_kg)],
                    ["إجمالي المفرَّغ", _money(w.total_discharged_wt_kg)],
                    ["فرق الوزن (جرام)", _money(w.weight_error_g)],
                    ["نسبة الدقة %", _money(w.accuracy_pct)],
                ],
            }
        )
    if cons:
        sections.append(
            {
                "kind": "table",
                "title": "استهلاك الخامات",
                "columns": ["الخامة", "المخطَّط (كجم)", "الفعلي (كجم)", "الفرق", "تكلفة الكيلو", "الإجمالي"],
                "rows": [
                    [
                        c.material.name if getattr(c, "material", None) else f"#{c.material_id}",
                        _money(c.planned_qty_kg),
                        _money(c.actual_qty_kg),
                        _money(_money(c.actual_qty_kg) - _money(c.planned_qty_kg)),
                        _money(c.unit_cost_per_kg),
                        _money(c.total_cost),
                    ]
                    for c in cons
                ],
            }
        )
        # تكلفة الخامات وقيمة كل كيلو منتج: الورقة كانت تعرض تكلفة كل بند ولا تجمعها،
        # فلا يعرف القارئ تكلفة الباتشة ولا تكلفة الكيلو مقابل سعر البيع.
        total_cost = _money(sum(_money(c.total_cost) for c in cons))
        out_kg = _money(b.actual_output_weight_kg)
        sections.append(
            {
                "kind": "kv",
                "title": "إجماليات التكلفة",
                "items": [
                    ("إجمالي تكلفة الخامات", _money(total_cost)),
                    ("الوزن الفعلي المنتج (كجم)", _money(out_kg)),
                    ("تكلفة كيلو المنتج", _money(total_cost / out_kg) if out_kg else "—"),
                ],
            }
        )
    return _build(session, "تيكت وزن باتشة", f"{b.batch_number} · {b.recipe.name if b.recipe else ''}", sections)


# --------------------------------------------------------------------------- #
# 9) أمر تصنيع لدى الغير
# --------------------------------------------------------------------------- #
@router.get("/documents/toll-work-order/{wo_id}", response_class=HTMLResponse)
def toll_work_order_print(
    wo_id: int,
    _ctx: AuthContext = Depends(require_any_perm("toll.view", "toll.manage")),
    session: Session = Depends(get_db),
):
    wo = session.get(TollWorkOrder, wo_id)
    if wo is None:
        raise HTTPException(status_code=404, detail="أمر التصنيع غير موجود")
    recipe = wo.recipe
    lines = []
    for it in sorted(getattr(recipe, "items", []) or [], key=lambda x: x.id):
        mat = getattr(it, "material", None)
        lines.append(
            [
                getattr(mat, "code", "—") if mat else "—",
                getattr(mat, "name", "—") if mat else f"#{getattr(it, 'material_id', '')}",
                getattr(it, "qty_per_batch_kg", ""),
            ]
        )
    sections = [
        {
            "kind": "kv",
            "title": "بيانات أمر التصنيع",
            "items": [
                ("رقم الأمر", wo.order_number),
                ("العميل", wo.customer.name if wo.customer else ""),
                ("هاتف العميل", getattr(wo.customer, "phone", None) or "—"),
                ("التركيبة", getattr(recipe, "name", "—")),
                ("الكمية المطلوبة (كجم)", _money(wo.qty_required_kg)),
                ("الكمية المُنتَجة (كجم)", _money(wo.qty_produced_kg)),
                ("أجرة الكيلو", _money(wo.fee_per_kg)),
                ("قيمة الأجرة المتوقعة", _money(_money(wo.qty_required_kg) * _money(wo.fee_per_kg))),
                ("حالة الأمر", _ar(wo.status)),
                ("تاريخ الإصدار", wo.released_at.strftime("%Y-%m-%d %H:%M")),
                ("تاريخ الإنتاج", wo.produced_at.strftime("%Y-%m-%d %H:%M") if wo.produced_at else "—"),
                ("ملاحظة", wo.note or "—"),
            ],
        },
        {
            "kind": "table",
            "title": "مكوّنات تركيبة العميل",
            "columns": ["الكود", "الخامة", "الكمية للباتشة (كجم)"],
            "rows": lines,
        },
    ]
    return _build(
        session, "أمر تصنيع لدى الغير", f"{wo.order_number} · {wo.customer.name if wo.customer else ''}", sections
    )


# --------------------------------------------------------------------------- #
# 10) سند تحصيل من عميل تصنيع
# --------------------------------------------------------------------------- #
@router.get("/documents/toll-collection/{collection_id}", response_class=HTMLResponse)
def toll_collection_print(
    collection_id: int,
    _ctx: AuthContext = Depends(require_any_perm("toll.view", "toll.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    c = session.get(TollCollection, collection_id)
    if c is None:
        raise HTTPException(status_code=404, detail="سند التحصيل غير موجود")
    sections = [
        {
            "kind": "kv",
            "title": "بيانات التحصيل",
            "items": [
                ("رقم السند", c.collection_number),
                ("التاريخ", _paid_day(c)),
                ("العميل", c.customer.name if c.customer else ""),
                ("هاتف العميل", getattr(c.customer, "phone", None) or "—"),
                ("المبلغ المحصَّل", f"{_money(c.amount):,.2f}"),
                # تفقيط على سند التحصيل أيضاً — نفس القاعدة على كل سند يُوقَّع
                ("المبلغ كتابةً", _words(_money(c.amount))),
                ("المُخصَّص على الفواتير", f"{_money(c.allocated_amount):,.2f}"),
                ("المتبقي غير المُخصَّص", f"{_money(_money(c.amount) - _money(c.allocated_amount)):,.2f}"),
                ("طريقة السداد", METHOD_AR.get(c.method, c.method)),
                ("المرجع", c.reference or "—"),
                ("مرفق إشعار التحويل", c.attachment_name or "—"),
                ("سجّله", c.created_by or "—"),
                ("ملاحظة", c.note or "—"),
            ],
        }
    ]
    return _build(
        session, "سند تحصيل تصنيع", f"{c.collection_number} · {c.customer.name if c.customer else ''}", sections
    )


# --------------------------------------------------------------------------- #
# 11) كشف حساب مورد (استلامات + فواتير + مدفوعات)
# --------------------------------------------------------------------------- #
@router.get("/documents/supplier-statement/{supplier_id}", response_class=HTMLResponse)
def supplier_statement_print(
    supplier_id: int,
    _ctx: AuthContext = Depends(require_any_perm("purchase.view", "purchase.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    sup = session.get(Supplier, supplier_id)
    if sup is None:
        raise HTTPException(status_code=404, detail="المورد غير موجود")

    receipts = session.scalars(
        select(RawMaterialReceipt).where(RawMaterialReceipt.supplier_id == supplier_id).order_by(RawMaterialReceipt.id)
    ).all()
    invoices = session.scalars(
        select(SupplierInvoice).where(SupplierInvoice.supplier_id == supplier_id).order_by(SupplierInvoice.id)
    ).all()
    payments = session.scalars(
        select(SupplierPayment).where(SupplierPayment.supplier_id == supplier_id).order_by(SupplierPayment.id)
    ).all()

    # الرصيد المطبوع = نفس رصيد الشاشة (استلامات معتمدة − دفعات) من ملف الطرف الموحّد.
    # فواتير المورد تبقى مستندات مطابقة فقط؛ جمعها هنا كان يُضاعف المديونية على الورق.
    from pluto_scada.services import party_service

    acc = party_service.supplier_account(session, supplier_id)
    st = acc["totals"]
    received_value = _money(st["received_total"])
    invoiced = _money(st["invoices_total"])
    paid = _money(st["paid_total"])
    outstanding = _money(st["outstanding"])
    # ضريبة المدخلات دين مستحق للمورد: قيد فاتورة المورد يسجّلها دائنة على المورد
    # (البضاعة سُجّلت عند الاستلام). الورقة كانت تعرض «الاستلامات» و«الفواتير»
    # و«المدفوع» و«المستحق» — وهي أربعة أرقام لا يُمكن التوفيق بينها: القارئ
    # يحسب 150,000 − 60,000 = 90,000 ويجد المكتوب 104,000 بلا تفسير على الورقة.
    vat_input = _money(outstanding + paid - received_value)

    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "ملخّص الحساب",
            "items": [
                ("المورد", sup.name),
                ("هاتف", sup.phone or "—"),
                ("جهة الاتصال", getattr(sup, "contact_person", None) or "—"),
                ("قيمة الاستلامات المعتمدة", received_value),
                ("ضريبة مدخلات على فواتير الموردين", vat_input),
                ("إجمالي المدفوع", paid),
                ("الرصيد المستحق للمورد", outstanding),
                ("قيمة فواتير المورد (مطابقة)", invoiced),
            ],
        },
        {
            # أعمار المستحق — نفس شرط كشف العميل: مجموع السلال = إجمالي المستحق.
            "kind": "kv",
            "title": "أعمار المستحق للمورد",
            "items": [
                ("غير مستحق", acc["aging"]["not_due"]),
                ("1–30 يوم", acc["aging"]["0-30"]),
                ("31–60 يوم", acc["aging"]["31-60"]),
                ("61–90 يوم", acc["aging"]["61-90"]),
                ("أكثر من 90", acc["aging"]["90+"]),
            ],
        },
        {
            "kind": "table",
            "title": "أذون الاستلام",
            "columns": ["الإذن", "التاريخ", "الخامة", "الصافي (كجم)", "القيمة", "الحالة"],
            "rows": [
                [
                    r.receipt_number,
                    r.received_at.strftime("%Y-%m-%d"),
                    r.material.name if r.material else "",
                    _money(r.net_weight_kg),
                    _money(r.total_value),
                    _ar(r.status),
                ]
                for r in receipts
            ],
        },
        {
            "kind": "table",
            "title": "فواتير المورد",
            "columns": ["الفاتورة", "التاريخ", "الإجمالي", "المطابقة", "الحالة"],
            "rows": [
                [
                    i.invoice_number,
                    i.invoice_date.strftime("%Y-%m-%d"),
                    _money(i.total),
                    _ar(i.match_status),
                    _ar(i.status),
                ]
                for i in invoices
            ],
        },
        {
            "kind": "table",
            "title": "المدفوعات",
            "columns": ["السند", "التاريخ", "الطريقة", "المرجع", "المبلغ"],
            "rows": [
                [
                    p.payment_number,
                    p.paid_at.strftime("%Y-%m-%d"),
                    METHOD_AR.get(p.method, p.method),
                    p.reference or "—",
                    _money(p.amount),
                ]
                for p in payments
            ],
        },
    ]
    return _build(
        session, "كشف حساب مورد", f"{sup.name} · {sup.code if hasattr(sup, 'code') else ''}", sections
    )
