"""Accounting API — general ledger, trial balance, P&L, supplier payables.

Everything here is read-only except supplier payments; the ledger itself is written by
the operational modules through :mod:`pluto_scada.services.ledger_service`, so an
accountant can never type a journal entry that the documents do not support.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.db.models import (
    Account,
    JournalEntry,
    JournalLine,
    RawMaterialReceipt,
    Supplier,
    SupplierPayment,
)
from pluto_scada.services import finance_report_service as finance
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services import period_service
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now, local_today

router = APIRouter(prefix="/api", tags=["General Ledger & Payables"])

FIN_READ = require_any_perm("report.financial", "recipe.cost", "sales.manage")


# --------------------------------------------------------------------------- #
# Chart of accounts & balances
# --------------------------------------------------------------------------- #
@router.get("/accounting/accounts")
def list_accounts(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    ledger.ensure_chart(session)
    rows = session.scalars(select(Account).order_by(Account.code)).all()
    balances = {
        code: balance
        for code, balance in session.execute(
            select(
                JournalLine.account_code,
                func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0.0),
            ).group_by(JournalLine.account_code)
        ).all()
    }
    return [
        {
            "code": a.code,
            "name_ar": a.name_ar,
            "name_en": a.name_en,
            "account_type": a.account_type,
            "balance": round(float(balances.get(a.code, 0.0)), 2),
        }
        for a in rows
    ]


@router.get("/accounting/trial-balance")
def get_trial_balance(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    ledger.ensure_chart(session)
    return ledger.trial_balance(session, date_from=date_from, date_to=date_to)


@router.get("/accounting/profit-loss")
def get_profit_and_loss(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    return ledger.profit_and_loss(session, date_from=date_from, date_to=date_to)


@router.get("/accounting/ledger/{account_code}")
def get_account_ledger(
    account_code: str,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    return ledger.account_ledger(session, account_code, date_from=date_from, date_to=date_to)


@router.get("/accounting/journal")
def list_journal(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    source_type: Optional[str] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    stmt = select(JournalEntry).order_by(JournalEntry.id.desc()).limit(max(1, min(limit, 500)))
    if date_from:
        stmt = stmt.where(JournalEntry.entry_date >= date_from)
    if date_to:
        stmt = stmt.where(JournalEntry.entry_date <= date_to)
    if source_type:
        stmt = stmt.where(JournalEntry.source_type == source_type)
    entries = session.scalars(stmt).all()
    # كل قيد عكسي يحمل reference = رقم القيد الأصلي — منه نعرف «من عكس ومتى»
    reversal_rows = session.scalars(
        select(JournalEntry).where(JournalEntry.source_type.like("%_REVERSAL"))
    ).all()
    _reversed_set: dict[str, dict] = {}
    for rv in reversal_rows:
        if rv.reference:
            _reversed_set[rv.reference] = {
                "reversal_entry": rv.entry_number,
                "reversed_by": rv.created_by,
                "reversed_at": rv.created_at.strftime("%Y-%m-%d %H:%M:%S") if rv.created_at else None,
            }
    return [
        {
            "entry_number": e.entry_number,
            "entry_date": e.entry_date,
            "description": e.description,
            "source_type": e.source_type,
            "reference": e.reference,
            "id": e.id,
            "total_debit": e.total_debit,
            "total_credit": e.total_credit,
            "created_by": e.created_by,
            "created_at": e.created_at.strftime("%Y-%m-%d %H:%M") if e.created_at else None,
            "is_reversed": e.entry_number in _reversed_set,
            "reversed_by_entry": _reversed_set.get(e.entry_number, {}).get("reversal_entry"),
            "reversed_at": _reversed_set.get(e.entry_number, {}).get("reversed_at"),
            "reversed_by_user": _reversed_set.get(e.entry_number, {}).get("reversed_by"),
            "can_reverse": (e.entry_number not in _reversed_set)
            and not e.source_type.endswith("_REVERSAL"),
            "lines": [
                {
                    "account_code": ln.account_code,
                    "account_name": ln.account_name,
                    "debit": ln.debit,
                    "credit": ln.credit,
                }
                for ln in e.lines
            ],
        }
        for e in entries
    ]


@router.post("/accounting/journal/{entry_id}/reverse")
def reverse_journal_entry(
    entry_id: int,
    payload: dict | None = None,
    ctx: AuthContext = Depends(require_perm("report.financial")),
    session: Session = Depends(get_db),
):
    """عكس قيد مرحّل بقيد عكسي موسوم بمن عكسه ومتى ولماذا — لا حذف في الدفتر."""
    from pluto_scada.services.ledger_service import reverse_and_archive_entry

    entry = session.get(JournalEntry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="القيد غير موجود")
    reason = str((payload or {}).get("reason") or "").strip() or "عكس من شاشة الحسابات"
    try:
        return reverse_and_archive_entry(
            session, entry, reason=reason, username=ctx.username, user_role=ctx.role_code
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# Supplier payables
# --------------------------------------------------------------------------- #
class SupplierPaymentIn(BaseModel):
    supplier_id: int
    amount: float = Field(..., gt=0)
    method: str = "CASH"
    reference: Optional[str] = None
    notes: Optional[str] = None
    # 2.10.8 — تاريخ الصرف الفعلي. كان السند يأخذ **لحظة الإدخال** دائماً: صرف
    # يوم 2026-09-15 يُقيَّد في 2026-12-09، فيظهر رصيد المورد في سبتمبر أعلى
    # مما هو، وحركة الخزينة في ديسمبر لم تحدث.
    paid_at: Optional[str] = None
    paid_date: Optional[str] = None


def _supplier_totals(session: Session, supplier_id: int) -> tuple[float, float]:
    received = session.scalar(
        select(func.coalesce(func.sum(RawMaterialReceipt.total_value), 0.0)).where(
            RawMaterialReceipt.supplier_id == supplier_id,
            RawMaterialReceipt.is_simulated.is_(False),
            # A reversed receipt no longer creates a payable (the ledger entry is reversed too).
            RawMaterialReceipt.status != "REVERSED",
        )
    ) or 0.0
    paid = session.scalar(
        select(func.coalesce(func.sum(SupplierPayment.amount), 0.0)).where(
            SupplierPayment.supplier_id == supplier_id
        )
    ) or 0.0
    return round(float(received), 2), round(float(paid), 2)


@router.get("/supplier-payments")
def list_supplier_payments(
    supplier_id: Optional[int] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    stmt = select(SupplierPayment).order_by(SupplierPayment.id.desc()).limit(200)
    if supplier_id:
        stmt = stmt.where(SupplierPayment.supplier_id == supplier_id)
    rows = session.scalars(stmt).all()
    return [
        {
            "id": p.id,
            "payment_number": p.payment_number,
            "supplier_id": p.supplier_id,
            "supplier_name": (session.get(Supplier, p.supplier_id).name if session.get(Supplier, p.supplier_id) else ""),
            "amount": p.amount,
            "method": p.method,
            "reference": p.reference,
            "paid_at": p.paid_at.strftime("%Y-%m-%d %H:%M"),
            "paid_by": p.paid_by,
        }
        for p in rows
    ]


@router.post("/supplier-payments")
def create_supplier_payment(
    req: SupplierPaymentIn,
    ctx: AuthContext = Depends(require_perm("purchase.manage")),
    session: Session = Depends(get_db),
):
    supplier = session.get(Supplier, req.supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="المورد غير موجود")

    received, paid = _supplier_totals(session, supplier.id)
    outstanding = round(received - paid, 2)
    if req.amount > outstanding + 0.01:
        raise HTTPException(
            status_code=400,
            detail=(
                f"مبلغ السداد ({req.amount:.2f}) أكبر من رصيد المورد المستحق ({outstanding:.2f}) — "
                "راجع أذون الاستلام المسجلة أولاً"
            ),
        )

    from pluto_scada.timeutil import parse_document_datetime

    try:
        paid_at_dt = parse_document_datetime(req.paid_at or req.paid_date, "تاريخ الصرف") or local_now()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    paid_day = paid_at_dt.date().isoformat()
    period_service.assert_open_http(session, paid_day)

    payment = SupplierPayment(
        payment_number=next_serial_code(session, SupplierPayment, "payment_number", "SPAY", width=5, with_year=True),
        supplier_id=supplier.id,
        amount=round(req.amount, 2),
        method=req.method if req.method in ("CASH", "BANK", "CHEQUE") else "CASH",
        reference=req.reference,
        paid_at=paid_at_dt,
        paid_by=ctx.username,
        notes=req.notes,
    )
    session.add(payment)
    session.flush()

    entry = ledger.post_supplier_payment(
        session,
        payment_id=payment.id,
        payment_number=payment.payment_number,
        supplier_name=supplier.name,
        amount=payment.amount,
        method=payment.method,
        paid_date=paid_day,
        username=ctx.username,
    )
    if entry is not None:
        payment.journal_entry_id = entry.id

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CREATE_SUPPLIER_PAYMENT",
        entity_type="SupplierPayment",
        entity_id=payment.payment_number,
        new_value={"supplier": supplier.name, "amount": payment.amount, "method": payment.method},
    )
    return {
        "ok": True,
        "id": payment.id,
        "payment_number": payment.payment_number,
        "amount": payment.amount,
        "journal_entry": entry.entry_number if entry else None,
        "supplier_outstanding": round(received - paid - payment.amount, 2),
        "message_ar": f"تم تسجيل سداد {payment.amount:.2f} للمورد {supplier.name}",
    }


@router.get("/suppliers/{supplier_id}/statement")
def supplier_statement(
    supplier_id: int,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="المورد غير موجود")
    receipts = session.scalars(
        select(RawMaterialReceipt)
        .where(
            RawMaterialReceipt.supplier_id == supplier_id,
            RawMaterialReceipt.is_simulated.is_(False),
            RawMaterialReceipt.status != "REVERSED",
        )
        .order_by(RawMaterialReceipt.id)
    ).all()
    payments = session.scalars(
        select(SupplierPayment).where(SupplierPayment.supplier_id == supplier_id).order_by(SupplierPayment.id)
    ).all()
    received = round(sum(r.total_value or 0.0 for r in receipts), 2)
    paid = round(sum(p.amount or 0.0 for p in payments), 2)
    return {
        "supplier_id": supplier.id,
        "supplier_name": supplier.name,
        "received_total": received,
        "paid_total": paid,
        "outstanding": round(received - paid, 2),
        "receipts": [
            {
                "receipt_number": r.receipt_number,
                "received_at": r.received_at.strftime("%Y-%m-%d"),
                "net_weight_kg": r.net_weight_kg,
                "total_value": r.total_value,
                "supplier_invoice": r.supplier_invoice,
            }
            for r in receipts
        ],
        "payments": [
            {
                "payment_number": p.payment_number,
                "paid_at": p.paid_at.strftime("%Y-%m-%d"),
                "amount": p.amount,
                "method": p.method,
                "reference": p.reference,
            }
            for p in payments
        ],
    }


@router.get("/accounting/ap-aging")
def ap_aging(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    """Outstanding payable per supplier, bucketed by the age of the oldest unpaid receipt."""
    suppliers = session.scalars(select(Supplier).where(Supplier.is_active.is_(True))).all()
    today = local_now().date()
    rows = []
    for sup in suppliers:
        receipts = session.scalars(
            select(RawMaterialReceipt)
            .where(RawMaterialReceipt.supplier_id == sup.id, RawMaterialReceipt.is_simulated.is_(False), RawMaterialReceipt.status != "REVERSED")
            .order_by(RawMaterialReceipt.received_at)
        ).all()
        received = round(sum(r.total_value or 0.0 for r in receipts), 2)
        paid = round(
            float(
                session.scalar(
                    select(func.coalesce(func.sum(SupplierPayment.amount), 0.0)).where(
                        SupplierPayment.supplier_id == sup.id
                    )
                )
                or 0.0
            ),
            2,
        )
        outstanding = round(received - paid, 2)
        if outstanding <= 0.01 and received <= 0:
            continue
        buckets = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
        remaining = outstanding
        for r in reversed(receipts):  # newest first: settle the oldest first conceptually
            if remaining <= 0.01 or not r.total_value:
                break
            age_days = (today - (r.received_at.date() if isinstance(r.received_at, datetime) else today)).days
            key = "0-30" if age_days <= 30 else "31-60" if age_days <= 60 else "61-90" if age_days <= 90 else "90+"
            portion = min(remaining, float(r.total_value))
            buckets[key] += portion
            remaining -= portion
        rows.append(
            {
                "supplier_id": sup.id,
                "supplier_name": sup.name,
                "received_total": received,
                "paid_total": paid,
                "outstanding": outstanding,
                "aging": {k: round(v, 2) for k, v in buckets.items()},
            }
        )
    rows.sort(key=lambda r: r["outstanding"], reverse=True)
    return {
        "rows": rows,
        "total_outstanding": round(sum(r["outstanding"] for r in rows), 2),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# --------------------------------------------------------------------------- #
# Fiscal periods
# --------------------------------------------------------------------------- #
class PeriodCloseIn(BaseModel):
    note: Optional[str] = Field(default=None, max_length=255)


@router.get("/accounting/periods")
def list_fiscal_periods(
    limit: int = 24,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    rows = period_service.list_periods(session, limit)
    return {
        "rows": rows,
        "closed": [r["label"] for r in rows if r["status"] == "CLOSED"],
        "open_current": [r["label"] for r in rows if r["status"] == "OPEN" and r["is_current"]],
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@router.post("/accounting/periods/{year}/{month}/close")
def close_fiscal_period(
    year: int,
    month: int,
    req: PeriodCloseIn | None = None,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    period = period_service.close_period(session, year, month, ctx.username, (req.note if req else None))
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CLOSE_FISCAL_PERIOD",
        entity_type="FiscalPeriod",
        entity_id=period.label if hasattr(period, "label") else f"{year}-{month:02d}",
        new_value={"status": "CLOSED", "note": period.note},
    )
    return {
        "ok": True,
        "period": f"{year}-{month:02d}",
        "status": period.status,
        "closed_by": period.closed_by,
        "message_ar": f"أُقفلت الفترة {year}-{month:02d} — لا يمكن الترحيل فيها بعد الآن",
    }


@router.post("/accounting/periods/{year}/{month}/reopen")
def reopen_fiscal_period(
    year: int,
    month: int,
    req: PeriodCloseIn | None = None,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    period = period_service.reopen_period(session, year, month, ctx.username, (req.note if req else None))
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="REOPEN_FISCAL_PERIOD",
        entity_type="FiscalPeriod",
        entity_id=f"{year}-{month:02d}",
        old_value={"status": "CLOSED"},
        new_value={"status": "OPEN", "reason": req.note if req else None},
    )
    return {
        "ok": True,
        "period": f"{year}-{month:02d}",
        "status": period.status,
        "message_ar": f"أُعيد فتح الفترة {year}-{month:02d} — الترحيل مسموح (الإجراء مسجّل في سجل المراجعة)",
    }


# --------------------------------------------------------------------------- #
# Official tax & closing statements
# --------------------------------------------------------------------------- #
@router.get("/accounting/vat-report")
def vat_return(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(require_any_perm("report.financial", "sales.manage")),
    session: Session = Depends(get_db),
):
    """بيان ضريبة القيمة المضافة: مخرجات المبيعات − مرتجعا​ت − مدخلات المشتريات."""
    return finance.vat_report(session, date_from, date_to)


@router.get("/accounting/vat-report/print", response_class=HTMLResponse)
def vat_return_print(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(require_any_perm("report.financial", "sales.manage")),
    session: Session = Depends(get_db),
):
    data = finance.vat_report(session, date_from, date_to)
    sections = [
        {
            "title": "ملخص الإقرار",
            "kind": "kv",
            "items": [
                ("ضريبة المخرجات (مبيعات)", data["sales"]["vat"]),
                ("ضريبة المرتجعات (خصم)", data["returns"]["vat"]),
                ("صافي ضريبة المخرجات", data["output_vat"]),
                ("ضريبة المدخلات (مشتريات)", data["input_vat"]),
                ("صافي المستحق", data["net_payable"]),
                ("الموقف", data["position_ar"]),
            ],
        },
        {
            "title": "المبيعات الخاضعة للضريبة",
            "kind": "table",
            "columns": ["الفاتورة", "التاريخ", "العميل", "الصافي", "النسبة %", "الضريبة", "الإجمالي"],
            "rows": [
                [r["number"], r["date"], r["customer"], r["net"], r["rate"], r["vat"], r["total"]]
                for r in data["invoices"]
            ],
        },
        {
            "title": "إشعارات دائنة (مرتجعات)",
            "kind": "table",
            "columns": ["الإشعار", "التاريخ", "العميل", "الإجمالي"],
            "rows": [[r["number"], r["date"], r["customer"], r["total"]] for r in data["credit_notes"]],
        },
        {
            "title": "المشتريات",
            "kind": "kv",
            "items": [
                ("عدد أذون الاستلام", data["purchases"]["count"]),
                ("قيمة المشتريات قبل الضريبة", data["purchases"]["net"]),
                ("ضريبة المدخلات المسجلة", data["purchases"]["vat"]),
            ],
        },
    ]
    html = finance.render_finance_html(
        "بيان ضريبة القيمة المضافة",
        f"من {data['date_from']} إلى {data['date_to']}",
        sections,
        data["factory"],
    )
    return HTMLResponse(content=html)


@router.get("/accounting/closing-report")
def closing_statement(
    year: Optional[int] = None,
    month: Optional[int] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    """حزمة إقفال الشهر: الميزان، قائمة الدخل، الضريبة، الأرصدة، وحالة الفترة."""
    today = local_today()
    y = year or int(today[:4])
    m = month or int(today[5:7])
    if not (1 <= m <= 12):
        raise HTTPException(status_code=400, detail="الشهر يجب أن يكون بين 1 و 12")
    return finance.closing_report(session, y, m)


@router.get("/accounting/closing-report/print", response_class=HTMLResponse)
def closing_statement_print(
    year: Optional[int] = None,
    month: Optional[int] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    today = local_today()
    y = year or int(today[:4])
    m = month or int(today[5:7])
    data = finance.closing_report(session, y, m)
    sections = [
        {
            "title": "حالة الفترة",
            "kind": "kv",
            "items": [
                ("الفترة", data["period"]),
                ("الحالة", "مقفلة" if data["status"] == "CLOSED" else "مفتوحة"),
                ("قيود اليومية", data["journal_entries"]),
                ("عدد الفواتير", data["invoices"]),
                ("الميزان متوازن", "نعم" if data["balanced"] else "لا"),
                ("أُقفلت بواسطة", data["closed_by"] or "—"),
            ],
        },
        {
            "title": "قائمة الدخل",
            "kind": "kv",
            "items": [
                ("الإيرادات", data["revenue"]),
                ("المصروفات وتكلفة المبيعات", data["expenses"]),
                ("صافي الربح", data["net_profit"]),
            ],
        },
        {
            "title": "المراكز المالية",
            "kind": "kv",
            "items": [
                ("النقدية والبنك", data["cash_balance"]),
                ("مستحق على العملاء", data["ar_balance"]),
                ("مستحق للموردين", data["ap_balance"]),
                ("مخزون الخامات", data["raw_inventory"]),
                ("مخزون المنتج التام", data["finished_inventory"]),
                ("ضريبة المخرجات", data["vat_output"]),
            ],
        },
        {
            "title": "ميزان المراجعة",
            "kind": "table",
            "columns": ["الحساب", "الاسم", "مدين", "دائن", "الرصيد"],
            "rows": [
                [r["account_code"], r["account_name"], r["debit"], r["credit"], abs(r["balance"])]
                for r in data["trial_balance"]
            ],
        },
    ]
    html = finance.render_finance_html(
        "حزمة إقفال الفترة المالية",
        f"الفترة {data['period']} — من {data['date_from']} إلى {data['date_to']}",
        sections,
        data["factory"],
    )
    return HTMLResponse(content=html)
