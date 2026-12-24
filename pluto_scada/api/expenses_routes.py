"""Expenses API — المصروفات والرواتب وقطع الغيار المستهلكة وأرباح الفترة.

كل مصروف هنا يُرحَّل قيداً في الدفتر العام، فلا يوجد حساب موازٍ: قائمة الأرباح
والخسائر في شاشة الحسابات تُظهر نفس الأرقام بالضبط.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_perm
from pluto_scada.db.models import Account, Employee, Expense, ExpenseCategory, Supplier
from pluto_scada.services import expense_service as expenses
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_today

router = APIRouter(prefix="/api", tags=["Expenses, Payroll & Profit"])

READ = require_perm("expense.view")
WRITE = require_perm("expense.manage")


def _default_period() -> tuple[str, str]:
    today = local_today()
    return f"{today[:7]}-01", today


def _expense_row(e: Expense) -> dict:
    cat = e.category
    return {
        "id": e.id,
        "expense_number": e.expense_number,
        "expense_date": e.expense_date,
        "category_id": e.category_id,
        "category_code": cat.code if cat else None,
        "category_name": cat.name_ar if cat else None,
        "kind": cat.kind if cat else None,
        "account_code": cat.account_code if cat else None,
        "amount": round(float(e.amount or 0.0), 2),
        "tax_amount": round(float(e.tax_amount or 0.0), 2),
        "deduction_amount": round(float(e.deduction_amount or 0.0), 2),
        "total": round(float(e.total or 0.0), 2),
        "net_payment": round(float(e.total or 0.0) - float(e.deduction_amount or 0.0), 2),
        "payment_method": e.payment_method,
        "payment_method_ar": expenses.PAYMENT_METHODS_AR.get(e.payment_method, e.payment_method),
        "beneficiary": e.beneficiary,
        "supplier_id": e.supplier_id,
        "employee_id": e.employee_id,
        "period_month": e.period_month,
        "reference": e.reference,
        "description": e.description,
        "status": e.status,
        "journal_entry_id": e.journal_entry_id,
        "cancel_reason": e.cancel_reason,
        "cancelled_by": e.cancelled_by,
        "created_by": e.created_by,
        "created_at": e.created_at.strftime("%Y-%m-%d %H:%M") if e.created_at else None,
    }


# --------------------------------------------------------------------------- #
# التصنيفات
# --------------------------------------------------------------------------- #
@router.get("/expenses/categories")
def list_expense_categories(_ctx: AuthContext = Depends(READ), session: Session = Depends(get_db)):
    expenses.ensure_expense_categories(session)
    ledger.ensure_chart(session)
    rows = session.scalars(select(ExpenseCategory).order_by(ExpenseCategory.sort_order, ExpenseCategory.id)).all()
    return [
        {
            "id": c.id,
            "code": c.code,
            "name_ar": c.name_ar,
            "name_en": c.name_en,
            "kind": c.kind,
            "account_code": c.account_code,
            "is_system": c.is_system,
            "is_derived": c.is_derived,
            "is_active": c.is_active,
            "sort_order": c.sort_order,
        }
        for c in rows
    ]


class CategoryIn(BaseModel):
    name_ar: str = Field(..., min_length=2, max_length=160)
    account_code: str = Field("5190", max_length=10)
    kind: str = "OTHER"
    is_active: bool = True


@router.post("/expenses/categories")
def create_expense_category(
    req: CategoryIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    expenses.ensure_expense_categories(session)
    code = next_serial_code(session, ExpenseCategory, "code", "EXPCAT", width=3)
    account_code = str(req.account_code or "5190").strip()
    account = session.scalar(select(Account).where(Account.code == account_code))
    if account is None:
        raise HTTPException(status_code=400, detail="حساب المصروف غير موجود في دليل الحسابات")
    if account.account_type != "EXPENSE":
        raise HTTPException(status_code=400, detail=f"الحساب {account_code} ليس حساب مصروفات")
    cat = ExpenseCategory(
        code=code,
        name_ar=req.name_ar.strip(),
        kind=(req.kind or "OTHER").upper(),
        account_code=account_code,
        is_system=False,
        is_derived=False,
        is_active=req.is_active,
        sort_order=500,
    )
    session.add(cat)
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="EXPENSE_CATEGORY_CREATE",
        entity_type="ExpenseCategory",
        entity_id=cat.code,
        new_value={"name": cat.name_ar, "account": cat.account_code},
    )
    return {"ok": True, "id": cat.id, "code": cat.code}


@router.put("/expenses/categories/{category_id}")
def update_expense_category(
    category_id: int,
    req: CategoryIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    cat = session.get(ExpenseCategory, category_id)
    if cat is None:
        raise HTTPException(status_code=404, detail="التصنيف غير موجود")
    if req.account_code != cat.account_code:
        account = session.scalar(select(Account).where(Account.code == req.account_code))
        if account is None or account.account_type != "EXPENSE":
            raise HTTPException(status_code=400, detail="حساب المصروف غير صحيح")
        cat.account_code = req.account_code
    cat.name_ar = req.name_ar.strip()
    cat.kind = (req.kind or cat.kind).upper()
    cat.is_active = req.is_active
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="EXPENSE_CATEGORY_UPDATE",
        entity_type="ExpenseCategory",
        entity_id=cat.code,
        new_value={"name": cat.name_ar, "account": cat.account_code, "active": cat.is_active},
    )
    return {"ok": True}


@router.get("/expenses/accounts")
def expense_accounts(_ctx: AuthContext = Depends(READ), session: Session = Depends(get_db)):
    """حسابات المصروفات المتاحة لربط تصنيف جديد."""
    ledger.ensure_chart(session)
    rows = session.scalars(
        select(Account)
        .where(Account.account_type == "EXPENSE")
        .order_by(Account.code)
    ).all()
    return [{"code": a.code, "name_ar": a.name_ar, "name_en": a.name_en} for a in rows]


# --------------------------------------------------------------------------- #
# الموظفون
# --------------------------------------------------------------------------- #
class EmployeeIn(BaseModel):
    name_ar: str = Field(..., min_length=2, max_length=160)
    job_title: Optional[str] = None
    department: Optional[str] = None
    phone: Optional[str] = None
    basic_salary: float = Field(0.0, ge=0)
    allowances: float = Field(0.0, ge=0)
    insurance_deduction: float = Field(0.0, ge=0)
    hired_on: Optional[str] = None
    is_active: bool = True
    notes: Optional[str] = None


def _employee_row(e: Employee) -> dict:
    return {
        "id": e.id,
        "code": e.code,
        "name_ar": e.name_ar,
        "job_title": e.job_title,
        "department": e.department,
        "phone": e.phone,
        "basic_salary": round(float(e.basic_salary or 0.0), 2),
        "allowances": round(float(e.allowances or 0.0), 2),
        "insurance_deduction": round(float(e.insurance_deduction or 0.0), 2),
        "gross_salary": e.gross_salary,
        "net_salary": e.net_salary,
        "hired_on": e.hired_on,
        "is_active": e.is_active,
        "notes": e.notes,
    }


@router.get("/employees")
def list_employees(
    include_inactive: bool = True,
    _ctx: AuthContext = Depends(READ),
    session: Session = Depends(get_db),
):
    stmt = select(Employee).order_by(Employee.is_active.desc(), Employee.name_ar)
    if not include_inactive:
        stmt = stmt.where(Employee.is_active.is_(True))
    return [_employee_row(e) for e in session.scalars(stmt).all()]


@router.post("/employees")
def create_employee(
    req: EmployeeIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    emp = Employee(
        code=next_serial_code(session, Employee, "code", "EMP", width=4),
        name_ar=req.name_ar.strip(),
        job_title=req.job_title,
        department=req.department,
        phone=req.phone,
        basic_salary=req.basic_salary,
        allowances=req.allowances,
        insurance_deduction=req.insurance_deduction,
        hired_on=req.hired_on,
        is_active=req.is_active,
        notes=req.notes,
    )
    session.add(emp)
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="EMPLOYEE_CREATE",
        entity_type="Employee",
        entity_id=emp.code,
        new_value={"name": emp.name_ar, "gross": emp.gross_salary},
    )
    return {"ok": True, "id": emp.id, "code": emp.code}


@router.put("/employees/{employee_id}")
def update_employee(
    employee_id: int,
    req: EmployeeIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    emp = session.get(Employee, employee_id)
    if emp is None:
        raise HTTPException(status_code=404, detail="الموظف غير موجود")
    emp.name_ar = req.name_ar.strip()
    emp.job_title = req.job_title
    emp.department = req.department
    emp.phone = req.phone
    emp.basic_salary = req.basic_salary
    emp.allowances = req.allowances
    emp.insurance_deduction = req.insurance_deduction
    emp.hired_on = req.hired_on
    emp.is_active = req.is_active
    emp.notes = req.notes
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="EMPLOYEE_UPDATE",
        entity_type="Employee",
        entity_id=emp.code,
        new_value={"name": emp.name_ar, "gross": emp.gross_salary},
    )
    return {"ok": True}


@router.delete("/employees/{employee_id}")
def delete_employee(
    employee_id: int,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    """لا حذف لموظف له رواتب مسجَّلة — يُعطَّل فقط حتى يبقى التاريخ سليماً."""
    emp = session.get(Employee, employee_id)
    if emp is None:
        raise HTTPException(status_code=404, detail="الموظف غير موجود")
    paid = session.scalar(
        select(Expense.id).where(Expense.employee_id == emp.id).limit(1)
    )
    if paid:
        emp.is_active = False
        return {"ok": True, "deactivated": True, "message_ar": "الموظف له رواتب مسجَّلة — تم تعطيله بدل حذفه"}
    session.delete(emp)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="EMPLOYEE_DELETE",
        entity_type="Employee",
        entity_id=emp.code,
    )
    return {"ok": True, "deleted": True}


# --------------------------------------------------------------------------- #
# مسير الرواتب
# --------------------------------------------------------------------------- #
class PayrollIn(BaseModel):
    period_month: str = Field(..., min_length=7, max_length=7)
    payment_method: str = "BANK"
    employee_ids: Optional[list[int]] = None


@router.get("/payroll/status")
def payroll_status(
    period_month: Optional[str] = None,
    _ctx: AuthContext = Depends(READ),
    session: Session = Depends(get_db),
):
    expenses.ensure_expense_categories(session)
    return expenses.payroll_status(session, period_month or local_today()[:7])


@router.post("/payroll/run")
def run_payroll(
    req: PayrollIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    try:
        return expenses.run_payroll(
            session,
            period_month=req.period_month,
            username=ctx.username,
            user_role=ctx.role_code,
            payment_method=req.payment_method,
            employee_ids=req.employee_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# المصروفات
# --------------------------------------------------------------------------- #
class ExpenseIn(BaseModel):
    category_id: int
    amount: float = Field(..., gt=0)
    expense_date: Optional[str] = None
    payment_method: str = "CASH"
    beneficiary: Optional[str] = None
    supplier_id: Optional[int] = None
    period_month: Optional[str] = None
    reference: Optional[str] = None
    description: Optional[str] = None
    tax_amount: float = Field(0.0, ge=0)
    deduction_amount: float = Field(0.0, ge=0)


@router.get("/expenses")
def list_expenses(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    category_id: Optional[int] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 300,
    _ctx: AuthContext = Depends(READ),
    session: Session = Depends(get_db),
):
    expenses.ensure_expense_categories(session)
    stmt = select(Expense).order_by(Expense.expense_date.desc(), Expense.id.desc())
    if date_from:
        stmt = stmt.where(Expense.expense_date >= date_from)
    if date_to:
        stmt = stmt.where(Expense.expense_date <= date_to)
    if category_id:
        stmt = stmt.where(Expense.category_id == category_id)
    if status:
        stmt = stmt.where(Expense.status == status.upper())
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            Expense.expense_number.like(like)
            | Expense.beneficiary.like(like)
            | Expense.description.like(like)
            | Expense.reference.like(like)
        )
    rows = session.scalars(stmt.limit(max(1, min(limit, 1000)))).all()
    return [_expense_row(e) for e in rows]


@router.post("/expenses")
def create_expense(
    req: ExpenseIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    try:
        exp = expenses.create_expense(
            session,
            category_id=req.category_id,
            amount=req.amount,
            expense_date=req.expense_date,
            payment_method=req.payment_method,
            beneficiary=req.beneficiary,
            supplier_id=req.supplier_id,
            period_month=req.period_month,
            reference=req.reference,
            description=req.description,
            tax_amount=req.tax_amount,
            deduction_amount=req.deduction_amount,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "id": exp.id, "expense_number": exp.expense_number, **_expense_row(exp)}


# --------------------------------------------------------------------------- #
# الملخص وقطع الغيار
# --------------------------------------------------------------------------- #
@router.get("/expenses/summary")
def get_expense_summary(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(READ),
    session: Session = Depends(get_db),
):
    d1, d2 = _default_period()
    return expenses.expense_summary(
        session, date_from=date_from or d1, date_to=date_to or d2
    )


@router.get("/expenses/spare-parts")
def spare_parts_consumed(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(READ),
    session: Session = Depends(get_db),
):
    d1, d2 = _default_period()
    return expenses.spare_parts_expenses(session, date_from=date_from or d1, date_to=date_to or d2)


@router.post("/expenses/spare-parts/reconcile")
def reconcile_spare_parts(
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    result = expenses.reconcile_spare_parts(session, username=ctx.username)
    return {
        "ok": True,
        **result,
        "message_ar": (
            f"تم ترحيل {result['posted_issues']} صرف و{result['posted_receipts']} توريد إلى المصروفات"
            + (f" — وتخطّي {result['skipped_closed_periods']} حركة في شهور مقفلة" if result["skipped_closed_periods"] else "")
        ),
    }


@router.get("/expenses/suppliers")
def expense_suppliers(_ctx: AuthContext = Depends(READ), session: Session = Depends(get_db)):
    rows = session.scalars(select(Supplier).order_by(Supplier.name)).all()
    return [{"id": s.id, "name": s.name} for s in rows]


@router.get("/expenses/{expense_id}")
def get_expense(
    expense_id: int,
    _ctx: AuthContext = Depends(READ),
    session: Session = Depends(get_db),
):
    exp = session.get(Expense, expense_id)
    if exp is None:
        raise HTTPException(status_code=404, detail="المصروف غير موجود")
    return _expense_row(exp)


class CancelIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=400)


@router.post("/expenses/{expense_id}/cancel")
def cancel_expense(
    expense_id: int,
    req: CancelIn,
    ctx: AuthContext = Depends(WRITE),
    session: Session = Depends(get_db),
):
    try:
        exp = expenses.cancel_expense(
            session, expense_id, reason=req.reason.strip(), username=ctx.username, user_role=ctx.role_code
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "ok": True,
        "status": exp.status,
        "message_ar": "تم إلغاء المصروف بقيد عكسي كامل — الأرقام في الأرباح تحدّثت فوراً",
    }
