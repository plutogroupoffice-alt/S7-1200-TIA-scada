"""Treasury: bank reconciliation and the daily cash session (الخزينة اليومية).

Two controls that every cash-heavy plant needs and that this system was missing:

**Bank reconciliation** — the bank statement is imported line by line and matched to the
journal lines on the bank's GL account. Whatever is left unmatched *is* the explanation
of the difference between the bank and the books: a cheque written but not yet cleared,
a transfer the bank has not posted, or a fee nobody recorded.

**Daily cash session** — the drawer is opened with a float, all cash movements of the day
are read from the ledger, and at closing the counted cash is compared with the expected
cash. The variance is posted, not hidden:

    shortage:  Dr 5900 cash shortage   /  Cr 1000 cash
    overage:   Dr 1000 cash            /  Cr 5900 cash

Nothing here edits a posted entry — the ledger stays append-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    BankAccount,
    BankStatementLine,
    CashSession,
    JournalEntry,
    JournalLine,
)
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now


# --------------------------------------------------------------------------- #
# Bank accounts
# --------------------------------------------------------------------------- #
def create_bank_account(
    session: Session,
    *,
    name: str,
    bank_name: Optional[str] = None,
    account_number: Optional[str] = None,
    gl_code: str = "1010",
    opening_balance: float = 0.0,
    username: str = "system",
    user_role: str = "accountant",
) -> BankAccount:
    if not (name or "").strip():
        raise ValueError("اسم الحساب البنكي مطلوب")
    existing = session.scalar(select(BankAccount).where(BankAccount.name == name.strip()))
    if existing is not None:
        raise ValueError("يوجد حساب بنكي بنفس الاسم بالفعل")
    account = BankAccount(
        code=next_serial_code(session, BankAccount, "code", "BA", width=3, with_year=False),
        name=name.strip()[:160],
        bank_name=bank_name,
        account_number=account_number,
        gl_code=str(gl_code or "1010"),
        opening_balance=money_utils.money(opening_balance or 0.0),
    )
    session.add(account)
    session.flush()
    if account.opening_balance:
        ledger.post_entry(
            session,
            entry_date=local_now().strftime("%Y-%m-%d"),
            description=f"رصيد افتتاحي — حساب بنكي {account.name}",
            lines=[(account.gl_code, account.opening_balance, 0.0), ("3000", 0.0, account.opening_balance)],
            source_type="BANK_OPENING",
            source_id=account.id,
            reference=account.code,
            username=username,
        )
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_BANK_ACCOUNT",
        entity_type="BankAccount",
        entity_id=account.code,
        new_value={"name": account.name, "gl_code": account.gl_code, "opening": account.opening_balance},
    )
    return account


def import_statement(
    session: Session,
    *,
    bank_account_id: int,
    lines: Iterable[dict[str, Any]],
    username: str = "accountant",
    user_role: str = "accountant",
) -> dict[str, Any]:
    """Import statement lines, ignoring the ones already imported (same date/amount/ref)."""
    account = session.get(BankAccount, bank_account_id)
    if account is None:
        raise ValueError("الحساب البنكي غير موجود")
    existing = {
        (_norm_date(r.statement_date), round(r.deposit, 2), round(r.withdrawal, 2), (r.reference or ""))
        for r in session.scalars(
            select(BankStatementLine).where(BankStatementLine.bank_account_id == account.id)
        ).all()
    }
    added = 0
    duplicates = 0
    for row in lines:
        date = _norm_date(row.get("statement_date") or row.get("date"))
        deposit = money_utils.money(row.get("deposit") or 0)
        withdrawal = money_utils.money(row.get("withdrawal") or 0)
        if not date or (deposit == 0 and withdrawal == 0):
            continue
        key = (date, deposit, withdrawal, (row.get("reference") or ""))
        if key in existing:
            duplicates += 1
            continue
        session.add(
            BankStatementLine(
                bank_account_id=account.id,
                statement_date=date,
                description=(row.get("description") or "")[:255] or None,
                reference=row.get("reference"),
                deposit=deposit,
                withdrawal=withdrawal,
                balance_after=money_utils.money(row["balance_after"]) if row.get("balance_after") is not None else None,
            )
        )
        existing.add(key)
        added += 1
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="IMPORT_BANK_STATEMENT",
        entity_type="BankAccount",
        entity_id=account.code,
        new_value={"lines_added": added, "duplicates_skipped": duplicates},
    )
    return {
        "bank_account": account.name,
        "lines_added": added,
        "duplicates_skipped": duplicates,
        "message_ar": f"أُضيف {added} سطراً من كشف الحساب ({duplicates} مكرر تم تجاهله)",
    }


def auto_match(
    session: Session, *, bank_account_id: int, days: int = 5, username: str = "accountant", user_role: str = "accountant"
) -> dict[str, Any]:
    """Match statement lines to journal lines by amount, direction and a ±days window."""
    account = session.get(BankAccount, bank_account_id)
    if account is None:
        raise ValueError("الحساب البنكي غير موجود")
    matched_lines = {
        r.matched_line_id
        for r in session.scalars(
            select(BankStatementLine).where(
                BankStatementLine.bank_account_id == account.id,
                BankStatementLine.matched_line_id.isnot(None),
            )
        ).all()
        if r.matched_line_id
    }
    book_rows = session.scalars(
        select(JournalLine)
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.account_code == account.gl_code)
        .order_by(JournalLine.id)
    ).all()
    statement_rows = session.scalars(
        select(BankStatementLine)
        .where(
            BankStatementLine.bank_account_id == account.id,
            BankStatementLine.status == "UNMATCHED",
        )
        .order_by(BankStatementLine.statement_date, BankStatementLine.id)
    ).all()

    matched = 0
    for line in statement_rows:
        amount = money_utils.money(line.deposit or line.withdrawal)
        want_debit = (line.deposit or 0) > 0
        stmt_date = _parse_date(line.statement_date)
        for row in book_rows:
            if row.id in matched_lines:
                continue
            row_amount = money_utils.money(row.debit if want_debit else row.credit)
            if row_amount != amount:
                continue
            entry_date = _parse_date(row.entry.entry_date)
            if stmt_date and entry_date and abs((stmt_date - entry_date).days) > days:
                continue
            line.status = "MATCHED"
            line.matched_line_id = row.id
            line.matched_by = username
            line.matched_at = local_now()
            matched_lines.add(row.id)
            matched += 1
            break
    session.flush()
    remaining = session.scalar(
        select(func.count()).select_from(BankStatementLine).where(
            BankStatementLine.bank_account_id == account.id,
            BankStatementLine.status == "UNMATCHED",
        )
    )
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="BANK_AUTO_MATCH",
        entity_type="BankAccount",
        entity_id=account.code,
        new_value={"matched": matched, "unmatched_left": int(remaining or 0)},
    )
    return {
        "matched": matched,
        "unmatched_statement_lines": int(remaining or 0),
        "message_ar": f"طابقت الآلية {matched} سطراً — تبقى {int(remaining or 0)} سطراً غير مطابق",
    }


def manual_match(
    session: Session,
    *,
    statement_line_id: int,
    journal_line_id: Optional[int],
    username: str = "accountant",
    user_role: str = "accountant",
) -> dict[str, Any]:
    line = session.get(BankStatementLine, statement_line_id)
    if line is None:
        raise ValueError("سطر كشف الحساب غير موجود")
    if journal_line_id is None:
        line.status = "UNMATCHED"
        line.matched_line_id = None
        line.matched_by = None
        line.matched_at = None
        session.flush()
        return {"ok": True, "status": "UNMATCHED"}
    row = session.get(JournalLine, journal_line_id)
    if row is None:
        raise ValueError("سطر اليومية غير موجود")
    line.status = "MATCHED"
    line.matched_line_id = row.id
    line.matched_by = username
    line.matched_at = local_now()
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="BANK_MANUAL_MATCH",
        entity_type="BankStatementLine",
        entity_id=str(line.id),
        new_value={"journal_line": row.id, "amount": row.debit or row.credit},
    )
    return {"ok": True, "status": "MATCHED", "journal_line_id": row.id}


def reconciliation(
    session: Session, *, bank_account_id: int, statement_balance: Optional[float] = None
) -> dict[str, Any]:
    """Book vs bank, with the unmatched items that explain the gap."""
    account = session.get(BankAccount, bank_account_id)
    if account is None:
        raise ValueError("الحساب البنكي غير موجود")

    totals = session.execute(
        select(
            func.coalesce(func.sum(JournalLine.debit), 0.0),
            func.coalesce(func.sum(JournalLine.credit), 0.0),
        ).where(JournalLine.account_code == account.gl_code)
    ).one()
    book_balance = money_utils.money(float(totals[0]) - float(totals[1]))

    matched_totals = session.execute(
        select(
            func.coalesce(func.sum(BankStatementLine.deposit), 0.0),
            func.coalesce(func.sum(BankStatementLine.withdrawal), 0.0),
        ).where(BankStatementLine.bank_account_id == account.id)
    ).one()
    statement_activity = money_utils.money(float(matched_totals[0]) - float(matched_totals[1]))

    unmatched = session.scalars(
        select(BankStatementLine)
        .where(BankStatementLine.bank_account_id == account.id, BankStatementLine.status == "UNMATCHED")
        .order_by(BankStatementLine.statement_date)
    ).all()
    unmatched_deposits = money_utils.total(l.deposit for l in unmatched)
    unmatched_withdrawals = money_utils.total(l.withdrawal for l in unmatched)

    last_line = session.scalar(
        select(BankStatementLine)
        .where(BankStatementLine.bank_account_id == account.id, BankStatementLine.balance_after.isnot(None))
        .order_by(BankStatementLine.statement_date.desc(), BankStatementLine.id.desc())
        .limit(1)
    )
    bank_statement_balance = (
        money_utils.money(statement_balance)
        if statement_balance is not None
        else (money_utils.money(last_line.balance_after) if last_line else None)
    )

    # Every matched pair is already in the books, so the residual difference is exactly the
    # unmatched statement activity, adjusted for what the bank has not posted yet.
    difference = (
        money_utils.sub(bank_statement_balance, book_balance) if bank_statement_balance is not None else None
    )
    return {
        "bank_account": {
            "id": account.id,
            "code": account.code,
            "name": account.name,
            "bank_name": account.bank_name,
            "account_number": account.account_number,
            "gl_code": account.gl_code,
            "opening_balance": account.opening_balance,
        },
        "book_balance": book_balance,
        "statement_activity": statement_activity,
        "bank_statement_balance": bank_statement_balance,
        "difference": difference,
        "unmatched_count": len(unmatched),
        "unmatched_deposits": unmatched_deposits,
        "unmatched_withdrawals": unmatched_withdrawals,
        "unmatched_lines": [
            {
                "id": l.id,
                "statement_date": l.statement_date,
                "description": l.description,
                "reference": l.reference,
                "deposit": l.deposit,
                "withdrawal": l.withdrawal,
            }
            for l in unmatched
        ],
        "reconciled": difference is not None and abs(difference) <= 0.01 and not unmatched,
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def list_book_lines(session: Session, *, bank_account_id: int, limit: int = 100) -> list[dict[str, Any]]:
    """Journal lines on the bank's GL account, so a clerk can match them by hand."""
    account = session.get(BankAccount, bank_account_id)
    if account is None:
        raise ValueError("الحساب البنكي غير موجود")
    rows = session.scalars(
        select(JournalLine)
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.account_code == account.gl_code)
        .order_by(JournalLine.id.desc())
        .limit(max(1, min(500, limit)))
    ).all()
    return [
        {
            "id": r.id,
            "entry_number": r.entry.entry_number,
            "entry_date": r.entry.entry_date,
            "description": r.description or r.entry.description,
            "debit": r.debit,
            "credit": r.credit,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# Daily cash session
# --------------------------------------------------------------------------- #
def open_cash_session(
    session: Session,
    *,
    opening_float: float,
    shift: Optional[str] = None,
    notes: Optional[str] = None,
    username: str = "cashier",
    user_role: str = "accountant",
) -> CashSession:
    already = session.scalar(select(CashSession).where(CashSession.status == "OPEN"))
    if already is not None:
        raise ValueError(
            f"توجد خزينة مفتوحة بالفعل ({already.session_number}) — يجب إقفالها أولاً قبل فتح أخرى"
        )
    today = local_now().strftime("%Y-%m-%d")
    cash = CashSession(
        session_number=next_serial_code(session, CashSession, "session_number", "CS", width=4, with_year=True),
        session_date=today,
        shift=shift,
        opening_float=money_utils.money(opening_float or 0.0),
        status="OPEN",
        opened_by=username,
        opened_at=local_now(),
        notes=notes,
    )
    session.add(cash)
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="OPEN_CASH_SESSION",
        entity_type="CashSession",
        entity_id=cash.session_number,
        new_value={"opening_float": cash.opening_float, "shift": shift},
    )
    return cash


def cash_movements(session: Session, cash: CashSession) -> list[dict[str, Any]]:
    """Every journal line that touched the cash drawer since the session was opened."""
    rows = session.scalars(
        select(JournalLine)
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.account_code == ledger.CASH, JournalEntry.created_at >= cash.opened_at)
        .order_by(JournalLine.id)
    ).all()
    return [
        {
            "id": r.id,
            "entry_number": r.entry.entry_number,
            "entry_date": r.entry.entry_date,
            "description": r.description or r.entry.description,
            "in": r.debit,
            "out": r.credit,
        }
        for r in rows
    ]


