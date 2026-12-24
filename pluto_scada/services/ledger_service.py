"""Double-entry general ledger for the plant.

Every commercial event — a sales invoice, a receipt, a payment, a return, a completed
batch — is turned into *one balanced journal entry* here. Nothing in this module invents
numbers: it only distributes the amounts that the operational modules already computed
onto the chart of accounts, so the trial balance, the P&L and the balance sheet always
agree with the invoices, the warehouse and the production records.

Accounting rules implemented
----------------------------
Sales invoice      Dr 1100 AR            Cr 4000 Revenue (net)  · Cr 2100 VAT payable
Cost of sales      Dr 5000 COGS          Cr 1210 Finished goods
Customer payment   Dr 1000/1010 Cash/Bank  Cr 1100 AR
Sales return       Dr 4010 Sales returns · Dr 2100 VAT   Cr 1100 AR   (+ restock)
Raw receipt        Dr 1200 Raw materials  Cr 2000 AP     (+ 1300 input VAT when taxed)
Supplier payment   Dr 2000 AP             Cr 1000/1010 Cash/Bank
Batch completion   Dr 1210 Finished goods Cr 1200 Raw materials (actual consumption cost)

Corrections are made with reversing entries — a posted entry is never mutated, which is
exactly what an auditor expects to see.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import Account, JournalEntry, JournalLine
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code

# --------------------------------------------------------------------------- #
# Chart of accounts (code → Arabic/English name, type)
# --------------------------------------------------------------------------- #
CHART: tuple[tuple[str, str, str, str], ...] = (
    ("1000", "النقدية بالصندوق", "Cash on hand", "ASSET"),
    ("1010", "النقدية بالبنك", "Cash at bank", "ASSET"),
    ("1100", "العملاء (مدينون)", "Accounts receivable", "ASSET"),
    ("1200", "مخزون الخامات", "Raw materials inventory", "ASSET"),
    ("1210", "مخزون المنتج التام", "Finished goods inventory", "ASSET"),
    ("1300", "ضريبة القيمة المضافة — مشتريات", "VAT receivable (input)", "ASSET"),
    ("1400", "خامات تحت التوريد (فُوترت ولم تُستلم)", "Goods in transit / GR-IR clearing", "ASSET"),
    ("1215", "مخزون قطع الغيار", "Spare parts inventory", "ASSET"),
    ("1500", "الأصول الثابتة", "Fixed assets — cost", "ASSET"),
    ("1515", "مجمع إهلاك الأصول الثابتة", "Accumulated depreciation", "ASSET"),
    ("2000", "الموردون (دائنون)", "Accounts payable", "LIABILITY"),
    ("2100", "ضريبة القيمة المضافة — مبيعات", "VAT payable (output)", "LIABILITY"),
    ("2200", "تأمينات وخصومات مستحقة", "Social insurance & withholdings payable", "LIABILITY"),
    ("3000", "رأس المال", "Capital", "EQUITY"),
    ("3100", "الأرباح المحتجزة", "Retained earnings", "EQUITY"),
    ("4000", "إيرادات المبيعات", "Sales revenue", "REVENUE"),
    ("4010", "مردودات ومسموحات المبيعات", "Sales returns & allowances", "REVENUE"),
    ("5000", "تكلفة المبيعات", "Cost of goods sold", "EXPENSE"),
    ("5100", "مصروفات تشغيلية", "Operating expenses", "EXPENSE"),
    ("5110", "الرواتب والأجور", "Salaries & wages", "EXPENSE"),
    ("5120", "صيانة خارجية ومقاولون", "External maintenance & contractors", "EXPENSE"),
    ("5130", "كهرباء ومياه ومرافق", "Utilities — power, water, fuel", "EXPENSE"),
    ("5140", "نقل وشحن", "Transport & freight", "EXPENSE"),
    ("5150", "إيجارات", "Rent", "EXPENSE"),
    ("5160", "مصروفات إدارية ونثريات", "Administrative & general", "EXPENSE"),
    ("5170", "تسويق وعمولات بيع", "Marketing & sales commissions", "EXPENSE"),
    ("5180", "رسوم حكومية وتأمينات", "Government fees & insurance", "EXPENSE"),
    ("5190", "مصروفات أخرى", "Other expenses", "EXPENSE"),
    ("5200", "قطع غيار وصيانة", "Spare parts & maintenance", "EXPENSE"),
    ("5300", "مصروف الإهلاك", "Depreciation expense", "EXPENSE"),
    ("4020", "إيراد تصنيع لدى الغير", "Toll manufacturing revenue", "REVENUE"),
    ("4050", "أرباح بيع أصول ثابتة", "Gain on asset disposal", "REVENUE"),
    ("5050", "خسائر بيع أصول ثابتة", "Loss on asset disposal", "EXPENSE"),
    ("5900", "فروق وعجز الخزينة", "Cash shortage / overage", "EXPENSE"),
    # 2.10.6 — حساب مستقل لفروق المخزون. تحميل عجز الخامات على 5900 كان خطأً في التصنيف:
    # 5900 مخصّص لعجز **النقدية** (فرق الصندوق عن الدفتر)، وهو مسؤولية أمين الخزينة.
    # عجز المخزون مسؤولية أمين المخزن، وقد يكون تلفاً أو سرقة أو خطأ وزن — ولكلٍّ
    # إجراء مختلف. خلط الاثنين يجعل تقرير «عجز الخزينة» يحمل بضاعة لا نقدية.
    ("5910", "فروق وعجز المخزون", "Inventory shortage / overage", "EXPENSE"),
)

CASH = "1000"
BANK = "1010"
AR = "1100"
RAW_INVENTORY = "1200"
FG_INVENTORY = "1210"
VAT_INPUT = "1300"
GOODS_IN_TRANSIT = "1400"
FIXED_ASSETS = "1500"
ACCUM_DEPRECIATION = "1515"
DEPRECIATION_EXPENSE = "5300"
GAIN_ON_DISPOSAL = "4050"
LOSS_ON_DISPOSAL = "5050"
CASH_VARIANCE = "5900"
INVENTORY_VARIANCE = "5910"
AP = "2000"
VAT_OUTPUT = "2100"
SALES_REVENUE = "4000"
SALES_RETURNS = "4010"
COGS = "5000"
SPARE_PARTS_INVENTORY = "1215"
SALARIES_EXPENSE = "5110"
SPARE_PARTS_EXPENSE = "5200"
WITHHOLDINGS_PAYABLE = "2200"
RETAINED_EARNINGS = "3100"
CAPITAL = "3000"


def ensure_chart(session: Session) -> int:
    """Create any missing account. Idempotent — safe on every boot."""
    existing = {code for code in session.scalars(select(Account.code)).all()}
    added = 0
    for code, name_ar, name_en, atype in CHART:
        if code in existing:
            continue
        session.add(Account(code=code, name_ar=name_ar, name_en=name_en, account_type=atype))
        added += 1
    if added:
        session.flush()
    return added


def _account_name(session: Session, code: str) -> str:
    acc = session.scalar(select(Account).where(Account.code == code))
    if acc is None:
        # self-healing: never lose a posting because the chart was trimmed
        ensure_chart(session)
        acc = session.scalar(select(Account).where(Account.code == code))
    return acc.name_ar if acc else code


def _next_entry_number(session: Session) -> str:
    return next_serial_code(session, JournalEntry, "entry_number", "JV", width=6, with_year=True)


def post_entry(
    session: Session,
    *,
    entry_date: str,
    description: str,
    lines: Iterable[tuple[str, float, float]],
    source_type: str,
    source_id: Optional[int] = None,
    reference: Optional[str] = None,
    username: str = "system",
) -> Optional[JournalEntry]:
    """Post one balanced entry. Returns None when every line is zero."""
    cleaned: list[tuple[str, float, float]] = []
    for code, debit, credit in lines:
        # Every line is quantized to the cent with Decimal before anything is summed.
        d = money_utils.money(debit)
        c = money_utils.money(credit)
        if d == 0 and c == 0:
            continue
        cleaned.append((code, d, c))
    if not cleaned:
        return None

    total_debit = money_utils.total(d for _, d, _ in cleaned)
    total_credit = money_utils.total(c for _, _, c in cleaned)
    if not money_utils.balanced(
        (d for _, d, _ in cleaned), (c for _, _, c in cleaned)
    ):
        raise ValueError(
            f"القيد غير متوازن ({description}): مدين {total_debit:.2f} ≠ دائن {total_credit:.2f}"
        )

    # A closed fiscal period is frozen: no entry may land in it, ever.
    from pluto_scada.services import period_service

    if period_service.is_closed(session, entry_date):
        raise period_service.PeriodClosedError(*period_service._to_year_month(entry_date))

    entry = JournalEntry(
        entry_number=_next_entry_number(session),
        entry_date=entry_date,
        description=description[:300],
        source_type=source_type,
        source_id=source_id,
        reference=(reference or None),
        total_debit=total_debit,
        total_credit=total_credit,
        created_by=username,
    )
    session.add(entry)
    session.flush()
    for code, debit, credit in cleaned:
        session.add(
            JournalLine(
                entry_id=entry.id,
                account_code=code,
                account_name=_account_name(session, code),
                debit=debit,
                credit=credit,
                description=description[:200],
            )
        )
    return entry


# --------------------------------------------------------------------------- #
# Event postings
# --------------------------------------------------------------------------- #
def post_sales_invoice(
    session: Session,
    *,
    invoice_id: int,
    invoice_number: str,
    invoice_date: str,
    net_amount: float,
    tax_amount: float,
    total: float,
    username: str,
) -> Optional[JournalEntry]:
    return post_entry(
        session,
        entry_date=invoice_date,
        description=f"فاتورة مبيعات {invoice_number}",
        lines=[
            (AR, total, 0.0),
            (SALES_REVENUE, 0.0, net_amount),
            (VAT_OUTPUT, 0.0, tax_amount),
        ],
        source_type="SALES_INVOICE",
        source_id=invoice_id,
        reference=invoice_number,
        username=username,
    )


def post_cost_of_sales(
    session: Session,
    *,
    invoice_id: int,
    invoice_number: str,
    invoice_date: str,
    cost: float,
    username: str,
) -> Optional[JournalEntry]:
    if cost <= 0:
        return None
    return post_entry(
        session,
        entry_date=invoice_date,
        description=f"تكلفة مبيعات الفاتورة {invoice_number}",
        lines=[(COGS, cost, 0.0), (FG_INVENTORY, 0.0, cost)],
        source_type="COGS",
        source_id=invoice_id,
        reference=invoice_number,
        username=username,
    )


def post_customer_payment(
    session: Session,
    *,
    invoice_id: int,
    invoice_number: str,
    amount: float,
    method: str,
    paid_date: str,
    username: str,
) -> Optional[JournalEntry]:
    cash_account = BANK if str(method).upper() in ("BANK", "CHEQUE") else CASH
    return post_entry(
        session,
        entry_date=paid_date,
        description=f"تحصيل من عميل — فاتورة {invoice_number}",
        lines=[(cash_account, amount, 0.0), (AR, 0.0, amount)],
        source_type="SALES_PAYMENT",
        source_id=invoice_id,
        reference=invoice_number,
        username=username,
    )


def post_sales_return(
    session: Session,
    *,
    return_id: int,
    return_number: str,
    return_date: str,
    net_amount: float,
    tax_amount: float,
    restock_cost: float,
    username: str,
) -> Optional[JournalEntry]:
    total = round(net_amount + tax_amount, 2)
    entry = post_entry(
        session,
        entry_date=return_date,
        description=f"مرتجع مبيعات {return_number}",
        lines=[
            (SALES_RETURNS, net_amount, 0.0),
            (VAT_OUTPUT, tax_amount, 0.0),
            (AR, 0.0, total),
        ],
        source_type="SALES_RETURN",
        source_id=return_id,
        reference=return_number,
        username=username,
    )
    if restock_cost > 0:
        post_entry(
            session,
            entry_date=return_date,
            description=f"إعادة المنتج للمخزن — مرتجع {return_number}",
            lines=[(FG_INVENTORY, restock_cost, 0.0), (COGS, 0.0, restock_cost)],
            source_type="SALES_RETURN_STOCK",
            source_id=return_id,
            reference=return_number,
            username=username,
        )
    return entry


def post_goods_receipt(
    session: Session,
    *,
    receipt_id: int,
    receipt_number: str,
    receipt_date: str,
    value: float,
    tax_amount: float,
    username: str,
) -> Optional[JournalEntry]:
    total = round(value + tax_amount, 2)
    return post_entry(
        session,
        entry_date=receipt_date,
        description=f"استلام خامات — إذن {receipt_number}",
        lines=[
            (RAW_INVENTORY, value, 0.0),
            (VAT_INPUT, tax_amount, 0.0),
            (AP, 0.0, total),
        ],
        source_type="GOODS_RECEIPT",
        source_id=receipt_id,
        reference=receipt_number,
        username=username,
    )


def post_supplier_payment(
    session: Session,
    *,
    payment_id: int,
    payment_number: str,
    supplier_name: str,
    amount: float,
    method: str,
    paid_date: str,
    username: str,
) -> Optional[JournalEntry]:
    cash_account = BANK if str(method).upper() in ("BANK", "CHEQUE") else CASH
    return post_entry(
        session,
        entry_date=paid_date,
        description=f"سداد لمورد — {supplier_name} ({payment_number})",
        lines=[(AP, amount, 0.0), (cash_account, 0.0, amount)],
        source_type="SUPPLIER_PAYMENT",
        source_id=payment_id,
        reference=payment_number,
        username=username,
    )


def post_batch_cost(
    session: Session,
    *,
    batch_id: int,
    batch_number: str,
    entry_date: str,
    cost: float,
    username: str = "system",
) -> Optional[JournalEntry]:
    """Move the actual consumption cost from raw materials into finished goods."""
    if cost <= 0:
        return None
    return post_entry(
        session,
        entry_date=entry_date,
        description=f"تكلفة إنتاج الباتشة {batch_number} (خامات ← منتج تام)",
        lines=[(FG_INVENTORY, cost, 0.0), (RAW_INVENTORY, 0.0, cost)],
        source_type="BATCH_COST",
        source_id=batch_id,
        reference=batch_number,
        username=username,
    )


# --------------------------------------------------------------------------- #
# Reporting primitives
# --------------------------------------------------------------------------- #
def trial_balance(session: Session, date_from: str | None = None, date_to: str | None = None) -> dict[str, Any]:
    stmt = (
        select(
            JournalLine.account_code,
            JournalLine.account_name,
            func.coalesce(func.sum(JournalLine.debit), 0.0),
            func.coalesce(func.sum(JournalLine.credit), 0.0),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .group_by(JournalLine.account_code, JournalLine.account_name)
        .order_by(JournalLine.account_code)
    )
    if date_from:
        stmt = stmt.where(JournalEntry.entry_date >= date_from)
    if date_to:
        stmt = stmt.where(JournalEntry.entry_date <= date_to)
    types = {a.code: a.account_type for a in session.scalars(select(Account)).all()}
    rows = []
    total_debit = total_credit = 0.0
    for code, name, debit, credit in session.execute(stmt).all():
        debit = round(float(debit), 2)
        credit = round(float(credit), 2)
        balance = round(debit - credit, 2)
        total_debit += debit
        total_credit += credit
        rows.append(
            {
                "account_code": code,
                "account_name": name,
                "account_type": types.get(code, ""),
                "debit": debit,
                "credit": credit,
                "balance": balance,
                "side": "DEBIT" if balance >= 0 else "CREDIT",
            }
        )
    return {
        "rows": rows,
        "total_debit": round(total_debit, 2),
        "total_credit": round(total_credit, 2),
        "balanced": abs(total_debit - total_credit) <= 0.01,
        "date_from": date_from,
        "date_to": date_to,
    }


def profit_and_loss(session: Session, date_from: str | None = None, date_to: str | None = None) -> dict[str, Any]:
    tb = trial_balance(session, date_from, date_to)
    revenue = sum(r["balance"] * -1 for r in tb["rows"] if r["account_type"] == "REVENUE")
    expense = sum(r["balance"] for r in tb["rows"] if r["account_type"] == "EXPENSE")
    return {
        "revenue": round(revenue, 2),
        "expenses": round(expense, 2),
        "net_profit": round(revenue - expense, 2),
        "rows": [r for r in tb["rows"] if r["account_type"] in ("REVENUE", "EXPENSE")],
        "date_from": date_from,
        "date_to": date_to,
    }


def account_ledger(
    session: Session, code: str, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    stmt = (
        select(JournalLine.id, JournalEntry.entry_date, JournalEntry.entry_number, JournalEntry.description,
               JournalEntry.source_type, JournalLine.debit, JournalLine.credit)
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.account_code == code)
        .order_by(JournalEntry.entry_date, JournalEntry.id, JournalLine.id)
    )
    if date_from:
        stmt = stmt.where(JournalEntry.entry_date >= date_from)
    if date_to:
        stmt = stmt.where(JournalEntry.entry_date <= date_to)
    rows = []
    opening = float(session.scalar(select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0.0))
            .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
            .where(JournalLine.account_code == code, JournalEntry.entry_date < date_from)) or 0.0) if date_from else 0.0
    running = opening
    for line_id, d, num, desc, src, debit, credit in session.execute(stmt).all():
        running += float(debit) - float(credit)
        rows.append(
            {
                "row_id": line_id,
                "entry_date": d,
                "entry_number": num,
                "description": desc,
                "source_type": src,
                "debit": round(float(debit), 2),
                "credit": round(float(credit), 2),
                "balance": round(running, 2),
            }
        )
    account = session.scalar(select(Account).where(Account.code == code))
    return {
        "account_code": code,
        "account_name": account.name_ar if account else code,
        "opening_balance": round(opening, 2),
        "closing_balance": round(running, 2),
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Corrections
# --------------------------------------------------------------------------- #
def reverse_entry(
    session: Session,
    entry: JournalEntry,
    *,
    reason: str,
    username: str = "system",
    source_type: str | None = None,
) -> Optional[JournalEntry]:
    """Post the mirror image of an existing entry. History is never edited."""
    lines = [(line.account_code, line.credit, line.debit) for line in entry.lines]
    return post_entry(
        session,
        entry_date=entry.entry_date,
        description=f"قيد عكسي: {reason} — مرجع {entry.entry_number}",
        lines=lines,
        source_type=source_type or f"{entry.source_type}_REVERSAL",
        source_id=entry.source_id,
        reference=entry.entry_number,
        username=username,
    )


# --------------------------------------------------------------------------- #
# حذف قيد = قيد عكسي تلقائي (لا حذف ولا تعديل في الدفتر)
# --------------------------------------------------------------------------- #
def find_reversal_entry(session: Session, entry: JournalEntry) -> Optional[JournalEntry]:
    """القيد العكسي المُسجَّل لهذا القيد — إن وُجد. يُشتق من الدفتر نفسه لا من عمود يُعدَّل."""
    if entry.source_type.endswith("_REVERSAL"):
        return None
    return session.scalar(
        select(JournalEntry)
        .where(
            JournalEntry.reference == entry.entry_number,
            JournalEntry.source_type.like("%_REVERSAL"),
        )
        .order_by(JournalEntry.id.desc())
        .limit(1)
    )


def reverse_and_archive_entry(
    session: Session,
    entry: JournalEntry,
    *,
    reason: str,
    username: str,
    user_role: str = "",
) -> dict[str, Any]:
    """«حذف» القيد يُنشئ قيداً عكسياً — لا حذف ولا تعديل في الدفتر إطلاقاً.

    الدفتر append-only على مستوى قاعدة البيانات (مشغّلات تمنع UPDATE/DELETE)، فالقيد الأصلي
    يبقى كما هو، ويُسجَّل القيد العكسي بمرجعه إليه، ويحمل **من عكسه** (`created_by`) و**متى**
    (`created_at`) و**لماذا** (في وصفه)، إضافة إلى قيد صريح في سجل التدقيق.
    """
    if entry.source_type.endswith("_REVERSAL") or entry.source_type == "REVERSAL":
        raise ValueError("هذا القيد نفسه قيد عكسي — لا يُعكس قيد عكسي. أنشئ قيداً جديداً بالحركة الصحيحة")
    existing = find_reversal_entry(session, entry)
    if existing is not None:
        raise ValueError(
            f"القيد {entry.entry_number} معكوس بالفعل بالقيد {existing.entry_number} — لا يُعكس مرتين"
        )

    reversal = reverse_entry(
        session,
        entry,
        reason=f"{reason} | المنفّذ: {username}",
        username=username,
        source_type=f"{entry.source_type}_REVERSAL",
    )
    if reversal is None:
        raise ValueError("لا يمكن عكس قيد بلا مبالغ — راجع سطوره")

    from pluto_scada.timeutil import local_now as _now

    stamp = _now().strftime("%Y-%m-%d %H:%M:%S")
    log_audit(
        session,
        username=username,
        user_role=user_role or None,
        action="JOURNAL_REVERSAL",
        entity_type="JournalEntry",
        entity_id=entry.entry_number,
        old_value={
            "entry_date": entry.entry_date,
            "description": entry.description,
            "total_debit": entry.total_debit,
        },
        new_value={
            "reversal_entry": reversal.entry_number,
            "reason": reason or "",
            "reversed_by": username,
            "reversed_at": stamp,
        },
    )
    session.flush()
    return {
        "ok": True,
        "entry_number": entry.entry_number,
        "reversal_entry": reversal.entry_number,
        "reversed_by": username,
        "reversed_at": stamp,
        "message_ar": (
            f"لم يُحذف القيد {entry.entry_number} — أُنشئ القيد العكسي {reversal.entry_number} "
            f"بواسطة {username} في {stamp} وتُوثّق العملية في سجل التدقيق"
        ),
    }
