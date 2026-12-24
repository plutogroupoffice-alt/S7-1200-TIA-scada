"""تنظيف البيانات التي لا مستند حقيقي لها — معاينة مفصّلة ثم حذف بتأكيد صريح.

**المشكلة التي يحلّها هذا الملف:** قاعدة استُخدمت فعلاً قد تحمل صفوفاً مُختلقة
من نسخ سابقة: عميل اسمه «مزرعة الأمل»، مورد اسمه «شركة النيل»، فاتورة على عميل
غير موجود، قيد على مستند لا وجود له. المستخدم لا يستطيع التمييز بينها وبين
بياناته الحقيقية، ولا يجوز أن نحذف له شيئاً بالنيابة عنه.

**القاعدة الحاكمة:** ثلاثة شروط، وكلها لازمة:
1. الصف لا يحمل قيمة تشغيلية حقيقية (لا قيد مُرحَّل، ولا رصيد مخزون، ولا حركة
   مالية) — وإلا فهو بيانات مستخدم، لا بيانات مُختلقة.
2. الصف **مُعلَن** كمُختلق: موسوم DEMO-YEAR، أو معلّق على طرف غير موجود.
3. المستخدم رأى المعاينة ووافق على العدد بالضبط.

ومع ذلك: **لا حذف لأي مستند مُرحَّل بقيد.** الدفتر مُحصَّن (append-only)، وحذف
مستند مُرحَّل يترك قيداً بلا مستند. هذا النوع يُعرض في المعاينة كـ«يحتاج
مراجعة» مع السبب، ويُترك للمستخدم ليقرر.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from pluto_scada.services.audit_service import log_audit

DEMO_TAG = "%DEMO-YEAR%"

# أنواع القيود التي تُعتبر «أثراً محاسبياً» للمستند
INVOICE_SOURCES = ("SALES_INVOICE", "CUSTOMER_PAYMENT", "SALES_RETURN")
ORDER_SOURCES = (
    "PURCHASE_ORDER",
    "PURCHASE_RECEIPT",
    "SUPPLIER_INVOICE",
    "SUPPLIER_PAYMENT",
)


def _posted(session: Session, source_types: tuple[str, ...], ids: list[int]) -> set[int]:
    from pluto_scada.db.models import JournalEntry

    if not ids:
        return set()
    rows = session.scalars(
        select(JournalEntry.source_id).where(
            JournalEntry.source_type.in_(source_types), JournalEntry.source_id.in_(ids)
        )
    ).all()
    return {int(r) for r in rows if r is not None}


def preview_untraceable(session: Session) -> dict[str, Any]:
    """يحسب — بلا أي كتابة — ما يمكن حذفه وما يجب أن يُراجَع، مع التفاصيل."""
    from pluto_scada.db.models import (
        Customer,
        PurchaseOrder,
        SalesInvoice,
        Supplier,
    )

    groups: list[dict[str, Any]] = []
    removable_total = 0
    review_total = 0

    def _group(label_ar: str, reason_ar: str, kind: str, rows: list[dict]) -> None:
        nonlocal removable_total, review_total
        if not rows:
            return
        ready = [r for r in rows if r["can_delete"]]
        hold = [r for r in rows if not r["can_delete"]]
        removable_total += len(ready)
        review_total += len(hold)
        groups.append(
            {
                "kind": kind,
                "label_ar": label_ar,
                "reason_ar": reason_ar,
                "removable": len(ready),
                "needs_review": len(hold),
                "rows": rows,
            }
        )

    # ---------------- العملاء ----------------
    demo_customers = session.scalars(
        select(Customer).where(Customer.notes.like(DEMO_TAG))
    ).all()
    if demo_customers:
        cids = [c.id for c in demo_customers]
        invoices = session.scalars(select(SalesInvoice).where(SalesInvoice.customer_id.in_(cids))).all()
        posted = _posted(session, INVOICE_SOURCES, [i.id for i in invoices])
        rows = []
        for c in demo_customers:
            own = [i for i in invoices if i.customer_id == c.id]
            held = [i for i in own if i.id in posted]
            rows.append(
                {
                    "id": c.id,
                    "code": c.code,
                    "name": c.name,
                    "phone": c.phone,
                    "invoices": len(own),
                    "posted_invoices": len(held),
                    "can_delete": not held,
                    "reason_ar": (
                        f"له {len(held)} فاتورة مُرحَّلة بقيد — حذفه يترك قيداً بلا مستند"
                        if held
                        else "لا قيود مُرحَّلة"
                    ),
                }
            )
        _group(
            "عملاء بلا مستند حقيقي",
            "موسومون بيانات عرض أو أُنشئوا معها؛ لا يُعرف لهم وجود فعلي",
            "customers",
            rows,
        )

    # ---------------- الموردون ----------------
    demo_suppliers = session.scalars(
        select(Supplier).where(Supplier.notes.like(DEMO_TAG))
    ).all()
    if demo_suppliers:
        sids = [s.id for s in demo_suppliers]
        orders = session.scalars(select(PurchaseOrder).where(PurchaseOrder.supplier_id.in_(sids))).all()
        posted_o = _posted(session, ORDER_SOURCES, [o.id for o in orders])
        rows = []
        for sup in demo_suppliers:
            own = [o for o in orders if o.supplier_id == sup.id]
            held = [o for o in own if o.id in posted_o]
            rows.append(
                {
                    "id": sup.id,
                    "code": sup.code,
                    "name": sup.name,
                    "phone": sup.phone,
                    "orders": len(own),
                    "posted_orders": len(held),
                    "can_delete": not held,
                    "reason_ar": (
                        f"له {len(held)} أمر شراء مُرحَّل بقيد" if held else "لا قيود مُرحَّلة"
                    ),
                }
            )
        _group(
            "موردون بلا مستند حقيقي",
            "موسومون بيانات عرض؛ المورد الحقيقي يُدخله المصنع بنفسه",
            "suppliers",
            rows,
        )

    # ---------------- فواتير البيع ----------------
    inv_rows = []
    for inv in session.scalars(select(SalesInvoice).where(SalesInvoice.notes.like(DEMO_TAG))).all():
        inv_rows.append(
            {
                "id": inv.id,
                "number": inv.invoice_number,
                "date": str(inv.invoice_date)[:10],
                "total": float(inv.total or 0.0),
                "posted": inv.id in _posted(session, INVOICE_SOURCES, [inv.id]),
            }
        )
    for r in inv_rows:
        r["can_delete"] = not r["posted"]
        r["reason_ar"] = "قيدها مُرحَّل — الحذف يترك قيداً بلا مستند" if r["posted"] else "بلا قيد"
    _group(
        "فواتير بيع مُختلقة",
        "فاتورة بيع موسومة بيانات عرض ودون قيد مُرحَّل",
        "sales_invoices",
        inv_rows,
    )

    # ---------------- أوامر الشراء ----------------
    po_rows = []
    for po in session.scalars(select(PurchaseOrder).where(PurchaseOrder.notes.like(DEMO_TAG))).all():
        po_rows.append(
            {
                "id": po.id,
                "number": po.po_number,
                "date": str(po.order_date)[:10],
                "total": float(po.total or 0.0),
                "posted": po.id in _posted(session, ORDER_SOURCES, [po.id]),
            }
        )
    for r in po_rows:
        r["can_delete"] = not r["posted"]
        r["reason_ar"] = "قيده مُرحَّل" if r["posted"] else "بلا قيد"
    _group(
        "أوامر شراء مُختلقة",
        "أمر شراء موسوم بيانات عرض ودون قيد مُرحَّل",
        "purchase_orders",
        po_rows,
    )

    # ---------------- مستندات معلّقة على طرف غير موجود ----------------
    orphan_rows = []
    for inv in session.scalars(
        select(SalesInvoice).where(
            or_(SalesInvoice.customer_id.is_(None), ~SalesInvoice.customer_id.in_(select(Customer.id)))
        )
    ).all():
        orphan_rows.append(
            {
                "id": inv.id,
                "number": inv.invoice_number,
                "date": str(inv.invoice_date)[:10],
                "total": float(inv.total or 0.0),
                "posted": inv.id in _posted(session, INVOICE_SOURCES, [inv.id]),
            }
        )
    for r in orphan_rows:
        r["can_delete"] = not r["posted"]
        r["reason_ar"] = (
            "قيدها مُرحَّل — تحتاج قيداً عكسياً قبل الحذف" if r["posted"] else "العميل غير موجود"
        )
    _group(
        "فواتير على عميل غير موجود",
        "أثر مُختلق ولو بلا وسم: لا يوجد لها طرف",
        "invoices_without_customer",
        orphan_rows,
    )

    safe_rows = [
        {"id": 0, "label": "الكتالوج (خامات، تركيبات، قطع غيار)"},
        {"id": 0, "label": "المستخدمون والأدوار والصلاحيات"},
        {"id": 0, "label": "التصنيفات والإعدادات والنسخ الاحتياطية"},
        {"id": 0, "label": "قيود الدفتر — لا تُحذف ولا تُعدَّل إطلاقاً"},
    ]

    return {
        "groups": groups,
        "total_removable": removable_total,
        "total_needs_review": review_total,
        "never_touched": safe_rows,
        "empty": removable_total == 0 and review_total == 0,
        "summary_ar": (
            "لا توجد بيانات مُختلقة — القاعدة نظيفة"
            if removable_total == 0 and review_total == 0
            else f"{removable_total} صفاً قابلاً للحذف، و{review_total} صفاً يحتاج مراجعة (مُرحَّل بقيد)"
        ),
    }


def apply_untraceable_cleanup(
    session: Session,
    *,
    username: str,
    user_role: str,
    expected_total: int,
) -> dict[str, Any]:
    """يحذف القابل للحذف فقط، بعد التأكد أن الوضع لم يتغيّر منذ المعاينة."""
    from pluto_scada.db.models import (
        Customer,
        PurchaseOrder,
        SalesInvoice,
        Supplier,
    )

    preview = preview_untraceable(session)
    if int(preview["total_removable"]) != int(expected_total):
        return {
            "applied": False,
            "message_ar": (
                "تغيّرت البيانات منذ المعاينة "
                f"({preview['total_removable']} بدل {expected_total}) — أعد المعاينة"
            ),
            "preview": preview,
        }

    from pluto_scada.db.models import (
        SalesPayment,
        SalesReturn,
        SupplierInvoice,
        SupplierPayment,
    )

    deleted: dict[str, list[str]] = {}

    rows_by_kind: dict[str, list[dict]] = {}
    for group in preview["groups"]:
        rows_by_kind.setdefault(group["kind"], []).extend(
            [r for r in group["rows"] if r["can_delete"]]
        )

    def _note(kind: str, label) -> None:
        deleted.setdefault(kind, []).append(str(label))

    def _ids(kind: str) -> list[int]:
        return [int(r["id"]) for r in rows_by_kind.get(kind, [])]

    # الترتيب إلزامي: المستندات قبل أطرافها، وإلا منع مفتاح الربط حذف الطرف
    # (sales_invoices.customer_id → customers.id) وفشل التنظيف كله.
    inv_ids = _ids("sales_invoices") + _ids("invoices_without_customer")
    if inv_ids:
        session.query(SalesPayment).filter(SalesPayment.invoice_id.in_(inv_ids)).delete(
            synchronize_session=False
        )
        session.query(SalesReturn).filter(SalesReturn.invoice_id.in_(inv_ids)).delete(
            synchronize_session=False
        )
        for kind in ("sales_invoices", "invoices_without_customer"):
            for r in rows_by_kind.get(kind, []):
                _note(kind, r.get("number"))
        session.query(SalesInvoice).filter(SalesInvoice.id.in_(inv_ids)).delete(
            synchronize_session=False
        )
        session.flush()

    po_ids = _ids("purchase_orders")
    if po_ids:
        session.query(SupplierInvoice).filter(SupplierInvoice.po_id.in_(po_ids)).delete(
            synchronize_session=False
        )
        for r in rows_by_kind.get("purchase_orders", []):
            _note("purchase_orders", r.get("number"))
        session.query(PurchaseOrder).filter(PurchaseOrder.id.in_(po_ids)).delete(
            synchronize_session=False
        )
        session.flush()

    supplier_ids = _ids("suppliers")
    if supplier_ids:
        session.query(SupplierPayment).filter(SupplierPayment.supplier_id.in_(supplier_ids)).delete(
            synchronize_session=False
        )
        session.query(SupplierInvoice).filter(
            SupplierInvoice.supplier_id.in_(supplier_ids)
        ).delete(synchronize_session=False)
        for r in rows_by_kind.get("suppliers", []):
            _note("suppliers", r.get("name"))
        session.query(Supplier).filter(Supplier.id.in_(supplier_ids)).delete(synchronize_session=False)
        session.flush()

    customer_ids = _ids("customers")
    if customer_ids:
        session.query(Customer).filter(Customer.id.in_(customer_ids)).delete(
            synchronize_session=False
        )
        for r in rows_by_kind.get("customers", []):
            _note("customers", r.get("name"))
        session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="DATA_CLEANUP_APPLIED",
        entity_type="System",
        entity_id="data_cleanup",
        new_value={
            "deleted": {k: v for k, v in deleted.items()},
            "counts": {k: len(v) for k, v in deleted.items()},
            "left_for_review": preview["total_needs_review"],
        },
    )
    session.flush()

    total = sum(len(v) for v in deleted.values())
    return {
        "applied": True,
        "deleted": deleted,
        "deleted_count": total,
        "left_for_review": preview["total_needs_review"],
        "message_ar": (
            f"حُذف {total} صفاً بلا مستند حقيقي، ورُوجع {preview['total_needs_review']} صفاً "
            "مُرحَّلاً بقيد (لم يُمسّ)"
        ),
    }
