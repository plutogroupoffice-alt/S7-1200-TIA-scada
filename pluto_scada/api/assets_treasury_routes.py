"""Fixed assets, bank reconciliation and the daily cash drawer."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm
from pluto_scada.db.models import BankAccount, BankStatementLine, CashSession, FixedAsset
from pluto_scada.services import asset_service, treasury_service
from pluto_scada.services.finance_report_service import render_finance_html
from pluto_scada.timeutil import local_now

router = APIRouter(prefix="/api", tags=["Assets & Treasury"])

FIN_READ = require_any_perm("report.financial", "system.settings")
FIN_WRITE = require_any_perm("report.financial", "system.settings")


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #
class AssetIn(BaseModel):
    name: str
    cost: float = Field(gt=0)
    category: str = "MACHINERY"
    salvage_value: float = Field(default=0.0, ge=0)
    useful_life_months: Optional[int] = Field(default=None, ge=1, le=600)
    purchase_date: Optional[str] = None
    depreciation_start: Optional[str] = None
    location: Optional[str] = None
    serial_number: Optional[str] = None
    notes: Optional[str] = None


class DepreciationIn(BaseModel):
    year: Optional[int] = None
    month: Optional[int] = None
    dry_run: bool = False


class DisposalIn(BaseModel):
    proceeds: float = Field(default=0.0, ge=0)
    reason: str = ""
    method: str = "CASH"


class BankAccountIn(BaseModel):
    name: str
    bank_name: Optional[str] = None
    account_number: Optional[str] = None
    gl_code: str = "1010"
    opening_balance: float = 0.0


class StatementLineIn(BaseModel):
    statement_date: str
    description: Optional[str] = None
    reference: Optional[str] = None
    deposit: float = 0.0
    withdrawal: float = 0.0
    balance_after: Optional[float] = None


class StatementIn(BaseModel):
    lines: list[StatementLineIn]


class MatchIn(BaseModel):
    statement_line_id: int
    journal_line_id: Optional[int] = None


class OpenCashIn(BaseModel):
    opening_float: float = 0.0
    shift: Optional[str] = None
    notes: Optional[str] = None


class CloseCashIn(BaseModel):
    counted_cash: float = Field(ge=0)
    notes: Optional[str] = None


# --------------------------------------------------------------------------- #
# Fixed assets
# --------------------------------------------------------------------------- #
@router.get("/assets")
def list_assets(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    return asset_service.asset_register(session)


@router.post("/assets")
def create_asset(
    req: AssetIn, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)
):
    try:
        asset = asset_service.create_asset(
            session,
            name=req.name,
            cost=req.cost,
            category=req.category,
            salvage_value=req.salvage_value,
            useful_life_months=req.useful_life_months,
            purchase_date=req.purchase_date,
            depreciation_start=req.depreciation_start,
            location=req.location,
            serial_number=req.serial_number,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return {
            "id": asset.id,
            "asset_code": asset.asset_code,
            "name": asset.name,
            "cost": asset.cost,
            "monthly_charge": asset_service.monthly_charge(asset),
            "book_value": asset.book_value,
            "status": asset.status,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/assets/depreciation")
def run_depreciation(
    req: DepreciationIn, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)
):
    today = local_now()
    try:
        return asset_service.run_depreciation(
            session,
            year=req.year or today.year,
            month=req.month or today.month,
            username=ctx.username,
            user_role=ctx.role_code,
            dry_run=req.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/assets/{asset_id}/dispose")
def dispose_asset(
    asset_id: int,
    req: DisposalIn,
    ctx: AuthContext = Depends(FIN_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return asset_service.dispose_asset(
            session,
            asset_id=asset_id,
            proceeds=req.proceeds,
            reason=req.reason,
            method=req.method,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/assets/register/print", response_class=HTMLResponse)
def print_asset_register(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    data = asset_service.asset_register(session)
    sections = [
        {
            "title": "ملخص الأصول",
            "kind": "kv",
            "items": [
                ("عدد الأصول القائمة", data["active_count"]),
                ("إجمالي التكلفة", data["total_cost"]),
                ("مجمع الإهلاك", data["total_accumulated"]),
                ("القيمة الدفترية", data["total_book_value"]),
                ("إهلاك العام الحالي", data["depreciation_this_year"]),
            ],
        },
        {
            "title": "سجل الأصول الثابتة",
            "kind": "table",
            "columns": ["الكود", "الأصل", "التصنيف", "تاريخ الشراء", "التكلفة", "مجمع الإهلاك", "القيمة الدفترية", "الحالة"],
            "rows": [
                [
                    a["asset_code"],
                    a["name"],
                    a["category_ar"],
                    a["purchase_date"],
                    a["cost"],
                    a["accumulated_depreciation"],
                    a["book_value"],
                    a["status_ar"],
                ]
                for a in data["assets"]
            ],
        },
    ]
    return HTMLResponse(
        render_finance_html(
            "سجل الأصول الثابتة والإهلاك",
            f"كما في {data['generated_at']}",
            sections,
            {},
        )
    )


# --------------------------------------------------------------------------- #
# Bank reconciliation
# --------------------------------------------------------------------------- #
@router.get("/bank-accounts")
def list_bank_accounts(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    rows = session.scalars(select(BankAccount).order_by(BankAccount.id)).all()
    return [
        {
            "id": a.id,
            "code": a.code,
            "name": a.name,
            "bank_name": a.bank_name,
            "account_number": a.account_number,
            "gl_code": a.gl_code,
            "opening_balance": a.opening_balance,
            "is_active": a.is_active,
        }
        for a in rows
    ]


@router.post("/bank-accounts")
def create_bank_account(
    req: BankAccountIn, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)
):
    try:
        a = treasury_service.create_bank_account(
            session,
            name=req.name,
            bank_name=req.bank_name,
            account_number=req.account_number,
            gl_code=req.gl_code,
            opening_balance=req.opening_balance,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return {"id": a.id, "code": a.code, "name": a.name, "gl_code": a.gl_code}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/bank-accounts/{account_id}/statement")
def list_statement(
    account_id: int, _ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)
):
    rows = session.scalars(
        select(BankStatementLine)
        .where(BankStatementLine.bank_account_id == account_id)
        .order_by(BankStatementLine.statement_date.desc(), BankStatementLine.id.desc())
        .limit(300)
    ).all()
    return [
        {
            "id": r.id,
            "statement_date": r.statement_date,
            "description": r.description,
            "reference": r.reference,
            "deposit": r.deposit,
            "withdrawal": r.withdrawal,
            "balance_after": r.balance_after,
            "status": r.status,
            "matched_line_id": r.matched_line_id,
            "matched_by": r.matched_by,
        }
        for r in rows
    ]


@router.post("/bank-accounts/{account_id}/statement")
def import_statement(
    account_id: int,
    req: StatementIn,
    ctx: AuthContext = Depends(FIN_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return treasury_service.import_statement(
            session,
            bank_account_id=account_id,
            lines=[l.model_dump() for l in req.lines],
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/bank-accounts/{account_id}/auto-match")
def auto_match(
    account_id: int, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)
):
    try:
        return treasury_service.auto_match(
            session, bank_account_id=account_id, username=ctx.username, user_role=ctx.role_code
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/bank-accounts/match")
def manual_match(req: MatchIn, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)):
    try:
        return treasury_service.manual_match(
            session,
            statement_line_id=req.statement_line_id,
            journal_line_id=req.journal_line_id,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/bank-accounts/{account_id}/reconciliation")
def get_reconciliation(
    account_id: int,
    statement_balance: Optional[float] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    try:
        return treasury_service.reconciliation(
            session, bank_account_id=account_id, statement_balance=statement_balance
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/bank-accounts/{account_id}/book-lines")
def book_lines(
    account_id: int, limit: int = 100, _ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)
):
    return treasury_service.list_book_lines(session, bank_account_id=account_id, limit=limit)


@router.get("/bank-accounts/{account_id}/reconciliation/print", response_class=HTMLResponse)
def print_reconciliation(
    account_id: int,
    statement_balance: Optional[float] = None,
    _ctx: AuthContext = Depends(FIN_READ),
    session: Session = Depends(get_db),
):
    data = treasury_service.reconciliation(session, bank_account_id=account_id, statement_balance=statement_balance)
    acc = data["bank_account"]
    sections = [
        {
            "title": "ملخص المطابقة",
            "kind": "kv",
            "items": [
                ("الحساب", f"{acc['name']} ({acc['code']})"),
                ("البنك", acc["bank_name"] or "—"),
                ("رقم الحساب", acc["account_number"] or "—"),
                ("رصيد الدفاتر", data["book_balance"]),
                ("رصيد الكشف البنكي", data["bank_statement_balance"] if data["bank_statement_balance"] is not None else "—"),
                ("الفرق", data["difference"] if data["difference"] is not None else "—"),
                ("بنود غير مطابقة", data["unmatched_count"]),
                ("إيداعات معلقة", data["unmatched_deposits"]),
                ("مسحوبات معلقة", data["unmatched_withdrawals"]),
                ("الحالة", "مطابق" if data["reconciled"] else "يحتاج متابعة"),
            ],
        },
        {
            "title": "بنود الكشف غير المطابقة",
            "kind": "table",
            "columns": ["التاريخ", "البيان", "المرجع", "إيداع", "سحب"],
            "rows": [
                [r["statement_date"], r["description"] or "", r["reference"] or "", r["deposit"], r["withdrawal"]]
                for r in data["unmatched_lines"]
            ],
        },
    ]
    return HTMLResponse(
        render_finance_html(
            "مطابقة الحساب البنكي", f"كما في {data['generated_at']}", sections, {}
        )
    )


# --------------------------------------------------------------------------- #
# Daily cash
# --------------------------------------------------------------------------- #
@router.get("/cash/session")
def current_cash_session(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    row = session.scalar(select(CashSession).where(CashSession.status == "OPEN"))
    if row is None:
        return {"open": False, "session": None}
    return {"open": True, "session": treasury_service.cash_session_detail(session, row.id)}


@router.post("/cash/open")
def open_cash(req: OpenCashIn, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)):
    try:
        cash = treasury_service.open_cash_session(
            session,
            opening_float=req.opening_float,
            shift=req.shift,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return treasury_service.cash_session_detail(session, cash.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/cash/{cash_id}/close")
def close_cash(
    cash_id: int, req: CloseCashIn, ctx: AuthContext = Depends(FIN_WRITE), session: Session = Depends(get_db)
):
    try:
        return treasury_service.close_cash_session(
            session,
            cash_id=cash_id,
            counted_cash=req.counted_cash,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/cash/history")
def cash_history(limit: int = 60, _ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    return treasury_service.cash_history(session, limit=limit)


@router.get("/cash/{cash_id}/print", response_class=HTMLResponse)
def print_cash_session(cash_id: int, _ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    try:
        d = treasury_service.cash_session_detail(session, cash_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    sections = [
        {
            "title": "ملخص الخزينة",
            "kind": "kv",
            "items": [
                ("رقم الجلسة", d["session_number"]),
                ("التاريخ", d["session_date"]),
                ("الوردية", d["shift"] or "—"),
                ("الرصيد الافتتاحي", d["opening_float"]),
                ("إجمالي الوارد", d["inflow"]),
                ("إجمالي المنصرف", d["outflow"]),
                ("النقدية المتوقعة", d["expected_cash"]),
                ("النقدية المعدودة", d["counted_cash"] if d["counted_cash"] is not None else "—"),
                ("الفرق", d["variance"] if d["variance"] is not None else "—"),
                ("الحالة", "مفتوحة" if d["status"] == "OPEN" else "مقفلة"),
                ("أُقفلت بواسطة", d["closed_by"] or "—"),
            ],
        },
        {
            "title": "حركات الخزينة",
            "kind": "table",
            "columns": ["القيد", "التاريخ", "البيان", "وارد", "منصرف"],
            "rows": [[m["entry_number"], m["entry_date"], m["description"], m["in"], m["out"]] for m in d["movements"]],
        },
    ]
    return HTMLResponse(
        render_finance_html(
            "تقرير الخزينة اليومية",
            f"{d['session_number']} — {d['session_date']}",
            sections,
            {},
        )
    )


# --------------------------------------------------------------------------- #
# Simplified treasury: one receipt / one payment, and a one-figure reconciliation
# --------------------------------------------------------------------------- #
class TreasuryMovementIn(BaseModel):
    direction: str = Field(..., description="RECEIVE أو PAY")
    method: str = "CASH"
    amount: float = Field(..., gt=0)
    category: str
    description: Optional[str] = None
    reference: Optional[str] = None
    entry_date: Optional[str] = None


class MonthlyReconcileIn(BaseModel):
    book_balance: float
    statement_balance: float
    month: Optional[str] = None
    bank_account_id: Optional[int] = None
    post_variance: bool = False
    description: Optional[str] = None


class DepreciationIn2(BaseModel):
    year: Optional[int] = None
    month: Optional[int] = None
    dry_run: bool = False


@router.get("/treasury/categories")
def treasury_categories(_ctx: AuthContext = Depends(FIN_READ)):
    return treasury_service.treasury_categories()


@router.get("/treasury/position")
def treasury_position(_ctx: AuthContext = Depends(FIN_READ), session: Session = Depends(get_db)):
    return treasury_service.cash_position(session)


@router.post("/treasury/movement")
def treasury_movement(
    req: TreasuryMovementIn,
    ctx: AuthContext = Depends(FIN_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return treasury_service.simple_movement(
            session,
            direction=req.direction,
            method=req.method,
            amount=req.amount,
            category=req.category,
            description=req.description,
            reference=req.reference,
            entry_date=req.entry_date,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/treasury/reconcile-month")
def treasury_reconcile_month(
    req: MonthlyReconcileIn,
    ctx: AuthContext = Depends(FIN_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return treasury_service.monthly_reconciliation(
            session,
            book_balance=req.book_balance,
            statement_balance=req.statement_balance,
            month=req.month,
            bank_account_id=req.bank_account_id,
            post_variance=req.post_variance,
            description=req.description,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/assets/depreciation-monthly")
def run_depreciation_monthly(
    req: DepreciationIn2,
    ctx: AuthContext = Depends(FIN_WRITE),
    session: Session = Depends(get_db),
):
    """Depreciate the whole month as **one** aggregated journal entry."""
    today = local_now()
    try:
        return asset_service.run_depreciation(
            session,
            year=req.year or today.year,
            month=req.month or today.month,
            username=ctx.username,
            user_role=ctx.role_code,
            dry_run=req.dry_run,
            aggregate_entry=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
