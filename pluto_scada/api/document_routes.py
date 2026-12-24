"""مستندات قابلة للطباعة (A4) — كشوف حساب وفواتير.

الهدف: كل شاشة فيها أرقام يمكن أن يخرج منها **ورقة موقّعة**: كشف حساب عميل، فاتورة بيع،
فاتورة تصنيع، أمر تشغيل. التوليد يعيد استخدام نفس دوال الخدمات والأرصدة المستخدمة في الشاشات
(لا حساب ثانٍ ولا أرقام مغايرة لما يراه المحاسب على الشاشة).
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
    SalesInvoice,
    SalesInvoiceItem,
    TollFeeInvoice,
    WorkOrder,
)
from pluto_scada.services import toll_service
from pluto_scada.services.finance_report_service import render_finance_html

router = APIRouter(prefix="/api", tags=["documents"])


def _factory(session: Session) -> dict[str, str]:
    """بيانات المصنع في ترويسة الورقة — من نفس مفردات الإعدادات المستخدمة في بقية المستندات."""
    from pluto_scada.services.finance_report_service import _factory as factory_info

    # لا نكتب بيانات مصنع من عندنا: ما لم يُدخله المستخدم يبقى فارغاً ويظهر «بلوتو جروب»
    return factory_info(session)


UNIT_AR = {
    "KG": "كجم",
    "TON": "طن",
    "PIECE": "قطعة",
    "قطعة": "قطعة",
    "LITER": "لتر",
    "لتر": "لتر",
    "METER": "متر",
    "متر": "متر",
    "BAG": "شيكارة",
    "شيكارة": "شيكارة",
}


def _lines_unit_ar(items) -> str:
    """عنوان عمود الكمية: كجم لو كل السطور كيلو، أو الوحدات الفعلية مجتمعة."""
    units: list[str] = []
    for it in items:
        label = UNIT_AR.get((getattr(it, "unit", None) or "KG").strip(), "كجم")
        if label not in units:
            units.append(label)
    return " / ".join(units) if units else "كجم"


def _money_sections(title: str, pairs: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    return [{"kind": "kv", "title": title, "items": pairs}]


# المستند يُطبع للعميل، لا للمبرمج: لا تُطبع "CREDIT" و"PARTIAL" كما هي في القاعدة.
WORK_ORDER_STATUS_AR = {
    "DRAFT": "مسودة",
    "APPROVED": "معتمد",
    "IN_PROGRESS": "قيد التشغيل",
    "COMPLETED": "منتهٍ",
    "DELIVERED": "مُسلَّم",
    "CANCELLED": "ملغى",
    "ON_HOLD": "موقوف",
}
DELIVERY_STATUS_AR = {
    "PENDING": "قيد التجهيز",
    "PARTIAL": "مُسلَّم جزئياً",
    "DELIVERED": "مُسلَّم بالكامل",
    "CANCELLED": "ملغى",
}


def _invoice_status_ar(code: Any) -> str:
    """حالة **فاتورة** بالعربية.

    `PARTIAL` تعني «مسدَّدة جزئياً» في الفواتير، و«مُسلَّم جزئياً» في أوامر التسليم —
    نفس الكود بمعنيين. استخدام الدالة العامة هنا كان يطبع على سند التحصيل
    «مُسلَّم جزئياً»، وهو وصف بضاعة لا وصف سداد.
    """
    if not code:
        return "—"
    key = str(code)
    return INVOICE_STATUS_AR.get(key) or _status_ar(key)


def _status_ar(code: Any) -> str:
    """كل حالة تُطبع بالعربية — الورقة تخرج للعميل والفني، لا للمبرمج.

    كانت تُطبع القيم الخام من القاعدة (RECEIVED / APPROVED / CREDIT) على المستندات
    العربية، وهي غير مفهومة لمن يوقّعها.
    """
    if not code:
        return "—"
    from pluto_scada.services import procurement_service

    key = str(code)
    return (
        procurement_service.STATUS_AR.get(key)
        or WORK_ORDER_STATUS_AR.get(key)
        or DELIVERY_STATUS_AR.get(key)
        or INVOICE_STATUS_AR.get(key)
        or PAYMENT_TERMS_AR.get(key)
        or key
    )


PAYMENT_TERMS_AR = {"CASH": "نقدي", "CREDIT": "آجل", "PARTIAL": "دفعة مقدمة + آجل"}
INVOICE_STATUS_AR = {
    "PAID": "مسدَّدة بالكامل",
    "PARTIAL": "مسدَّدة جزئياً",
    "CREDIT": "آجلة — غير مسدَّدة",
    "CANCELLED": "ملغاة",
}


# --------------------------------------------------------------------------- #
# 1) كشف حساب عميل (مبيعات)
# --------------------------------------------------------------------------- #
@router.get("/documents/customer-statement/{customer_id}", response_class=HTMLResponse)
def customer_statement_print(
    customer_id: int,
    _ctx: AuthContext = Depends(require_any_perm("sales.manage", "report.financial", "customer.manage", "party.view")),
    session: Session = Depends(get_db),
):
    """كشف حساب العميل المطبوع — من نفس مصدر الشاشة (ملف الطرف الموحّد).

    كان هذا الورق يُطبع من `sales_routes.customer_statement` الذي لا يرى إلا المبيعات،
    بينما بطاقة العميل ترى المبيعات + التصنيع لدى الغير، فيخرج رقمان مختلفان لنفس العميل.
    الآن الورق والشاشة يقرآن من `party_service.customer_account` وحدها.
    """
    from pluto_scada.services import party_service

    try:
        acc = party_service.customer_account(session, customer_id)
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    party = acc["party"]
    t = acc["totals"]

    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "ملخّص الرصيد الموحّد (مبيعات + تصنيع لدى الغير)",
            "items": [
                ("إجمالي المفوتر", t.get("sales_invoiced", 0) + t.get("toll_invoiced", 0)),
                ("المحصّل", t.get("sales_collected", 0) + t.get("toll_collected", 0)),
                ("المرتجعات", t.get("sales_returns", 0)),
                ("الرصيد المستحق", t.get("outstanding", 0)),
                ("حد الائتمان", t.get("credit_limit", 0)),
                ("المتاح من الحد", t["credit_available"] if t.get("credit_available") is not None else "بلا حد"),
                ("رصيد خاماته أمانة (كجم)", t.get("materials_balance_kg", 0)),
            ],
        },
        {
            "kind": "kv",
            "title": "أعمار الديون",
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
            "title": "كشف الحساب (مبيعات · تحصيلات · مرتجعات · تصنيع لدى الغير)",
            "columns": ["التاريخ", "الحركة", "المستند", "مدين", "دائن", "الرصيد"],
            "rows": [
                [r["date"], r["kind_ar"], r["reference"], r["debit"], r["credit"], r["balance"]]
                for r in acc["ledger"]
            ],
        },
        {
            "kind": "table",
            "title": "فواتير المبيعات",
            "columns": ["رقم الفاتورة", "التاريخ", "الإجمالي", "المدفوع", "الحالة"],
            "rows": [
                [i["number"], i["date"], i["total"], i["paid"], _invoice_status_ar(i["status"])]
                for i in acc["documents"]["sales_invoices"]
            ],
        },
        {
            "kind": "table",
            "title": "فواتير التصنيع لدى الغير",
            "columns": ["رقم الفاتورة", "التاريخ", "النوع", "الإجمالي", "المدفوع", "الحالة"],
            "rows": [
                [i["number"], i["date"], ("أجرة" if i.get("kind") == "FEE" else "خامة"), i["total"], i["paid"], _invoice_status_ar(i["status"])]
                for i in acc["documents"]["toll_invoices"]
            ],
        },
        {
            "kind": "table",
            "title": "المرتجعات",
            "columns": ["رقم المرتجع", "التاريخ", "الكمية (كجم)", "القيمة"],
            "rows": [[r["number"], r["date"], r["qty_kg"], r["total"]] for r in acc["documents"]["sales_returns"]],
        },
    ]

    html = render_finance_html(
        title="كشف حساب عميل",
        subtitle=f"{party['name']} · {party.get('phone') or 'بدون هاتف'} · {party['code']}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# 2) كشف حساب عميل تصنيع (أمانة + أجرة + خامات)
# --------------------------------------------------------------------------- #
@router.get("/documents/toll-statement/{customer_id}", response_class=HTMLResponse)
def toll_statement_print(
    customer_id: int,
    _ctx: AuthContext = Depends(require_any_perm("toll.view", "toll.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    try:
        data = toll_service.statement(session, customer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    totals = data.get("totals", {})
    balances = data.get("balances", [])
    invoices = data.get("invoices", [])

    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "ملخّص الحساب",
            "items": [
                ("إجمالي المفوتر", totals.get("invoiced", 0)),
                ("المحصّل", totals.get("collected", 0)),
                ("المتبقي", totals.get("outstanding", 0)),
                ("قيمة الخامات المسحوبة من مخزوننا", totals.get("material_supplied_value", 0)),
            ],
        },
        {
            "kind": "table",
            "title": "أرصدة الأمانة (خامات العميل عندنا)",
            "columns": ["الكود", "الخامة", "الرصيد كجم"],
            "rows": [[b.get("material_code"), b.get("name"), b.get("balance_kg")] for b in balances],
        },
    ]
    if invoices:
        sections.append(
            {
                "kind": "table",
                "title": "الفواتير",
                "columns": ["رقم الفاتورة", "التاريخ", "النوع", "الكمية (كجم)", "الإجمالي", "المدفوع", "المتبقي", "الحالة"],
                "rows": [
                    [
                        i.get("invoice_number"),
                        i.get("invoice_date"),
                        i.get("kind_ar"),
                        i.get("qty_kg"),
                        i.get("total"),
                        i.get("paid_amount"),
                        i.get("remaining"),
                        i.get("status"),
                    ]
                    for i in invoices
                ],
            }
        )

    html = render_finance_html(
        title="كشف حساب تصنيع لدى الغير",
        subtitle=f"{(data.get('customer') or {}).get('name', '')} · {(data.get('customer') or {}).get('phone') or ''}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# 3) فاتورة تصنيع (أجرة أو خامة)
# --------------------------------------------------------------------------- #
@router.get("/documents/toll-invoice/{invoice_id}", response_class=HTMLResponse)
def toll_invoice_print(
    invoice_id: int,
    _ctx: AuthContext = Depends(require_any_perm("toll.view", "toll.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    inv = session.get(TollFeeInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")

    kind_ar = "فاتورة خامة مسحوبة من مخزون المصنع" if inv.kind == "MATERIAL" else "فاتورة أجرة تصنيع"

    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "بيانات الفاتورة",
            "items": [
                ("رقم الفاتورة", inv.invoice_number),
                ("التاريخ", inv.invoice_date),
                ("العميل", inv.customer.name if inv.customer else ""),
                ("النوع", kind_ar),
                ("الحالة", _status_ar(inv.status)),
            ],
        },
        {
            "kind": "table",
            "title": "التفاصيل",
            "columns": ["البيان", "الكمية (كجم)", "السعر/كجم", "الإجمالي"],
            "rows": [
                [
                    f"أجرة تصنيع {inv.qty_kg:,.0f} كجم" if inv.kind == "FEE" else f"خامة مسحوبة من مخزون المصنع {inv.qty_kg:,.0f} كجم",
                    inv.qty_kg,
                    inv.fee_per_kg,
                    inv.subtotal,
                ]
            ],
        },
        {
            "kind": "kv",
            "title": "الإجماليات",
            "items": [
                ("الإجمالي قبل الضريبة", inv.subtotal),
                (f"ضريبة {inv.tax_rate:g}%", inv.tax_amount),
                ("الإجمالي", inv.total),
                ("المدفوع", inv.paid_amount),
                ("المتبقي", round(float(inv.total) - float(inv.paid_amount), 2)),
            ],
        },
    ]

    html = render_finance_html(
        title=kind_ar,
        subtitle=f"{inv.invoice_number} · {inv.customer.name if inv.customer else ''}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# 4) فاتورة بيع
# --------------------------------------------------------------------------- #
@router.get("/documents/sales-invoice/{invoice_id}", response_class=HTMLResponse)
def sales_invoice_print(
    invoice_id: int,
    _ctx: AuthContext = Depends(require_any_perm("sales.manage", "report.financial")),
    session: Session = Depends(get_db),
):
    inv = session.get(SalesInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
    items = session.scalars(
        select(SalesInvoiceItem).where(SalesInvoiceItem.invoice_id == inv.id).order_by(SalesInvoiceItem.id)
    ).all()

    # هوية المشتري على الورقة: فاتورة ضريبية بلا اسم المشتري ورقمه الضريبي لا تُعتمد
    # لدى العميل ولا في الإقرار الضريبي. الورقة كانت تحمل اسم المصنع فقط.
    customer = inv.customer
    cust_items: list[tuple[str, Any]] = []
    if customer is not None:
        cust_items.append(("العميل", customer.name))
        if (customer.address or "").strip():
            cust_items.append(("العنوان", customer.address.strip()))
        if (getattr(customer, "tax_info", "") or "").strip():
            cust_items.append(("الرقم الضريبي للعميل", customer.tax_info.strip()))
        if (customer.phone or "").strip():
            cust_items.append(("الهاتف", customer.phone.strip()))

    sections: list[dict[str, Any]] = (
        [{"kind": "kv", "title": "بيانات العميل", "items": cust_items}] if cust_items else []
    ) + [
        {
            "kind": "kv",
            "title": "بيانات الفاتورة",
            "items": [
                ("رقم الفاتورة", inv.invoice_number),
                ("التاريخ", inv.invoice_date),
                ("تاريخ الاستحقاق", inv.due_date or "—"),
                ("طريقة السداد", PAYMENT_TERMS_AR.get(inv.payment_terms, inv.payment_terms)),
                ("الحالة", INVOICE_STATUS_AR.get(inv.status, inv.status)),
            ],
        },
        {
            "kind": "table",
            "title": "الأصناف",
            # عنوان الكمية يحمل الوحدة الفعلية للسطور، لا «كجم» مفترضة.
            # كان العمود «الكمية (كجم)» دائماً: بند «عدد 12 قطعة» يُطبع 12.00 كجم
            # على فاتورة تخرج للعميل — خطأ في الوحدة لا في الرقم، وأصعب ما يُكتشف.
            "columns": ["البيان", f"الكمية ({_lines_unit_ar(items)})", "سعر الوحدة", "الخصم", "الإجمالي"],
            "rows": [
                [it.description, it.qty_kg, it.unit_price, it.discount, it.total] for it in items
            ],
        },
        {
            "kind": "kv",
            "title": "الإجماليات",
            "items": [
                ("الإجمالي قبل الخصم", inv.subtotal),
                ("الخصم", inv.discount),
                (f"ضريبة {inv.tax_rate:g}%", inv.tax_amount),
                ("الإجمالي", inv.total),
                ("المدفوع", inv.paid_amount),
                ("المتبقي", round(float(inv.total) - float(inv.paid_amount), 2)),
            ],
        },
    ]

    html = render_finance_html(
        title="فاتورة بيع",
        subtitle=f"{inv.invoice_number} · {inv.customer.name if inv.customer else ''}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# 5) أمر تشغيل
# --------------------------------------------------------------------------- #
@router.get("/documents/work-order/{wo_id}", response_class=HTMLResponse)
def work_order_print(
    wo_id: str,
    _ctx: AuthContext = Depends(require_perm("workorder.view")),
    session: Session = Depends(get_db),
):
    # 2.10.15 — يقبل رقم الأمر (WO-2026-0001) كما يقبل المعرّف الرقمي.
    #
    # الورقة تُفتح من شاشة الإنتاج بالمعرّف، ومن «ورقة الإنتاج» برقم الأمر.
    # المسار كان `int` فقط، فرقم الأمر يُرجع 422 — صفحة معطّلة لا رسالة مفهومة.
    wo = None
    key = str(wo_id).strip()
    if key.isdigit():
        wo = session.get(WorkOrder, int(key))
    if wo is None:
        wo = session.scalar(select(WorkOrder).where(WorkOrder.order_number == key.upper()))
    if wo is None:
        raise HTTPException(status_code=404, detail="أمر التشغيل غير موجود")

    # الكمية تُحسب للوزن المطلوب فعلاً، لا تُقرأ من عمود غير موجود.
    #
    # كان العمود يُقرأ من `it.qty_kg` وهو اسم غير موجود في `recipe_items`
    # (الأعمدة الحقيقية: qty_per_ton_kg / target_qty_per_batch_kg)، فيخرج
    # **فارغاً في كل أمر تشغيل** — الورقة التي يأخذها الفني إلى الخط بلا كميات.
    items = []
    if wo.recipe_version is not None:
        required_kg = float(wo.total_required_kg or 0.0)
        for it in getattr(wo.recipe_version, "items", []) or []:
            material = getattr(it, "material", None)
            pct = float(getattr(it, "percentage", 0.0) or 0.0)
            if required_kg > 0:
                qty = round(required_kg * pct / 100.0, 3)
            else:
                # بلا وزن مطلوب: نعرض كمية الباتشة القياسية كما هي معرَّفة في التركيبة
                qty = getattr(it, "target_qty_per_batch_kg", None) or getattr(
                    it, "qty_per_ton_kg", None
                )
            items.append([
                getattr(material, "code", "") or "",
                getattr(material, "name", "") or "",
                pct,
                qty,
            ])

    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "بيانات الأمر",
            "items": [
                ("رقم الأمر", wo.order_number),
                ("العميل", wo.customer.name if wo.customer else ""),
                ("التركيبة", wo.recipe.name if wo.recipe else ""),
                ("الكمية المطلوبة (كجم)", wo.total_required_kg),
                ("وزن الباتشة (كجم)", wo.batch_size_kg),
                ("عدد الباتشات", wo.planned_batches),
                ("المنتج الفعلي (كجم)", wo.actual_produced_kg),
                ("الحالة", _status_ar(wo.status)),
                ("فني التشغيل", wo.technician_name or "—"),
            ],
        },
        {
            "kind": "table",
            "title": "مكوّنات التركيبة",
            "columns": ["الكود", "الخامة", "النسبة %", "الكمية (كجم)"],
            "rows": items,
        },
    ]

    html = render_finance_html(
        title="أمر تشغيل إنتاجي",
        subtitle=f"{wo.order_number} · {wo.customer.name if wo.customer else ''}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# 6) أمر شراء / إذن توريد
# --------------------------------------------------------------------------- #
@router.get("/documents/purchase-order/{po_id}", response_class=HTMLResponse)
def purchase_order_print(
    po_id: int,
    _ctx: AuthContext = Depends(
        require_any_perm("purchase.view", "purchase.manage", "inventory.view", "report.financial")
    ),
    session: Session = Depends(get_db),
):
    from pluto_scada.db.models import PurchaseOrder

    po = session.get(PurchaseOrder, po_id)
    if po is None:
        raise HTTPException(status_code=404, detail="أمر الشراء غير موجود")

    lines = sorted(po.items, key=lambda x: x.id)
    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "بيانات أمر الشراء",
            "items": [
                ("رقم الأمر", po.po_number),
                ("التاريخ", po.order_date.strftime("%Y-%m-%d")),
                ("التوريد المتوقع", po.expected_date.strftime("%Y-%m-%d") if po.expected_date else "—"),
                ("المورد", po.supplier.name if po.supplier else ""),
                ("هاتف المورد", getattr(po.supplier, "phone", None) or "—"),
                ("الحالة", _status_ar(po.status)),
                ("أُنشئ بواسطة", po.created_by or "—"),
            ],
        },
        {
            "kind": "table",
            "title": "الأصناف المطلوبة",
            "columns": ["الخامة", "الكمية (كجم)", "سعر الوحدة", "الإجمالي", "المستلم", "المتبقي"],
            "rows": [
                [
                    (i.material.name if i.material else ""),
                    i.qty_kg,
                    i.unit_price,
                    i.line_total,
                    i.received_qty_kg,
                    round(float(i.qty_kg) - float(i.received_qty_kg), 3),
                ]
                for i in lines
            ],
        },
        {
            "kind": "kv",
            "title": "الإجماليات",
            "items": [
                ("الإجمالي قبل الضريبة", po.subtotal),
                (f"ضريبة {float(po.tax_rate or 0):g}%", po.tax_amount),
                ("الإجمالي", po.total),
            ],
        },
    ]
    if po.notes:
        sections.append({"kind": "kv", "title": "ملاحظات", "items": [("ملاحظات", po.notes)]})

    html = render_finance_html(
        title="أمر شراء خامات",
        subtitle=f"{po.po_number} · {po.supplier.name if po.supplier else ''}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# 7) إذن تسليم / صرف بضاعة
# --------------------------------------------------------------------------- #
@router.get("/documents/delivery-note/{delivery_id}", response_class=HTMLResponse)
def delivery_note_print(
    delivery_id: int,
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "inventory.manage", "sales.manage")),
    session: Session = Depends(get_db),
):
    from pluto_scada.db.models import DeliveryOrder

    d = session.get(DeliveryOrder, delivery_id)
    if d is None:
        raise HTTPException(status_code=404, detail="إذن التسليم غير موجود")

    items = sorted(getattr(d, "items", []) or [], key=lambda x: x.id)
    rows = []
    for it in items:
        rows.append(
            [
                getattr(getattr(it, "finished_product", None), "name", None)
                or getattr(it, "description", None)
                or getattr(getattr(it, "product", None), "name", None)
                or "منتج نهائي",
                getattr(it, "qty_kg", getattr(it, "quantity_kg", "")),
                getattr(it, "num_bags", ""),
                getattr(it, "bag_weight_kg", ""),
            ]
        )

    sections: list[dict[str, Any]] = [
        {
            "kind": "kv",
            "title": "بيانات الإذن",
            "items": [
                ("رقم الإذن", d.delivery_number),
                ("التاريخ", d.delivery_date.strftime("%Y-%m-%d %H:%M")),
                ("العميل", d.customer.name if d.customer else ""),
                ("هاتف العميل", getattr(d.customer, "phone", None) or "—"),
                ("أمر التشغيل", d.work_order.order_number if d.work_order else "—"),
                ("رقم السيارة", d.vehicle_number or "—"),
                ("اسم السائق", d.driver_name or "—"),
                ("إجمالي المسلَّم (كجم)", d.total_delivered_kg),
                ("المتبقي من الأمر (كجم)", d.remaining_order_kg if d.remaining_order_kg is not None else "—"),
                ("الحالة", _status_ar(d.status)),
                ("أُنشئ بواسطة", d.created_by or "—"),
            ],
        },
    ]
    if rows:
        sections.append(
            {
                "kind": "table",
                "title": "الأصناف المسلَّمة",
                "columns": ["الصنف", "الكمية (كجم)", "عدد الشكائر", "وزن الشيكارة"],
                "rows": rows,
            }
        )
    if d.notes:
        sections.append({"kind": "kv", "title": "ملاحظات", "items": [("ملاحظات", d.notes)]})

    html = render_finance_html(
        title="إذن تسليم بضاعة",
        subtitle=f"{d.delivery_number} · {d.customer.name if d.customer else ''}",
        sections=sections,
        factory=_factory(session),
    )
    return HTMLResponse(content=html)
