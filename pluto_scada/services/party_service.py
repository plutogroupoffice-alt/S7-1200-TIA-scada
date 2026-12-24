"""ملف الطرف الموحّد — العملاء والموردون في مكان واحد.

السبب: كل شاشة (المخزن، المبيعات، المشتريات، التصنيع لدى الغير، المصروفات) كانت
تحسب رصيد الطرف بطريقتها، فظهرت ثلاثة كشوف حساب ورقمين مختلفين لرصيد العميل نفسه.
هذه الوحدة هي **المصدر الوحيد** لحساب رصيد الطرف وحركته وكشفه:

* العميل: فواتير المبيعات − التحصيلات − المرتجعات، زائد فواتير أجرة التصنيع لدى الغير
  − مدفوعاتها، مع أرصدة خاماته (الأمانة) وحركة كل مستند.
* المورد: استلامات الخامات المعتمدة (أساس المستحق كما في تقرير أعمار الديون) −
  دفعات المورد. فواتير المورد تُعرض كمستندات مطابقة فقط ولا تُجمع مرة ثانية.

كل الأرقام تُحسب من المستندات نفسها، والشاشات تستهلك نفس الـJSON فلا يختلف رقم بينها.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    Customer,
    RawMaterialReceipt,
    SalesInvoice,
    SalesPayment,
    SalesReturn,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    TollCollection,
    TollFeeInvoice,
    TollFeePayment,
    TollWorkOrder,
)
from pluto_scada.services import toll_service
from pluto_scada.timeutil import local_now, local_today

AGING_KEYS = ("not_due", "0-30", "31-60", "61-90", "90+")


def _r(value: Any) -> float:
    """تقريب مالي بمنزلتين — لا يُستخدم لتخزين أي قيمة، للعرض فقط."""
    try:
        return round(float(value or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _day_str(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")


def _age_bucket(base_day: str, amount: float, buckets: dict[str, float]) -> None:
    if amount <= 0.01:
        return
    today = date.fromisoformat(local_today())
    try:
        base = date.fromisoformat(base_day[:10])
    except ValueError:
        base = today
    days = (today - base).days
    if days < 0:
        buckets["not_due"] += amount
    elif days <= 30:
        buckets["0-30"] += amount
    elif days <= 60:
        buckets["31-60"] += amount
    elif days <= 90:
        buckets["61-90"] += amount
    else:
        buckets["90+"] += amount


def _in_range(day: str, date_from: Optional[str], date_to: Optional[str]) -> bool:
    d = (day or "")[:10]
    if date_from and d and d < date_from:
        return False
    if date_to and d and d > date_to:
        return False
    return True


# --------------------------------------------------------------------------- #
# كشف حساب العميل (مبيعات + تصنيع لدى الغير + أمانة خامات)
# --------------------------------------------------------------------------- #
def customer_account(
    session: Session,
    customer_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict[str, Any]:
    cust = session.get(Customer, customer_id)
    if cust is None:
        raise LookupError("العميل غير موجود")

    ledger: list[dict[str, Any]] = []

    # ---- 1) فواتير المبيعات ومدفوعاتها ومرتجعاتها ----
    invoices = session.scalars(
        select(SalesInvoice).where(
            SalesInvoice.customer_id == customer_id,
            SalesInvoice.status != "CANCELLED",
        )
    ).all()
    paid_by_invoice: dict[int, float] = defaultdict(float)
    for pay, inv in session.execute(
        select(SalesPayment, SalesInvoice)
        .join(SalesInvoice, SalesInvoice.id == SalesPayment.invoice_id)
        .where(SalesInvoice.customer_id == customer_id)
    ).all():
        paid_by_invoice[inv.id] += _r(pay.amount)
        ledger.append(
            {
                "date": _day_str(pay.paid_at),
                "kind": "SALES_PAYMENT",
                "kind_ar": "تحصيل",
                "reference": pay.reference or inv.invoice_number,
                "description": f"تحصيل على فاتورة {inv.invoice_number} ({pay.method})",
                "debit": 0.0,
                "credit": _r(pay.amount),
                "qty_kg": None,
            }
        )

    for inv in invoices:
        ledger.append(
            {
                "date": _day_str(inv.invoice_date),
                "kind": "SALES_INVOICE",
                "kind_ar": "فاتورة مبيعات",
                "reference": inv.invoice_number,
                "description": f"فاتورة مبيعات — {inv.payment_terms}",
                "debit": _r(inv.total),
                "credit": 0.0,
                "qty_kg": None,
                "due_date": inv.due_date,
                "status": inv.status,
            }
        )
        # مدفوعات مسجّلة على الفاتورة بلا سند قبض منفصل (ترحيل قديم/تسوية)
        gap = _r(_r(inv.paid_amount) - paid_by_invoice.get(inv.id, 0.0))
        if abs(gap) >= 0.01:
            ledger.append(
                {
                    "date": _day_str(inv.invoice_date),
                    "kind": "SALES_PAYMENT",
                    "kind_ar": "مدفوعات مسجّلة",
                    "reference": inv.invoice_number,
                    "description": "مدفوعات مسجّلة على الفاتورة (بدون سند منفصل)",
                    "debit": 0.0,
                    "credit": gap,
                    "qty_kg": None,
                }
            )

    returns = session.scalars(
        select(SalesReturn).where(
            SalesReturn.customer_id == customer_id, SalesReturn.status != "CANCELLED"
        )
    ).all()
    for ret in returns:
        ledger.append(
            {
                "date": _day_str(ret.return_date),
                "kind": "SALES_RETURN",
                "kind_ar": "مرتجع مبيعات",
                "reference": ret.return_number,
                "description": ret.reason or "مرتجع مبيعات",
                "debit": 0.0,
                "credit": _r(ret.total_amount),
                "qty_kg": _r(ret.total_qty_kg),
            }
        )

    # ---- 2) التصنيع لدى الغير: فواتير الأجرة ومدفوعاتها ----
    toll_invoices = session.scalars(
        select(TollFeeInvoice).where(
            TollFeeInvoice.customer_id == customer_id,
            TollFeeInvoice.status != "CANCELLED",
        )
    ).all()
    toll_paid_by_invoice: dict[int, float] = defaultdict(float)
    for pay, inv in session.execute(
        select(TollFeePayment, TollFeeInvoice)
        .join(TollFeeInvoice, TollFeeInvoice.id == TollFeePayment.invoice_id)
        .where(TollFeeInvoice.customer_id == customer_id)
    ).all():
        toll_paid_by_invoice[inv.id] += _r(pay.amount)
        ledger.append(
            {
                "date": _day_str(pay.paid_at),
                "kind": "TOLL_PAYMENT",
                "kind_ar": "تحصيل أجرة تصنيع",
                "reference": pay.reference or inv.invoice_number,
                "description": f"تحصيل على فاتورة تصنيع {inv.invoice_number} ({pay.method})",
                "debit": 0.0,
                "credit": _r(pay.amount),
                "qty_kg": None,
            }
        )
    for inv in toll_invoices:
        ledger.append(
            {
                "date": _day_str(inv.invoice_date),
                "kind": "TOLL_INVOICE",
                "kind_ar": "فاتورة تصنيع لدى الغير",
                "reference": inv.invoice_number,
                "description": "أجرة تصنيع" if inv.kind == "FEE" else "خامة محسوبة على العميل",
                "debit": _r(inv.total),
                "credit": 0.0,
                "qty_kg": _r(inv.qty_kg),
                "due_date": inv.invoice_date,
                "status": inv.status,
            }
        )
        gap = _r(_r(inv.paid_amount) - toll_paid_by_invoice.get(inv.id, 0.0))
        if abs(gap) >= 0.01:
            ledger.append(
                {
                    "date": _day_str(inv.invoice_date),
                    "kind": "TOLL_PAYMENT",
                    "kind_ar": "مدفوعات مسجّلة",
                    "reference": inv.invoice_number,
                    "description": "مدفوعات مسجّلة على فاتورة التصنيع",
                    "debit": 0.0,
                    "credit": gap,
                    "qty_kg": None,
                }
            )

    collections = session.scalars(
        select(TollCollection)
        .where(TollCollection.customer_id == customer_id)
        .order_by(TollCollection.collected_at)
    ).all()
    # Allocated payments already appear above. Only unallocated cash is an additional credit.
    on_account = 0.0
    for collection in collections:
        credit = _r(collection.amount - collection.allocated_amount)
        if credit > 0:
            on_account += credit
            ledger.append({"date": _day_str(collection.collected_at), "kind": "TOLL_CREDIT", "kind_ar": "دفعة على الحساب",
                           "reference": collection.collection_number, "description": "رصيد دائن غير موزّع على فاتورة",
                           "debit": 0.0, "credit": credit, "qty_kg": None})
    toll_orders = session.scalars(
        select(TollWorkOrder)
        .where(TollWorkOrder.customer_id == customer_id)
        .order_by(TollWorkOrder.id.desc())
    ).all()

    # ---- 3) الترتيب والرصيد الجاري ----
    ledger.sort(key=lambda r: (r["date"] or "", r["kind"]))
    running = 0.0
    for row in ledger:
        running = _r(running + row["debit"] - row["credit"])
        row["balance"] = running

    period_rows = [r for r in ledger if _in_range(r["date"], date_from, date_to)]
    period_balance = _r(sum(r["debit"] - r["credit"] for r in period_rows))

    # ---- 4) الأرصدة وأعمار الديون (كما هي الآن، لا تتأثر بفلتر الفترة) ----
    sales_invoiced = _r(sum(i.total for i in invoices))
    sales_paid = _r(sum(i.paid_amount for i in invoices))
    sales_returns = _r(sum(r.total_amount for r in returns))
    toll_invoiced = _r(sum(i.total for i in toll_invoices))
    toll_paid = _r(sum(i.paid_amount for i in toll_invoices) + on_account)
    outstanding = _r(sales_invoiced - sales_paid - sales_returns + toll_invoiced - toll_paid)

    aging = {k: 0.0 for k in AGING_KEYS}
    for inv in invoices:
        remaining = _r(_r(inv.total) - _r(inv.paid_amount))
        _age_bucket(_day_str(inv.due_date or inv.invoice_date), remaining, aging)
    for inv in toll_invoices:
        remaining = _r(_r(inv.total) - _r(inv.paid_amount))
        _age_bucket(_day_str(inv.invoice_date), remaining, aging)
    # المرتجع يخصم من أقدم شريحة مديونية
    leftover_return = sales_returns
    for key in ("90+", "61-90", "31-60", "0-30", "not_due"):
        if leftover_return <= 0:
            break
        cut = min(aging[key], leftover_return)
        aging[key] = _r(aging[key] - cut)
        leftover_return = _r(leftover_return - cut)

    credit_limit = _r(cust.credit_limit)
    materials = toll_service.balances(session, customer_id)
    finished = toll_service.finished_goods(session, customer_id=customer_id, only_remaining=True)

    return {
        "kind": "customer",
        "party": {
            "id": cust.id,
            "code": cust.code,
            "name": cust.name,
            "contact_person": cust.contact_person,
            "phone": cust.phone,
            "address": cust.address,
            "tax_info": cust.tax_info,
            "account_status": cust.account_status,
            "credit_limit": credit_limit,
            "customer_type": getattr(cust, "customer_type", "RETAIL"),
            "payment_terms_days": int(getattr(cust, "payment_terms_days", 0) or 0),
            "notes": cust.notes,
        },
        "totals": {
            "sales_invoiced": sales_invoiced,
            "sales_collected": sales_paid,
            "sales_returns": sales_returns,
            "sales_outstanding": _r(sales_invoiced - sales_paid - sales_returns),
            "toll_invoiced": toll_invoiced,
            "toll_collected": toll_paid,
            "toll_outstanding": _r(toll_invoiced - toll_paid),
            "outstanding": outstanding,
            "credit_limit": credit_limit,
            "credit_available": _r(max(0.0, credit_limit - outstanding)) if credit_limit > 0 else None,
            "period_debit": _r(sum(r["debit"] for r in period_rows)),
            "period_credit": _r(sum(r["credit"] for r in period_rows)),
            "period_balance": period_balance,
            "materials_balance_kg": _r(sum(m.get("balance_kg", 0.0) for m in materials)),
            "finished_goods_kg": _r(sum(f.get("qty_remaining_kg", 0.0) for f in finished)),
            "finished_goods_count": len(finished),
        },
        "aging": {k: _r(v) for k, v in aging.items()},
        "ledger": period_rows,
        "documents": {
            "sales_invoices": [
                {
                    "id": i.id,
                    "number": i.invoice_number,
                    "date": _day_str(i.invoice_date),
                    "due_date": i.due_date,
                    "total": _r(i.total),
                    "paid": _r(i.paid_amount),
                    "status": i.status,
                }
                for i in invoices
            ],
            "sales_returns": [
                {
                    "id": r.id,
                    "number": r.return_number,
                    "date": _day_str(r.return_date),
                    "total": _r(r.total_amount),
                    "qty_kg": _r(r.total_qty_kg),
                    "reason": r.reason,
                }
                for r in returns
            ],
            "toll_invoices": [
                {
                    "id": i.id,
                    "number": i.invoice_number,
                    "date": _day_str(i.invoice_date),
                    "total": _r(i.total),
                    "paid": _r(i.paid_amount),
                    "status": i.status,
                    "kind": i.kind,
                }
                for i in toll_invoices
            ],
            "toll_collections": [
                {
                    "id": c.id,
                    "number": c.collection_number,
                    "date": _day_str(c.collected_at),
                    "amount": _r(c.amount),
                    "allocated": _r(c.allocated_amount),
                    "method": c.method,
                    "reference": c.reference,
                }
                for c in collections
            ],
            "toll_orders": [
                {
                    "id": w.id,
                    "number": w.order_number,
                    "released_at": _day_str(w.released_at),
                    "required_kg": _r(w.qty_required_kg),
                    "produced_kg": _r(w.qty_produced_kg),
                    "fee_per_kg": float(w.fee_per_kg or 0.0),
                    "status": w.status,
                }
                for w in toll_orders
            ],
        },
        "materials": materials,
        "finished_goods": finished,
        "finished_goods_owner_ar": "أمانة العميل — منتج تام لم يُسلَّم بعد",
        "period": {"date_from": date_from, "date_to": date_to},
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# --------------------------------------------------------------------------- #
# كشف حساب المورد (استلامات − دفعات، وفواتير المورد كمستندات مطابقة)
# --------------------------------------------------------------------------- #
def supplier_account(
    session: Session,
    supplier_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict[str, Any]:
    sup = session.get(Supplier, supplier_id)
    if sup is None:
        raise LookupError("المورد غير موجود")

    receipts = session.scalars(
        select(RawMaterialReceipt)
        .where(
            RawMaterialReceipt.supplier_id == supplier_id,
            RawMaterialReceipt.is_simulated.is_(False),
            RawMaterialReceipt.status != "REVERSED",
        )
        .order_by(RawMaterialReceipt.received_at)
    ).all()
    payments = session.scalars(
        select(SupplierPayment)
        .where(SupplierPayment.supplier_id == supplier_id)
        .order_by(SupplierPayment.paid_at)
    ).all()
    invoices = session.scalars(
        select(SupplierInvoice)
        .where(SupplierInvoice.supplier_id == supplier_id, SupplierInvoice.status != "REJECTED")
        .order_by(SupplierInvoice.invoice_date)
    ).all()

    ledger: list[dict[str, Any]] = []
    for rcpt in receipts:
        ledger.append(
            {
                "date": _day_str(rcpt.received_at),
                "kind": "PURCHASE_RECEIPT",
                "kind_ar": "استلام خامة",
                "reference": rcpt.receipt_number,
                "description": f"استلام خامة — صافي {rcpt.net_weight_kg:,.2f} كجم",
                "debit": 0.0,  # الاستلام يزيد المستحق علينا (دائن من منظورنا)
                "credit": _r(rcpt.total_value),
                "qty_kg": _r(rcpt.net_weight_kg),
            }
        )
    for pay in payments:
        ledger.append(
            {
                "date": _day_str(pay.paid_at),
                "kind": "SUPPLIER_PAYMENT",
                "kind_ar": "دفعة للمورد",
                "reference": pay.payment_number,
                "description": f"دفعة ({pay.method})" + (f" — {pay.reference}" if pay.reference else ""),
                "debit": _r(pay.amount),
                "credit": 0.0,
                "qty_kg": None,
            }
        )

    ledger.sort(key=lambda r: (r["date"] or "", r["kind"]))
    running = 0.0
    for row in ledger:
        running = _r(running + row["credit"] - row["debit"])
        row["balance"] = running

    period_rows = [r for r in ledger if _in_range(r["date"], date_from, date_to)]

    received = _r(sum(r.total_value or 0.0 for r in receipts))
    paid = _r(sum(p.amount or 0.0 for p in payments))
    # 2.10.6 — ضريبة المدخلات على فواتير الموردين دين مستحق للمورد أيضاً.
    #
    # الاستلامات تُسجّل قيمة البضاعة فقط دائنة على المورد (السعر الصافي)، بينما قيد فاتورة
    # المورد في دفتر اليومية يسجّل **الضريبة** وحدها دائنة على المورد (لأن البضاعة سُجّلت
    # عند الاستلام). بترك الضريبة خارج الحساب هنا كان رصيد المورد أقل من رصيده في الدفتر
    # بمقدار 903,924 جنيهاً في بيانات العرض — أي أن الشاشة كانت تقول إننا مدينون للموردين
    # بأقل مما نَدين به فعلاً، وتقرير الأعمار يوزّع مبالغ ناقصة.
    invoices_total_tax = _r(
        sum(float(i.tax_amount or 0.0) for i in invoices if (i.status or "").upper() != "REJECTED")
    )
    outstanding = _r(received + invoices_total_tax - paid)

    # أعمار المستحق: تخصيص الدفعات على الأقدم أولاً (FIFO) ثم تقادم المتبقي فقط.
    #
    # كل استلام يُحمَّل بضريبة الفاتورة المرتبطة به إن وُجدت (نفس التاريخ)، وإلا بلا ضريبة.
    # بهذا يساوي مجموع السلال إجمالي المستحق بالضبط — وهو شرط أي تقرير أعمار سليم.
    tax_by_invoice: dict[str, float] = {}
    for i in invoices:
        if (i.status or "").upper() == "REJECTED":
            continue
        key = (i.invoice_number or "").strip()
        if key:
            tax_by_invoice[key] = _r(tax_by_invoice.get(key, 0.0) + float(i.tax_amount or 0.0))
    tax_left = _r(sum(tax_by_invoice.values()))

    remaining_paid = paid
    aging = {k: 0.0 for k in AGING_KEYS}
    for rcpt in receipts:
        value = _r(rcpt.total_value)
        # ضريبة الفاتورة التي تحمل نفس رقم فاتورة المورد على هذا الاستلام
        inv_no = (getattr(rcpt, "supplier_invoice", None) or "").strip()
        if inv_no and inv_no in tax_by_invoice:
            value = _r(value + tax_by_invoice.pop(inv_no))
            tax_left = _r(tax_left - (value - _r(rcpt.total_value)))
        if remaining_paid >= value:
            remaining_paid = _r(remaining_paid - value)
            continue
        value = _r(value - remaining_paid)
        remaining_paid = 0.0
        _age_bucket(_day_str(rcpt.received_at), value, aging)

    # أي ضريبة لم تُطابق استلاماً تُسنَد إلى أقدم استلام (وإلا اختل مجموع السلال).
    # مورد بفواتير بلا استلامات: تُسنَد إلى تاريخ أقدم فاتورة، وإن لم توجد فإلى اليوم —
    # بلا هذا كان التقرير ينهار على مورد بلا حركة (None لا يصلح تاريخاً).
    if tax_left > 0.005:
        if receipts:
            base_day = _day_str(receipts[0].received_at)
        elif invoices:
            base_day = _day_str(min((i.invoice_date for i in invoices), key=str))
        else:
            base_day = local_today()
        _age_bucket(base_day, tax_left, aging)

    return {
        "kind": "supplier",
        "party": {
            "id": sup.id,
            "code": sup.code,
            "name": sup.name,
            "contact_person": sup.contact_person,
            "phone": sup.phone,
            "address": sup.address,
            "tax_info": sup.tax_info,
            "notes": sup.notes,
        },
        "totals": {
            "received_total": received,
            "paid_total": paid,
            "outstanding": outstanding,
            "period_debit": _r(sum(r["debit"] for r in period_rows)),
            "period_credit": _r(sum(r["credit"] for r in period_rows)),
            "period_balance": _r(sum(r["credit"] - r["debit"] for r in period_rows)),
            "invoices_total": _r(sum(i.total for i in invoices)),
            "invoices_tax_total": invoices_total_tax,
            "receipts_count": len(receipts),
            "payments_count": len(payments),
        },
        "aging": {k: _r(v) for k, v in aging.items()},
        "ledger": period_rows,
        "documents": {
            "receipts": [
                {
                    "number": r.receipt_number,
                    "date": _day_str(r.received_at),
                    "net_weight_kg": _r(r.net_weight_kg),
                    "total_value": _r(r.total_value),
                    "supplier_invoice": r.supplier_invoice,
                }
                for r in receipts
            ],
            "payments": [
                {
                    "number": p.payment_number,
                    "date": _day_str(p.paid_at),
                    "amount": _r(p.amount),
                    "method": p.method,
                    "reference": p.reference,
                }
                for p in payments
            ],
            "supplier_invoices": [
                {
                    "id": i.id,
                    "number": i.invoice_number,
                    "date": _day_str(i.invoice_date),
                    "total": _r(i.total),
                    "status": i.status,
                    "match_status": i.match_status,
                }
                for i in invoices
            ],
        },
        "materials": [],
        "period": {"date_from": date_from, "date_to": date_to},
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": (
            "أساس المستحق: قيمة استلامات الخامات المعتمدة + ضريبة المدخلات على فواتير الموردين "
            "ناقص الدفعات. الضريبة تُضاف لأن الاستلام يسجّل قيمة البضاعة فقط، وقيد الفاتورة "
            "يسجّل الضريبة وحدها — فلا تُحسب البضاعة مرتين."
        ),
    }


# --------------------------------------------------------------------------- #
# دليل الأطراف (قائمة واحدة بأرصدة) — تُغذّي شاشة «العملاء والموردون»
# --------------------------------------------------------------------------- #
def customers_directory(session: Session) -> list[dict[str, Any]]:
    sales = {
        row[0]: (_r(row[1]), _r(row[2]))
        for row in session.execute(
            select(
                SalesInvoice.customer_id,
                func.coalesce(func.sum(SalesInvoice.total), 0.0),
                func.coalesce(func.sum(SalesInvoice.paid_amount), 0.0),
            )
            .where(SalesInvoice.status != "CANCELLED")
            .group_by(SalesInvoice.customer_id)
        ).all()
    }
    returns = {
        row[0]: _r(row[1])
        for row in session.execute(
            select(SalesReturn.customer_id, func.coalesce(func.sum(SalesReturn.total_amount), 0.0))
            .where(SalesReturn.status != "CANCELLED")
            .group_by(SalesReturn.customer_id)
        ).all()
    }
    toll = {
        row[0]: (_r(row[1]), _r(row[2]))
        for row in session.execute(
            select(
                TollFeeInvoice.customer_id,
                func.coalesce(func.sum(TollFeeInvoice.total), 0.0),
                func.coalesce(func.sum(TollFeeInvoice.paid_amount), 0.0),
            )
            .where(TollFeeInvoice.status != "CANCELLED")
            .group_by(TollFeeInvoice.customer_id)
        ).all()
    }
    on_account = dict(session.execute(select(TollCollection.customer_id,
        func.sum(TollCollection.amount - TollCollection.allocated_amount)).group_by(TollCollection.customer_id)).all())
    last_doc: dict[int, str] = {}
    for cid, day in session.execute(
        select(SalesInvoice.customer_id, func.max(SalesInvoice.invoice_date)).group_by(
            SalesInvoice.customer_id
        )
    ).all():
        if day:
            last_doc[cid] = max(last_doc.get(cid, ""), str(day))
    for cid, day in session.execute(
        select(TollFeeInvoice.customer_id, func.max(TollFeeInvoice.invoice_date)).group_by(
            TollFeeInvoice.customer_id
        )
    ).all():
        if day:
            last_doc[cid] = max(last_doc.get(cid, ""), str(day))

    out = []
    for cust in session.scalars(select(Customer).order_by(Customer.name)).all():
        s_inv, s_paid = sales.get(cust.id, (0.0, 0.0))
        t_inv, t_paid = toll.get(cust.id, (0.0, 0.0))
        t_paid += on_account.get(cust.id, 0.0)
        balance = _r(s_inv - s_paid - returns.get(cust.id, 0.0) + t_inv - t_paid)
        out.append(
            {
                "id": cust.id,
                "code": cust.code,
                "name": cust.name,
                "phone": cust.phone,
                "contact_person": cust.contact_person,
                "address": cust.address,
                "tax_info": cust.tax_info,
                "account_status": cust.account_status,
                "credit_limit": _r(cust.credit_limit),
                "customer_type": getattr(cust, "customer_type", "RETAIL"),
                "sales_invoiced": s_inv,
                "toll_invoiced": t_inv,
                "outstanding": balance,
                "is_toll": bool(t_inv),
                "last_document": last_doc.get(cust.id),
                "notes": cust.notes,
                "payment_terms_days": cust.payment_terms_days,
            }
        )
    return out


def suppliers_directory(session: Session) -> list[dict[str, Any]]:
    received = {
        row[0]: (_r(row[1]), int(row[2] or 0))
        for row in session.execute(
            select(
                RawMaterialReceipt.supplier_id,
                func.coalesce(func.sum(RawMaterialReceipt.total_value), 0.0),
                func.count(RawMaterialReceipt.id),
            )
            .where(
                RawMaterialReceipt.is_simulated.is_(False),
                RawMaterialReceipt.status != "REVERSED",
            )
            .group_by(RawMaterialReceipt.supplier_id)
        ).all()
    }
    paid = {
        row[0]: _r(row[1])
        for row in session.execute(
            select(SupplierPayment.supplier_id, func.coalesce(func.sum(SupplierPayment.amount), 0.0))
            .group_by(SupplierPayment.supplier_id)
        ).all()
    }
    # 2.10.6 — ضريبة المدخلات على فواتير الموردين جزء من المستحق (مطابقة لدفتر اليومية).
    # بغير هذا كان دليل الموردين يعرض رصيداً أقل من رصيد الدفتر بالفارق الضريبي كله
    # (903,924 جنيهاً في بيانات العرض) لما فيه من تشويه لقرار السداد وأعمار الديون.
    tax = {
        row[0]: _r(row[1])
        for row in session.execute(
            select(SupplierInvoice.supplier_id, func.coalesce(func.sum(SupplierInvoice.tax_amount), 0.0))
            .where(SupplierInvoice.status != "REJECTED")
            .group_by(SupplierInvoice.supplier_id)
        ).all()
    }
    last_doc: dict[int, str] = {}
    for sid, day in session.execute(
        select(RawMaterialReceipt.supplier_id, func.max(RawMaterialReceipt.received_at)).group_by(
            RawMaterialReceipt.supplier_id
        )
    ).all():
        if day:
            last_doc[sid] = _day_str(day)

    out = []
    for sup in session.scalars(select(Supplier).order_by(Supplier.name)).all():
        rec, cnt = received.get(sup.id, (0.0, 0))
        pay = paid.get(sup.id, 0.0)
        sup_tax = tax.get(sup.id, 0.0)
        out.append(
            {
                "id": sup.id,
                "code": sup.code,
                "name": sup.name,
                "phone": sup.phone,
                "contact_person": sup.contact_person,
                "address": sup.address,
                "tax_info": sup.tax_info,
                "received_total": rec,
                "invoices_tax_total": sup_tax,
                "paid_total": pay,
                "outstanding": _r(rec + sup_tax - pay),
                "receipts_count": cnt,
                "last_document": last_doc.get(sup.id),
                "notes": sup.notes,
                "account_status": "ACTIVE" if sup.is_active else "CLOSED",
            }
        )
    return out


# --------------------------------------------------------------------------- #
# منع تكرار الأطراف
# --------------------------------------------------------------------------- #
_LEGAL_WORDS = ("شركة", "مؤسسة", "مصنع", "مزارع", "مزرعة", "مجموعة", "جروب", "وشركاه", "co", "ltd", "llc")


def normalize_name(name: str) -> str:
    """اسم مبسّط للمقارنة: بلا تشكيل/ألقاب قانونية/رموز، ومسافات موحّدة."""
    txt = (name or "").strip().lower()
    txt = re.sub(r"[\u064B-\u0652\u0640]", "", txt)  # تشكيل وتطويل
    txt = re.sub(r"[^\w\u0600-\u06FF\s]", " ", txt)
    words = [w for w in txt.split() if w not in _LEGAL_WORDS]
    return " ".join(words)


def normalize_phone(phone: Optional[str]) -> str:
    digits = re.sub(r"\D", "", phone or "")
    return digits[-9:] if len(digits) >= 9 else digits


def find_duplicates(
    session: Session,
    kind: str,
    name: str = "",
    phone: Optional[str] = None,
    tax_info: Optional[str] = None,
    exclude_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """أطراف مشابهة قبل التسجيل: نفس الاسم بعد التبسيط، أو نفس الهاتف، أو نفس الرقم الضريبي."""
    model = Customer if kind == "customer" else Supplier
    rows = session.scalars(select(model)).all()
    target_name = normalize_name(name)
    target_phone = normalize_phone(phone)
    target_tax = re.sub(r"\D", "", tax_info or "")

    found: list[dict[str, Any]] = []
    for row in rows:
        if exclude_id and row.id == exclude_id:
            continue
        reasons: list[str] = []
        row_name = normalize_name(row.name)
        if target_name and row_name:
            if row_name == target_name:
                reasons.append("نفس الاسم")
            else:
                # تشابه قوي: اسم داخل اسم (مثال «النيل» و«شركة النيل لتجارة الخامات»)
                shorter, longer = sorted((row_name, target_name), key=len)
                if len(shorter) >= 4 and shorter in longer:
                    reasons.append("اسم متشابه")
        if target_phone and normalize_phone(getattr(row, "phone", None)) == target_phone:
            reasons.append("نفس الهاتف")
        row_tax = re.sub(r"\D", "", getattr(row, "tax_info", None) or "")
        if target_tax and row_tax and row_tax == target_tax:
            reasons.append("نفس الرقم الضريبي")
        if reasons:
            found.append(
                {
                    "id": row.id,
                    "code": row.code,
                    "name": row.name,
                    "phone": getattr(row, "phone", None),
                    "reasons": reasons,
                    "reasons_ar": " · ".join(reasons),
                }
            )
    found.sort(key=lambda r: -len(r["reasons"]))
    return found[:10]


def search_parties(session: Session, kind: str, needle: str) -> list[dict[str, Any]]:
    """بحث موحّد في الأطراف (اسم/كود/هاتف) — يُستخدم في قوائم الاختيار بدل قوائم مبعثرة."""
    model = Customer if kind == "customer" else Supplier
    q = (needle or "").strip()
    stmt = select(model)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(model.name.ilike(like), model.code.ilike(like), model.phone.ilike(like)))
    rows = session.scalars(stmt.order_by(model.name).limit(50)).all()
    return [{"id": r.id, "code": r.code, "name": r.name, "phone": getattr(r, "phone", None)} for r in rows]