def cash_session_detail(session: Session, cash_id: int) -> dict[str, Any]:
    cash = session.get(CashSession, cash_id)
    if cash is None:
        raise ValueError("جلسة الخزينة غير موجودة")
    movements = cash_movements(session, cash)
    inflow = money_utils.total(m["in"] for m in movements)
    outflow = money_utils.total(m["out"] for m in movements)
    expected = money_utils.money(
        money_utils.dec(cash.opening_float) + money_utils.dec(inflow) - money_utils.dec(outflow)
    )
    return {
        "id": cash.id,
        "session_number": cash.session_number,
        "session_date": cash.session_date,
        "shift": cash.shift,
        "status": cash.status,
        "opening_float": cash.opening_float,
        "inflow": inflow,
        "outflow": outflow,
        "expected_cash": expected,
        "counted_cash": cash.counted_cash,
        "variance": cash.variance,
        "opened_by": cash.opened_by,
        "opened_at": cash.opened_at.strftime("%Y-%m-%d %H:%M"),
        "closed_by": cash.closed_by,
        "closed_at": cash.closed_at.strftime("%Y-%m-%d %H:%M") if cash.closed_at else None,
        "journal_entry_id": cash.journal_entry_id,
        "notes": cash.notes,
        "movements": movements,
    }


