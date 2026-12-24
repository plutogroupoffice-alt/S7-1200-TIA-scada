"""المصروفات — الرواتب، الصيانة الخارجية، وكل ما يُخصم من إيرادات الفترة.

القاعدة الحاكمة في هذا الملف واحدة: **كل مصروف يُترجم إلى قيد مزدوج في الدفتر**.
مدين حساب المصروف (5xxx) ودائن الخزينة/البنك/الموردين. لذلك لا يوجد «حساب أرباح»
موازٍ خارج الدفتر: قائمة الأرباح والخسائر تقرأ من نفس الدفتر، فتظهر المصروفات
مخصومةً من الإيرادات في كل شاشة وتقرير بلا استثناء.

المصادر الثلاثة للمصروف:

1. **مصروف مُدخل يدوياً** (فاتورة كهرباء، إيجار، صيانة خارجية، نقل…) — مستند `Expense`.
2. **الرواتب** — مسير شهري يُنشئ مستنداً لكل موظف (إجمالي الراتب مصروفاً،
   التأمينات التزاماً على 2200، والصافي مدفوعاً من الخزينة/البنك).
3. **قطع الغيار المستهلكة من المخزن** — تُقيَّم بسعر الصرف وتُقيَّد تلقائياً
   مديناً على 5200 (قطع غيار وصيانة) ودائناً على 1215 (مخزون قطع الغيار)،
   فتظهر كمصروف في نفس الشهر الذي صُرفت فيه — بلا إدخال يدوي.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    Employee,
    Expense,
    ExpenseCategory,
    JournalEntry,
    SparePart,
    SparePartMovement,
    Supplier,
)
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_today

# --------------------------------------------------------------------------- #
# تصنيفات المصروف الافتراضية — كل تصنيف مرتبط بحساب في دليل الحسابات
# (code, name_ar, name_en, kind, account_code, is_system, is_derived, sort)
# --------------------------------------------------------------------------- #
DEFAULT_CATEGORIES: tuple[tuple[str, str, str, str, str, bool, bool, int], ...] = (
    ("SALARY", "الرواتب والأجور", "Salaries & wages", "SALARY", ledger.SALARIES_EXPENSE, True, False, 10),
    (
        "EXTERNAL_MAINTENANCE",
        "صيانة خارجية ومقاولون",
        "External maintenance & contractors",
        "MAINTENANCE",
        "5120",
        True,
        False,
        20,
    ),
    (
        "SPARE_PARTS",
        "قطع غيار مستهلكة من المخزن",
        "Spare parts consumed from store",
        "SPARE_PARTS",
        ledger.SPARE_PARTS_EXPENSE,
        True,
        True,
        30,
    ),
    ("UTILITIES", "كهرباء ومياه وغاز", "Utilities", "UTILITY", "5130", True, False, 40),
    ("TRANSPORT", "نقل وشحن", "Transport & freight", "TRANSPORT", "5140", True, False, 50),
    ("RENT", "إيجارات", "Rent", "RENT", "5150", True, False, 60),
    ("ADMIN", "مصروفات إدارية ونثريات", "Administrative & general", "ADMIN", "5160", True, False, 70),
    ("MARKETING", "تسويق وعمولات بيع", "Marketing & commissions", "SALES", "5170", True, False, 80),
    ("GOV_FEES", "رسوم حكومية وتأمينات", "Government fees", "GOV", "5180", True, False, 90),
    ("OTHER", "مصروفات أخرى", "Other expenses", "OTHER", "5190", True, False, 100),
)

PAYMENT_METHODS = ("CASH", "BANK", "ACCRUAL")
PAYMENT_METHODS_AR = {
    "CASH": "نقدي من الخزينة",
    "BANK": "تحويل بنكي",
    "ACCRUAL": "مستحق (لم يُدفع بعد)",
}

# الحساب الذي يُقيَّد عليه الالتزام الناشئ عن مصروف مستحق بلا مورد محدد
ACCRUAL_ACCOUNT = ledger.AP


def ensure_expense_categories(session: Session) -> int:
    """زرع التصنيفات النظامية مرّة واحدة (idempotent)."""
    ledger.ensure_chart(session)
    existing = {c.code: c for c in session.scalars(select(ExpenseCategory)).all()}
    added = 0
    for code, name_ar, name_en, kind, account_code, is_system, is_derived, order in DEFAULT_CATEGORIES:
        row = existing.get(code)
        if row is None:
            session.add(
                ExpenseCategory(
                    code=code,
                    name_ar=name_ar,
                    name_en=name_en,
                    kind=kind,
                    account_code=account_code,
                    is_system=is_system,
                    is_derived=is_derived,
                    sort_order=order,
                )
            )
            added += 1
        elif row.account_code not in {c[0] for c in ledger.CHART}:
            # الحساب حُذف من الدليل: أعِد التصنيف النظامي لحسابه الصحيح
            row.account_code = account_code
    if added:
        session.flush()
    return added


def _month_bounds(period_month: str) -> tuple[str, str]:
    year, month = (int(x) for x in period_month.split("-"))
    last_day = date(year + (month == 12), 1 if month == 12 else month + 1, 1).toordinal() - date(
        year, month, 1
    ).toordinal()
    return f"{period_month}-01", f"{period_month}-{last_day:02d}"


def _category(session: Session, category_id: int) -> ExpenseCategory:
    cat = session.get(ExpenseCategory, category_id)
    if cat is None:
        raise ValueError("تصنيف المصروف غير موجود")
    if not cat.is_active:
        raise ValueError(f"تصنيف «{cat.name_ar}» غير مُفعَّل")
    return cat


def _next_expense_number(session: Session) -> str:
    return next_serial_code(session, Expense, "expense_number", "EXP", width=5, with_year=True)


def create_expense(
    session: Session,
    *,
    category_id: int,
    amount: float,
    expense_date: Optional[str] = None,
    payment_method: str = "CASH",
    beneficiary: Optional[str] = None,
    supplier_id: Optional[int] = None,
    employee_id: Optional[int] = None,
    period_month: Optional[str] = None,
    reference: Optional[str] = None,
    description: Optional[str] = None,
    tax_amount: float = 0.0,
    deduction_amount: float = 0.0,
    username: str,
    user_role: str = "",
) -> Expense:
    """تسجيل مصروف وترحيله قيداً متوازناً في الدفتر."""
    cat = _category(session, category_id)
    if cat.is_derived:
        raise ValueError(
            f"«{cat.name_ar}» تُحسب آلياً من حركات المخزن — لا تُدخل يدوياً"
        )
    amount = money_utils.money(amount)
    tax = money_utils.money(tax_amount)
    deduction = money_utils.money(deduction_amount)
    if amount <= 0:
        raise ValueError("قيمة المصروف يجب أن تكون أكبر من صفر")
    if tax < 0 or deduction < 0:
        raise ValueError("الضريبة والاستقطاعات لا تكون سالبة")
    if deduction > amount + tax:
        raise ValueError("الاستقطاعات أكبر من إجمالي المصروف")

    method = (payment_method or "CASH").upper()
    if method not in PAYMENT_METHODS:
        raise ValueError("طريقة السداد غير صحيحة")
    if method == "ACCRUAL" and supplier_id is not None:
        supplier = session.get(Supplier, supplier_id)
        if supplier is None:
            raise ValueError("المورد غير موجود")
        beneficiary = beneficiary or supplier.name

    exp_date = expense_date or local_today()
    if len(exp_date) != 10:
        raise ValueError("تاريخ المصروف غير صحيح (YYYY-MM-DD)")
    if period_month and len(period_month) != 7:
        raise ValueError("شهر الاستحقاق يجب أن يكون بصيغة YYYY-MM")

    total = money_utils.total([amount, tax])
    net_payment = money_utils.money(total - deduction)

    exp = Expense(
        expense_number=_next_expense_number(session),
        expense_date=exp_date,
        category_id=cat.id,
        amount=amount,
        tax_amount=tax,
        deduction_amount=deduction,
        total=total,
        payment_method=method,
        beneficiary=(beneficiary or "").strip() or None,
        supplier_id=supplier_id,
        employee_id=employee_id,
        period_month=period_month,
        reference=(reference or "").strip() or None,
        description=(description or "").strip() or None,
        status="POSTED",
        created_by=username,
    )
    session.add(exp)
    session.flush()

    credit_account = {"CASH": ledger.CASH, "BANK": ledger.BANK}.get(method, ACCRUAL_ACCOUNT)
    lines: list[tuple[str, float, float]] = [
        (cat.account_code, amount, 0.0),
        (credit_account, 0.0, net_payment),
    ]
    if tax > 0:
        lines.append((ledger.VAT_INPUT, tax, 0.0))
    if deduction > 0:
        lines.append((ledger.WITHHOLDINGS_PAYABLE, 0.0, deduction))

    entry = ledger.post_entry(
        session,
        entry_date=exp_date,
        description=f"مصروف {exp.expense_number} — {cat.name_ar}"
        + (f" — {exp.beneficiary}" if exp.beneficiary else ""),
        lines=lines,
        source_type="EXPENSE",
        source_id=exp.id,
        reference=exp.expense_number,
        username=username,
    )
    exp.journal_entry_id = entry.id if entry else None

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="EXPENSE_CREATE",
        entity_type="Expense",
        entity_id=exp.expense_number,
        new_value={
            "category": cat.name_ar,
            "amount": amount,
            "method": method,
            "beneficiary": exp.beneficiary,
            "total": total,
            "journal_entry": entry.entry_number if entry else None,
        },
    )
    session.flush()
    return exp


def cancel_expense(
    session: Session,
    expense_id: int,
    *,
    reason: str,
    username: str,
    user_role: str = "",
) -> Expense:
    """إلغاء مصروف = قيد عكسي كامل. المستند يبقى في السجل بحالة «ملغى»."""
    exp = session.get(Expense, expense_id)
    if exp is None:
        raise ValueError("المصروف غير موجود")
    if exp.status == "CANCELLED":
        raise ValueError("هذا المصروف ملغى بالفعل")

    entry = session.get(JournalEntry, exp.journal_entry_id) if exp.journal_entry_id else None
    if entry is not None:
        ledger.reverse_and_archive_entry(
            session,
            entry,
            reason=f"إلغاء مصروف {exp.expense_number}: {reason}",
            username=username,
            user_role=user_role,
        )
    exp.status = "CANCELLED"
    exp.cancel_reason = reason
    exp.cancelled_by = username
    from pluto_scada.timeutil import local_now

    exp.cancelled_at = local_now()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="EXPENSE_CANCEL",
        entity_type="Expense",
        entity_id=exp.expense_number,
        new_value={"reason": reason, "amount": exp.total},
    )
    session.flush()
    return exp


# --------------------------------------------------------------------------- #
# مسير الرواتب
# --------------------------------------------------------------------------- #
def run_payroll(
    session: Session,
    *,
    period_month: str,
    username: str,
    user_role: str = "",
    payment_method: str = "BANK",
    employee_ids: Optional[Iterable[int]] = None,
) -> dict[str, Any]:
    """تشغيل مسير رواتب شهر كامل — مستند مصروف لكل موظف، بلا تكرار لنفس الشهر."""
    ensure_expense_categories(session)
    if not period_month or len(period_month) != 7:
        raise ValueError("شهر الرواتب يجب أن يكون بصيغة YYYY-MM")
    salary_cat = session.scalar(select(ExpenseCategory).where(ExpenseCategory.code == "SALARY"))
    if salary_cat is None:
        raise ValueError("تصنيف الرواتب غير موجود")

    stmt = select(Employee).where(Employee.is_active.is_(True)).order_by(Employee.name_ar)
    if employee_ids:
        ids = [int(i) for i in employee_ids]
        stmt = stmt.where(Employee.id.in_(ids))
    employees = session.scalars(stmt).all()
    if not employees:
        raise ValueError("لا يوجد موظفون مُفعَّلون — أضِف الموظفين ورواتبهم أولاً")

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    total_gross = total_net = total_deduction = 0.0

    for emp in employees:
        exists = session.scalar(
            select(Expense.id).where(
                Expense.employee_id == emp.id,
                Expense.period_month == period_month,
                Expense.category_id == salary_cat.id,
                Expense.status != "CANCELLED",
            )
        )
        if exists:
            skipped.append({"employee": emp.name_ar, "reason": "راتبه مسجَّل بالفعل لهذا الشهر"})
            continue
        gross = emp.gross_salary
        if gross <= 0:
            skipped.append({"employee": emp.name_ar, "reason": "لا يوجد راتب مسجَّل للموظف"})
            continue
        exp_date = _month_bounds(period_month)[1]
        exp = create_expense(
            session,
            category_id=salary_cat.id,
            amount=gross,
            expense_date=exp_date,
            payment_method=payment_method,
            beneficiary=emp.name_ar,
            employee_id=emp.id,
            period_month=period_month,
            reference=f"PAYROLL-{period_month}",
            description=f"راتب شهر {period_month} — {emp.job_title or 'موظف'}"
            + (f" (بدلات {emp.allowances:g})" if emp.allowances else ""),
            deduction_amount=emp.insurance_deduction,
            username=username,
            user_role=user_role,
        )
        created.append(
            {
                "expense_id": exp.id,
                "expense_number": exp.expense_number,
                "employee": emp.name_ar,
                "gross": gross,
                "deduction": round(float(emp.insurance_deduction or 0.0), 2),
                "net": round(gross - float(emp.insurance_deduction or 0.0), 2),
            }
        )
        total_gross += gross
        total_deduction += float(emp.insurance_deduction or 0.0)
        total_net += gross - float(emp.insurance_deduction or 0.0)

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="PAYROLL_RUN",
        entity_type="Expense",
        entity_id=period_month,
        new_value={
            "created": len(created),
            "skipped": len(skipped),
            "gross": round(total_gross, 2),
            "net": round(total_net, 2),
        },
    )
    return {
        "period_month": period_month,
        "created_count": len(created),
        "skipped_count": len(skipped),
        "created": created,
        "skipped": skipped,
        "total_gross": round(total_gross, 2),
        "total_deduction": round(total_deduction, 2),
        "total_net": round(total_net, 2),
        "message_ar": (
            f"تم تسجيل {len(created)} راتب لشهر {period_month} بإجمالي {round(total_gross, 2):,.2f}"
            + (f" — وتُخطّي {len(skipped)} مسجَّل مسبقاً" if skipped else "")
        ),
    }


def payroll_status(session: Session, period_month: str) -> dict[str, Any]:
    """حالة مسير الشهر: من سُجِّل راتبه ومن لم يُسجَّل بعد."""
    salary_cat = session.scalar(select(ExpenseCategory).where(ExpenseCategory.code == "SALARY"))
    employees = session.scalars(
        select(Employee).where(Employee.is_active.is_(True)).order_by(Employee.name_ar)
    ).all()
    paid: dict[int, Expense] = {}
    if salary_cat is not None:
        for exp in session.scalars(
            select(Expense).where(
                Expense.period_month == period_month,
                Expense.category_id == salary_cat.id,
                Expense.status != "CANCELLED",
            )
        ).all():
            if exp.employee_id:
                paid[exp.employee_id] = exp
    rows = []
    for emp in employees:
        exp = paid.get(emp.id)
        rows.append(
            {
                "employee_id": emp.id,
                "code": emp.code,
                "name": emp.name_ar,
                "job_title": emp.job_title,
                "department": emp.department,
                "basic": round(float(emp.basic_salary or 0.0), 2),
                "allowances": round(float(emp.allowances or 0.0), 2),
                "insurance": round(float(emp.insurance_deduction or 0.0), 2),
                "gross": emp.gross_salary,
                "net": emp.net_salary,
                "paid": exp is not None,
                "expense_number": exp.expense_number if exp else None,
                "expense_id": exp.id if exp else None,
            }
        )
    return {
        "period_month": period_month,
        "rows": rows,
        "paid_count": sum(1 for r in rows if r["paid"]),
        "pending_count": sum(1 for r in rows if not r["paid"]),
        "total_gross": round(sum(r["gross"] for r in rows), 2),
        "total_net": round(sum(r["net"] for r in rows), 2),
    }


# --------------------------------------------------------------------------- #
# قطع الغيار المستهلكة من المخزن = مصروف
# --------------------------------------------------------------------------- #
def _spare_issue_entries(session: Session) -> set[int]:
    """أرقام حركات الصرف التي رُحِّلت بالفعل إلى الدفتر."""
    rows = session.scalars(
        select(JournalEntry.source_id).where(
            JournalEntry.source_type == "SPARE_ISSUE", JournalEntry.source_id.is_not(None)
        )
    ).all()
    return {int(r) for r in rows if r is not None}


def post_spare_part_issue(
    session: Session,
    movement: SparePartMovement,
    *,
    username: str,
    part_name: str,
) -> Optional[JournalEntry]:
    """صرف قطعة غيار من المخزن = مصروف صيانة بقيمتها وقت الصرف.

    مدين 5200 (قطع غيار وصيانة) — دائن 1215 (مخزون قطع الغيار).
    التاريخ هو تاريخ الصرف نفسه، فيظهر المصروف في شهره الصحيح.
    """
    value = money_utils.money(abs(float(movement.qty_change or 0.0)) * float(movement.unit_price or 0.0))
    if value <= 0:
        return None
    return ledger.post_entry(
        session,
        entry_date=movement.created_at.strftime("%Y-%m-%d") if movement.created_at else local_today(),
        description=f"صرف قطعة غيار — {part_name} ({abs(movement.qty_change or 0):g})",
        lines=[(ledger.SPARE_PARTS_EXPENSE, value, 0.0), (ledger.SPARE_PARTS_INVENTORY, 0.0, value)],
        source_type="SPARE_ISSUE",
        source_id=movement.id,
        reference=f"SPM-{movement.id}",
        username=username,
    )


def post_spare_part_receipt(
    session: Session,
    movement: SparePartMovement,
    *,
    username: str,
    part_name: str,
) -> Optional[JournalEntry]:
    """توريد قطعة غيار للمخزن = أصل (1215) مقابل التزام على المورد (2000)."""
    value = money_utils.money(abs(float(movement.qty_change or 0.0)) * float(movement.unit_price or 0.0))
    if value <= 0:
        return None
    # رصيد افتتاحي (جرد بداية التشغيل) ليس مستحقاً لمورد ولا ناتج أرباح:
    # يُقابل برأس المال مثل افتتاح الخامات (1200/3000). كان يُقابل بـ 3100
    # الأرباح المحتجزة، فيظهر 19,600 جنيه «أرباحاً» في شركة بدأت العمل للتوّ.
    credit = ledger.CAPITAL if (movement.reference_type or "").upper() == "OPENING_BALANCE" else ledger.AP
    return ledger.post_entry(
        session,
        entry_date=movement.created_at.strftime("%Y-%m-%d") if movement.created_at else local_today(),
        description=f"توريد قطعة غيار للمخزن — {part_name} ({abs(movement.qty_change or 0):g})",
        lines=[(ledger.SPARE_PARTS_INVENTORY, value, 0.0), (credit, 0.0, value)],
        source_type="SPARE_RECEIPT",
        source_id=movement.id,
        reference=f"SPM-{movement.id}",
        username=username,
    )


def reconcile_spare_parts(session: Session, *, username: str = "system") -> dict[str, Any]:
    """ترحيل حركات قطع الغيار القديمة التي لم تُقيَّد بعد (توريد ثم صرف).

    تُشغَّل عند فتح شاشة المصروفات، ومرّة واحدة لكل حركة (idempotent)، وتتخطى
    الأشهر المالية المقفلة بدل أن تفشل. إن بقي رصيد المخزون سالباً بعد الترحيل
    (لأن أرصدة افتتاحية سابقة لم تُسجَّل بأسعار) تُسجَّل تسوية افتتاحية على
    حساب الأرباح المحتجزة حتى لا يظهر أصل سالب في الميزانية.
    """
    posted_receipts = set(
        int(r)
        for r in session.scalars(
            select(JournalEntry.source_id).where(
                JournalEntry.source_type == "SPARE_RECEIPT", JournalEntry.source_id.is_not(None)
            )
        ).all()
        if r is not None
    )
    posted_issues = _spare_issue_entries(session)
    names = {p.id: p.name_ar for p in session.scalars(select(SparePart)).all()}

    from pluto_scada.services import period_service

    skipped_closed = 0
    posted_r = posted_i = 0
    movements = session.scalars(
        select(SparePartMovement).order_by(SparePartMovement.created_at, SparePartMovement.id)
    ).all()
    for mv in movements:
        if mv.txn_type not in ("RECEIPT", "ISSUE"):
            continue
        # 2.10.13 — حركة الافتتاح ليست توريداً: قيدها الإجمالي مُرحَّل في التأسيس
        # (OPENING-SPARE-PARTS، 1215/3000). ترحيلها هنا مرة أخرى يُضاعف الأصل
        # (39,200 مقابل مخزون 19,600)، ثم تُقفل «التسوية» الفرق −19,600 على
        # رأس المال فتبدو الدفاتر سليمة وهي تحمل أصلاً مضاعفاً.
        if (mv.reference_type or "").upper() == "OPENING_BALANCE":
            continue
        done = posted_receipts if mv.txn_type == "RECEIPT" else posted_issues
        if mv.id in done:
            continue
        value = abs(float(mv.qty_change or 0.0)) * float(mv.unit_price or 0.0)
        if value <= 0:
            continue
        try:
            if mv.txn_type == "RECEIPT":
                post_spare_part_receipt(session, mv, username=username, part_name=names.get(mv.part_id, "قطعة"))
                posted_r += 1
            else:
                post_spare_part_issue(session, mv, username=username, part_name=names.get(mv.part_id, "قطعة"))
                posted_i += 1
        except period_service.PeriodClosedError:
            skipped_closed += 1

    # 2.10.12 — تسوية الافتتاح تُقارَن بقيمة المخزن **الفعلي** لا بإشارة الرصيد.
    #
    # كان الشرط `balance < 0` فقط، وأي فرق موجب يُترك بلا قيد. قياس على قاعدة
    # جديدة: المخزن 17 صنفاً × 600 وحدة بقيمة 19,600.00 جنيه مقابل 1215 = 0.00،
    # ثم صرف قطعة بسعر مضاعف (2 × 100 بدل 2 × 50) يترك 1215 = −50.00 فيُقفل
    # الفرق بالكامل (50.00) — أي أن خطأ السعر يُبتلع في «تسوية افتتاحية» بتاريخ
    # اليوم بدل أن يظهر كخطأ تقييم. القارئ يرى أصلاً لا يطابق المخزن ويظن أن
    # الفرق «حركات قديمة».
    #
    # الآن: 1215 يجب أن يساوي (كمية المخزن × سعر المخزن) بعد ترحيل الحركات،
    # وأي فرق يُقيَّد بتاريخ الافتتاح نفسه (لا اليوم) على الأرباح المحتجزة،
    # والربح بنفس مقدار قيمة المخزن غير المقيَّد.
    # autoflush مُعطَّل في هذا المشروع: بلا flush صريح يقرأ المجموع قيودَ الحركات
    # التي رُحِّلت للتوّ ولا يراها فتُحسب تسوية وهمية.
    session.flush()
    store_value = money_utils.money(
        session.scalar(
            select(func.coalesce(func.sum(SparePart.quantity_on_hand * SparePart.unit_price), 0.0))
        )
        or 0.0
    )
    balance = _account_balance(session, ledger.SPARE_PARTS_INVENTORY)
    opening = money_utils.money(store_value - balance)
    if abs(opening) >= 0.01:
        # تاريخ 2000-01-01 = تاريخ الافتتاح، وليس اليوم: تسوية رصيد افتتاحي
        # مؤرَّخة اليوم تُحمِّل سنة كاملة فرقاً لا يخصها.
        try:
            ledger.post_entry(
                session,
                entry_date="2000-01-01",
                description="تسوية رصيد افتتاحي لمخزون قطع الغيار — مطابقة المخزن بالدفاتر",
                lines=[
                    (ledger.SPARE_PARTS_INVENTORY, opening, 0.0),
                    (ledger.CAPITAL, 0.0, opening),
                ],
                source_type="SPARE_OPENING",
                reference="SPARE-OPENING",
                username=username,
            )
        except period_service.PeriodClosedError:
            opening = 0.0
            skipped_closed += 1

    if posted_r or posted_i or opening:
        session.flush()
    return {
        "posted_receipts": posted_r,
        "posted_issues": posted_i,
        "opening_adjustment": round(opening, 2),
        "skipped_closed_periods": skipped_closed,
    }


def _account_balance(session: Session, code: str) -> float:
    from pluto_scada.db.models import JournalLine

    total = session.scalar(
        select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0.0)).where(
            JournalLine.account_code == code
        )
    )
    return round(float(total or 0.0), 2)


def spare_parts_expenses(
    session: Session, *, date_from: str, date_to: str, reconcile: bool = True
) -> dict[str, Any]:
    """قطع الغيار المستهلكة في فترة — كل حركة صرف وقيمتها وحالة ترحيلها."""
    if reconcile:
        reconcile_spare_parts(session, username="system")
    posted = _spare_issue_entries(session)
    rows = session.execute(
        select(SparePartMovement, SparePart)
        .join(SparePart, SparePart.id == SparePartMovement.part_id)
        .where(SparePartMovement.txn_type == "ISSUE")
        .order_by(SparePartMovement.created_at.desc())
    ).all()
    out = []
    for mv, part in rows:
        day = mv.created_at.strftime("%Y-%m-%d") if mv.created_at else ""
        if day < date_from or day > date_to:
            continue
        qty = abs(float(mv.qty_change or 0.0))
        value = money_utils.money(qty * float(mv.unit_price or 0.0))
        out.append(
            {
                "movement_id": mv.id,
                "date": day,
                "part_code": part.code,
                "part_name": part.name_ar,
                "category": part.category.name_ar if part.category else None,
                "unit": part.unit,
                "qty": round(qty, 3),
                "unit_price": round(float(mv.unit_price or 0.0), 4),
                "amount": value,
                "reference": mv.reference_type,
                "notes": mv.notes,
                "posted": mv.id in posted,
                "performed_by": mv.performed_by,
            }
        )
    return {
        "rows": out,
        "total": money_utils.total(r["amount"] for r in out),
        "count": len(out),
        "date_from": date_from,
        "date_to": date_to,
        "note_ar": "قطع الغيار المصروفة من المخزن تُقيَّد تلقائياً كمصروف على حساب 5200 وتُخصم من أرباح نفس الشهر",
    }


# --------------------------------------------------------------------------- #
# ملخص المصروفات والأرباح
# --------------------------------------------------------------------------- #
def expense_summary(
    session: Session, *, date_from: str, date_to: str, reconcile: bool = True
) -> dict[str, Any]:
    """إيرادات الفترة − مصروفات الفترة = صافي الربح، مع تفصيل كل تصنيف.

    الإيرادات والمصروفات تُقرأ من الدفتر (لا من حساب موازٍ)، وقطع الغيار تُضاف
    من حركات الصرف مباشرة حتى تظهر فوراً ولو لم تُرحَّل بعد.
    """
    ensure_expense_categories(session)
    spare = spare_parts_expenses(session, date_from=date_from, date_to=date_to, reconcile=reconcile)

    expenses = session.scalars(
        select(Expense).where(
            Expense.expense_date >= date_from,
            Expense.expense_date <= date_to,
            Expense.status != "CANCELLED",
        )
    ).all()

    by_cat: dict[int, dict[str, Any]] = {}
    for exp in expenses:
        cat = exp.category
        row = by_cat.setdefault(
            cat.id,
            {
                "category_id": cat.id,
                "code": cat.code,
                "name_ar": cat.name_ar,
                "kind": cat.kind,
                "account_code": cat.account_code,
                "total": 0.0,
                "count": 0,
                "accounting_amount": 0.0,
            },
        )
        row["total"] += float(exp.total or 0.0)
        row["accounting_amount"] += float(exp.amount or 0.0)
        row["count"] += 1

    # قطع الغيار: بند محسوب لا مستندات
    if spare["total"] > 0:
        spare_cat = session.scalar(select(ExpenseCategory).where(ExpenseCategory.code == "SPARE_PARTS"))
        if spare_cat is not None:
            row = by_cat.setdefault(
                spare_cat.id,
                {
                    "category_id": spare_cat.id,
                    "code": spare_cat.code,
                    "name_ar": spare_cat.name_ar,
                    "kind": spare_cat.kind,
                    "account_code": spare_cat.account_code,
                    "total": 0.0,
                    "count": 0,
                    "accounting_amount": 0.0,
                    "derived": True,
                },
            )
            row["total"] += spare["total"]
            row["accounting_amount"] += spare["total"]
            row["count"] += spare["count"]
            row["derived"] = True

    rows = sorted(by_cat.values(), key=lambda r: -r["total"])
    for row in rows:
        row["total"] = round(row["total"], 2)
        row["accounting_amount"] = round(row["accounting_amount"], 2)
        row["share_pct"] = 0.0  # يُحسب بعد معرفة الإجمالي

    expenses_total = money_utils.total(r["total"] for r in rows)
    for row in rows:
        row["share_pct"] = round((row["total"] / expenses_total * 100.0) if expenses_total else 0.0, 1)

    pl = ledger.profit_and_loss(session, date_from=date_from, date_to=date_to)
    revenue = float(pl["revenue"])
    # قائمة الأرباح في الدفتر تشمل تكلفة المبيعات (5000) وهي تكلفة إنتاج لا مصروفاً
    # تشغيلياً؛ نعرض الاثنين منفصلين حتى يرى المستخدم هامش الربح الإجمالي ثم الصافي.
    cogs_row = next((r for r in pl["rows"] if r["account_code"] == ledger.COGS), None)
    cogs = float(cogs_row["balance"]) if cogs_row else 0.0
    ledger_expenses = float(pl["expenses"])
    operating_expenses = money_utils.money(ledger_expenses - cogs)

    kind_totals: dict[str, float] = {}
    for row in rows:
        kind_totals[row["kind"]] = round(kind_totals.get(row["kind"], 0.0) + row["total"], 2)

    return {
        "date_from": date_from,
        "date_to": date_to,
        "revenue": round(revenue, 2),
        "cogs": round(cogs, 2),
        "gross_profit": round(revenue - cogs, 2),
        "expenses_total": expenses_total,
        "operating_expenses_ledger": round(operating_expenses, 2),
        "net_profit": round(revenue - ledger_expenses, 2),
        "net_profit_after_expenses": round(revenue - ledger_expenses, 2),
        "expense_ratio_pct": round((expenses_total / revenue * 100.0) if revenue else 0.0, 1),
        "by_category": rows,
        "kind_totals": kind_totals,
        "salaries_total": kind_totals.get("SALARY", 0.0),
        "external_maintenance_total": kind_totals.get("MAINTENANCE", 0.0),
        "spare_parts_total": spare["total"],
        "spare_parts_count": spare["count"],
        "manual_expenses_count": len(expenses),
        "expense_documents_total": money_utils.total(float(e.total or 0.0) for e in expenses),
        "note_ar": "صافي الربح = إيرادات الدفتر − (تكلفة المبيعات + كل المصروفات) — المصروفات تُخصم من الإيرادات في نفس الفترة",
    }