def close_cash_session(
    session: Session,
    *,
    cash_id: int,
    counted_cash: float,
    notes: Optional[str] = None,
    username: str = "cashier",
    user_role: str = "accountant",
) -> dict[str, Any]:
    cash = session.get(CashSession, cash_id)
    if cash is None:
        raise ValueError("جلسة الخزينة غير موجودة")
    if cash.status == "CLOSED":
        raise ValueError("الجلسة مقفلة بالفعل")
    detail = cash_session_detail(session, cash_id)
    counted = money_utils.money(counted_cash)
    expected = detail["expected_cash"]
    variance = money_utils.sub(counted, expected)   # + overage, − shortage
    entry = None
    if variance != 0:
        entry = ledger.post_entry(
            session,
            entry_date=cash.session_date,
            description=(
                f"إقفال خزينة {cash.session_number} — "
                + ("زيادة" if variance > 0 else "عجز")
                + f" {abs(variance):,.2f} ج.م"
            ),
            lines=(
                [(ledger.CASH, variance, 0.0), (ledger.CASH_VARIANCE, 0.0, variance)]
                if variance > 0
                else [(ledger.CASH_VARIANCE, -variance, 0.0), (ledger.CASH, 0.0, -variance)]
            ),
            source_type="CASH_VARIANCE",
            source_id=cash.id,
            reference=cash.session_number,
            username=username,
        )
    cash.counted_cash = counted
    cash.expected_cash = expected
    cash.variance = variance
    cash.status = "CLOSED"
    cash.closed_by = username
    cash.closed_at = local_now()
    cash.journal_entry_id = entry.id if entry else None
    if notes:
        cash.notes = ((cash.notes or "") + " | " + notes).strip(" |")[:500]
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CLOSE_CASH_SESSION",
        entity_type="CashSession",
        entity_id=cash.session_number,
        old_value={"expected": expected},
        new_value={"counted": counted, "variance": variance, "journal_entry": entry.entry_number if entry else None},
    )
    return {
        "session_number": cash.session_number,
        "expected_cash": expected,
        "counted_cash": counted,
        "variance": variance,
        "variance_ar": "زيادة" if variance > 0 else ("عجز" if variance < 0 else "مطابق تماماً"),
        "journal_entry": entry.entry_number if entry else None,
        "message_ar": (
            f"أُقفلت الخزينة {cash.session_number}: متوقع {expected:,.2f} · معدود {counted:,.2f} · "
            + ("زيادة" if variance > 0 else "عجز")
            + f" {abs(variance):,.2f}"
        ),
    }


def cash_history(session: Session, limit: int = 60) -> list[dict[str, Any]]:
    rows = session.scalars(select(CashSession).order_by(CashSession.id.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "session_number": r.session_number,
            "session_date": r.session_date,
            "shift": r.shift,
            "status": r.status,
            "opening_float": r.opening_float,
            "expected_cash": r.expected_cash,
            "counted_cash": r.counted_cash,
            "variance": r.variance,
            "closed_by": r.closed_by,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
def _parse_date(value) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None


def _norm_date(value) -> str:
    d = _parse_date(value)
    return d.strftime("%Y-%m-%d") if d else ""


# --------------------------------------------------------------------------- #
# Simplified manual treasury — one screen, one entry, no forgotten step
# --------------------------------------------------------------------------- #
# The accountant describes *what happened* (money in / money out and why); the counter
# account is derived here. Nothing has to be typed as a debit and a credit, so the entry
# can never be posted unbalanced or to the wrong side.
TREASURY_CATEGORIES: tuple[tuple[str, str, str, str], ...] = (
    ("CUSTOMER_COLLECTION", "تحصيل من عميل", ledger.AR, "IN"),
    ("SUPPLIER_PAYMENT", "سداد لمورد", ledger.AP, "OUT"),
    ("OPERATING_EXPENSE", "مصروف تشغيلي (كهرباء، أجور، نقل)", "5100", "OUT"),
    ("MAINTENANCE", "قطع غيار وصيانة", "5200", "OUT"),
    ("VAT_PAYMENT", "سداد ضريبة القيمة المضافة", ledger.VAT_OUTPUT, "OUT"),
    ("CAPITAL", "إيداع رأس مال / تمويل", "3000", "IN"),
    ("CASH_VARIANCE", "فرق جرد خزينة", ledger.CASH_VARIANCE, "BOTH"),
)


def treasury_categories() -> list[dict[str, str]]:
    return [
        {"code": code, "name_ar": name, "counter_account": acc, "direction": direction}
        for code, name, acc, direction in TREASURY_CATEGORIES
    ]


def _cash_account(method: str) -> str:
    return ledger.BANK if (method or "").upper() == "BANK" else ledger.CASH


def simple_movement(
    session: Session,
    *,
    direction: str,
    method: str = "CASH",
    amount: float,
    category: str,
    description: Optional[str] = None,
    reference: Optional[str] = None,
    entry_date: Optional[str] = None,
    username: str = "system",
) -> dict[str, Any]:
    """Post one receipt or one payment in a single step.

    ``direction`` is RECEIVE (money in) or PAY (money out). The cash/bank account is
    chosen by ``method`` and the opposite account by ``category`` — the two lines always
    balance because one of them is computed as the mirror of the other.
    """
    amt = money_utils.money(amount)
    if amt <= 0:
        raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
    dir_ = (direction or "").upper()
    if dir_ not in ("RECEIVE", "PAY"):
        raise ValueError("نوع الحركة يجب أن يكون استلام (RECEIVE) أو صرف (PAY)")
    cat = (category or "").upper()
    match = [c for c in TREASURY_CATEGORIES if c[0] == cat]
    if not match:
        raise ValueError("بند الحركة غير معروف")
    _, cat_name, counter, allowed = match[0]
    flow = "IN" if dir_ == "RECEIVE" else "OUT"
    if allowed != "BOTH" and allowed != flow:
        raise ValueError(
            f"«{cat_name}» لا يصح في هذا الاتجاه — {cat_name} تكون {'استلاماً (RECEIVE)' if allowed == 'IN' else 'صرفاً (PAY)'}"
        )

    cash = _cash_account(method)
    date = (entry_date or local_now().strftime("%Y-%m-%d"))[:10]
    label = f"{cat_name} — {description}" if description else cat_name
    if dir_ == "RECEIVE":
        lines = [(cash, amt, 0.0), (counter, 0.0, amt)]
        label = f"استلام نقدية: {label}"
    else:
        lines = [(counter, amt, 0.0), (cash, 0.0, amt)]
        label = f"صرف نقدية: {label}"

    entry = ledger.post_entry(
        session,
        entry_date=date,
        description=label,
        lines=lines,
        source_type="TREASURY_MANUAL",
        source_id=None,
        reference=reference or cat,
        username=username,
    )
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="TREASURY_MANUAL",
        entity_type="JournalEntry",
        entity_id=entry.entry_number if entry else None,
        new_value={"direction": dir_, "method": method, "amount": amt, "category": cat},
    )
    return {
        "ok": True,
        "entry_number": entry.entry_number if entry else None,
        "entry_id": entry.id if entry else None,
        "date": date,
        "direction": dir_,
        "method": "BANK" if cash == ledger.BANK else "CASH",
        "amount": amt,
        "category": cat,
        "category_ar": cat_name,
        "counter_account": counter,
        "description": label,
    }


def cash_position(session: Session) -> dict[str, Any]:
    """Cash at hand and at bank straight from the ledger — the figure the owner asks for."""

    def _balance(code: str) -> float:
        debit, credit = session.execute(
            select(
                func.coalesce(func.sum(JournalLine.debit), 0.0),
                func.coalesce(func.sum(JournalLine.credit), 0.0),
            ).where(JournalLine.account_code == code)
        ).one()
        return money_utils.money(float(debit) - float(credit))

    return {
        "cash_on_hand": _balance(ledger.CASH),
        "cash_at_bank": _balance(ledger.BANK),
        "total": money_utils.money(_balance(ledger.CASH) + _balance(ledger.BANK)),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M"),
    }


def monthly_reconciliation(
    session: Session,
    *,
    book_balance: float,
    statement_balance: float,
    month: Optional[str] = None,
    bank_account_id: Optional[int] = None,
    post_variance: bool = False,
    description: Optional[str] = None,
    username: str = "system",
) -> dict[str, Any]:
    """Compare the bank's closing figure with the book figure in one shot.

    The accountant types **one number** — what the statement says at month end. The
    difference against the ledger is returned with a plain-language explanation, and
    ``post_variance=True`` books it as bank charges/interest so the two figures agree and
    the difference stops being a mystery next month.
    """
    book = money_utils.money(book_balance)
    statement = money_utils.money(statement_balance)
    diff = money_utils.money(statement - book)
    if abs(diff) < 0.01:
        verdict = "الدفاتر تطابق كشف البنك — لا يوجد فرق"
    elif diff > 0:
        verdict = f"البنك أعلى من الدفاتر بـ {diff:,.2f} ج.م — عادةً إيداع لم يُسجَّل أو شيك لم يُصرَف"
    else:
        verdict = f"الدفاتر أعلى من البنك بـ {abs(diff):,.2f} ج.م — عادةً مصاريف بنكية أو شيك لم يُحصَّل"

    entry_number = None
    if post_variance and abs(diff) >= 0.01:
        # diff > 0 (bank higher) → add to the book: Dr bank / Cr cash-variance income side
        if diff > 0:
            lines = [(ledger.BANK, diff, 0.0), (ledger.CASH_VARIANCE, 0.0, diff)]
        else:
            lines = [(ledger.CASH_VARIANCE, abs(diff), 0.0), (ledger.BANK, 0.0, abs(diff))]
        entry = ledger.post_entry(
            session,
            entry_date=local_now().strftime("%Y-%m-%d"),
            description=description or f"تسوية بنكية {month or ''} — {verdict}",
            lines=lines,
            source_type="BANK_RECONCILIATION",
            source_id=bank_account_id,
            reference=month or "BANK-RECON",
            username=username,
        )
        session.flush()
        entry_number = entry.entry_number if entry else None
        log_audit(
            session,
            username=username,
            user_role="",
            action="BANK_RECONCILE_MONTHLY",
            entity_type="BankAccount",
            entity_id=bank_account_id,
            new_value={"book": book, "statement": statement, "diff": diff, "entry": entry_number},
        )

    return {
        "month": month,
        "book_balance": book,
        "statement_balance": statement,
        "difference": diff,
        "verdict_ar": verdict,
        "matched": abs(diff) < 0.01,
        "adjustment_entry": entry_number,
        "posted": bool(entry_number),
    }
