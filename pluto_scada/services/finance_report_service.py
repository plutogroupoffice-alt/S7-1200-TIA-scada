"""Official finance statements: the VAT return working paper and the month-closing pack.

Both are built from the same documents the ledger was posted from, so the numbers on paper can
always be traced back to an invoice, a credit note or a goods receipt — never recomputed from a
different source.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada import __product__, __version__
from pluto_scada.services.branding import credit_css, credit_html
from pluto_scada.db.models import (
    FiscalPeriod,
    JournalEntry,
    RawMaterialReceipt,
    SalesInvoice,
    SalesReturn,
    SystemSetting,
)
from pluto_scada.services import money as money_utils
from pluto_scada.timeutil import local_now, local_today

VAT_OUTPUT_CODE = "2100"
VAT_INPUT_CODE = "1300"


def _factory(session: Session) -> dict[str, str]:
    rows = {r.key: r.value for r in session.scalars(select(SystemSetting)).all()}
    return {
        "name_ar": rows.get("factory_name_ar", ""),
        "name_en": rows.get("factory_name_en", ""),
        "tax_id": rows.get("factory_tax_id", ""),
        "phone": rows.get("factory_phone", ""),
        "address": rows.get("factory_address", ""),
        "currency": rows.get("currency_symbol", ""),
    }


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    last_day = date(year + (month == 12), 1 if month == 12 else month + 1, 1).toordinal() - date(
        year, month, 1
    ).toordinal()
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}"


def vat_report(session: Session, date_from: Optional[str] = None, date_to: Optional[str] = None) -> dict[str, Any]:
    """Output VAT on sales and credit notes vs input VAT on purchases, in one printable sheet."""
    today = date.fromisoformat(local_today())
    date_from = date_from or f"{today.year:04d}-{today.month:02d}-01"
    date_to = date_to or local_today()

    invoices = session.scalars(
        select(SalesInvoice).where(
            SalesInvoice.invoice_date >= date_from,
            SalesInvoice.invoice_date <= date_to,
            SalesInvoice.status != "CANCELLED",
        ).order_by(SalesInvoice.invoice_date, SalesInvoice.id)
    ).all()
    returns = session.scalars(
        select(SalesReturn).where(
            SalesReturn.return_date >= date_from,
            SalesReturn.return_date <= date_to,
            SalesReturn.status != "CANCELLED",
        ).order_by(SalesReturn.return_date, SalesReturn.id)
    ).all()
    receipts = session.scalars(
        select(RawMaterialReceipt).where(
            func.date(RawMaterialReceipt.received_at) >= date_from,
            func.date(RawMaterialReceipt.received_at) <= date_to,
            RawMaterialReceipt.status != "REVERSED",
        ).order_by(RawMaterialReceipt.received_at)
    ).all()

    sales_net = money_utils.total(i.subtotal - i.discount for i in invoices)
    sales_vat = money_utils.total(i.tax_amount or 0.0 for i in invoices)
    sales_gross = money_utils.total(i.total for i in invoices)

    returns_gross = money_utils.total(r.total_amount for r in returns)
    invoice_rate = {i.id: float(i.tax_rate or 0.0) for i in invoices}
    returns_net = money_utils.ZERO
    returns_vat = money_utils.ZERO
    for r in returns:
        rate = invoice_rate.get(r.invoice_id or -1, 0.0)
        net, tax = money_utils.vat_split(r.total_amount, rate)
        returns_net += money_utils.dec(net)
        returns_vat += money_utils.dec(tax)
    returns_net = float(returns_net)
    returns_vat = float(returns_vat)

    purchases_net = money_utils.total(r.total_value for r in receipts)
    # Goods receipts carry no VAT column yet; input VAT is read from the ledger so a future
    # purchase-tax field flows into this report without touching it.
    input_rows = session.scalars(
        select(_Line)
        .join(JournalEntry, JournalEntry.id == _Line.entry_id)
        .where(
            _Line.account_code == VAT_INPUT_CODE,
            JournalEntry.entry_date >= date_from,
            JournalEntry.entry_date <= date_to,
        )
    ).all()
    purchases_vat = abs(money_utils.total(line.debit - line.credit for line in input_rows))

    output_vat = money_utils.sub(sales_vat, returns_vat)
    net_due = money_utils.sub(output_vat, purchases_vat)

    return {
        "date_from": date_from,
        "date_to": date_to,
        "factory": _factory(session),
        "sales": {
            "count": len(invoices),
            "net": sales_net,
            "vat": sales_vat,
            "gross": sales_gross,
        },
        "returns": {
            "count": len(returns),
            "gross": returns_gross,
            "net": returns_net,
            "vat": returns_vat,
        },
        "purchases": {
            "count": len(receipts),
            "net": purchases_net,
            "vat": purchases_vat,
        },
        "output_vat": output_vat,
        "input_vat": purchases_vat,
        "net_payable": net_due,
        "position_ar": "مستحق للمصلحة" if net_due >= 0 else "رصيد دائن لصالح المنشأة",
        "invoices": [
            {
                "number": i.invoice_number,
                "date": i.invoice_date,
                "customer": i.customer.name if i.customer else "",
                "net": money_utils.sub(i.subtotal, i.discount),
                "rate": float(i.tax_rate or 0.0),
                "vat": money_utils.money(i.tax_amount or 0.0),
                "total": money_utils.money(i.total),
            }
            for i in invoices
        ],
        "credit_notes": [
            {
                "number": r.return_number,
                "date": r.return_date,
                "customer": r.customer.name if r.customer else "",
                "net": returns_net,
                "vat": returns_vat,
                "total": money_utils.money(r.total_amount),
            }
            for r in returns
        ],
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _expenses_breakdown(session: Session, date_from: str, date_to: str) -> list[dict[str, Any]]:
    """بنود المصروفات في الشهر — تُقرأ من مستندات المصروفات وحركات قطع الغيار."""
    from pluto_scada.services import expense_service

    try:
        summary = expense_service.expense_summary(
            session, date_from=date_from, date_to=date_to, reconcile=False
        )
    except Exception:  # لا يجوز أن يفشل تقفيل الشهر بسبب بند تفصيلي
        return []
    return [
        {
            "name_ar": r["name_ar"],
            "account_code": r["account_code"],
            "total": r["total"],
            "share_pct": r["share_pct"],
        }
        for r in summary["by_category"]
    ]


def closing_report(session: Session, year: int, month: int) -> dict[str, Any]:
    """One printable sheet that proves a month is ready to be closed."""
    from pluto_scada.services import ledger_service as ledger
    from pluto_scada.services import period_service

    date_from, date_to = _month_bounds(year, month)
    tb = ledger.trial_balance(session, date_from=date_from, date_to=date_to)
    pl = ledger.profit_and_loss(session, date_from=date_from, date_to=date_to)
    balances = {r["account_code"]: r["balance"] for r in tb["rows"]}
    period = session.scalar(
        select(FiscalPeriod).where(FiscalPeriod.year == year, FiscalPeriod.month == month)
    )
    entries = session.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.entry_date >= date_from, JournalEntry.entry_date <= date_to
        )
    ) or 0
    invoices = session.scalar(
        select(func.count(SalesInvoice.id)).where(
            SalesInvoice.invoice_date >= date_from,
            SalesInvoice.invoice_date <= date_to,
            SalesInvoice.status != "CANCELLED",
        )
    ) or 0

    return {
        "period": f"{year}-{month:02d}",
        "date_from": date_from,
        "date_to": date_to,
        "status": period.status if period else "OPEN",
        "closed_by": period.closed_by if period else None,
        "closed_at": period.closed_at.strftime("%Y-%m-%d %H:%M:%S") if period and period.closed_at else None,
        "factory": _factory(session),
        "balanced": tb["balanced"],
        "total_debit": tb["total_debit"],
        "total_credit": tb["total_credit"],
        "journal_entries": int(entries),
        "invoices": int(invoices),
        "revenue": pl["revenue"],
        "expenses": pl["expenses"],
        "net_profit": pl["net_profit"],
        # تفصيل المصروفات كما في شاشة المصروفات (رواتب · صيانة خارجية · قطع غيار …)
        "expenses_breakdown": _expenses_breakdown(session, date_from, date_to),
        "spare_parts_inventory": money_utils.money(balances.get("1215", 0.0)),
        "ar_balance": money_utils.money(abs(balances.get("1100", 0.0))),
        "ap_balance": money_utils.money(abs(balances.get("2000", 0.0))),
        "cash_balance": money_utils.money(balances.get("1000", 0.0) + balances.get("1010", 0.0)),
        "raw_inventory": money_utils.money(balances.get("1200", 0.0)),
        "finished_inventory": money_utils.money(balances.get("1210", 0.0)),
        "vat_output": money_utils.money(abs(balances.get(VAT_OUTPUT_CODE, 0.0))),
        "vat_input": money_utils.money(balances.get(VAT_INPUT_CODE, 0.0)),
        "trial_balance": tb["rows"],
        "periods": period_service.list_periods(session, 6),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def render_finance_html(title: str, subtitle: str, sections: list[dict[str, Any]], factory: dict[str, str]) -> str:
    """A4, right-to-left, print-ready sheet for the VAT return and the closing report."""
    # الترويسة تُبنى من إعدادات المصنع فقط: لا نكتب أي بيانات من عندنا.
    # ما يكتبه صاحب المصنع في «إعدادات النظام → بيانات المصنع» هو ما يُطبع حرفياً.
    name_ar = (factory.get("name_ar") or "").strip() or "المصنع"
    name_en = (factory.get("name_en") or "").strip()
    contact_bits = [b for b in ((factory.get("address") or "").strip(), (factory.get("phone") or "").strip()) if b]
    contact = " · ".join(contact_bits)
    if (factory.get("tax_id") or "").strip():
        contact = f"{contact} · الرقم الضريبي: {factory['tax_id'].strip()}" if contact else f"الرقم الضريبي: {factory['tax_id'].strip()}"

    head = f"""
    <header class="doc-head">
      <div class="brand">
          <div>
          <h1>{name_ar}</h1>
          {f'<p>{name_en}</p>' if name_en else ''}
          {f'<p class="muted">{contact}</p>' if contact else ''}
        </div>
      </div>
      <div class="doc-title">
        <h2>{title}</h2>
        <p>{subtitle}</p>
      </div>
    </header>
    """

    body_parts: list[str] = []
    for sec in sections:
        rows_html = ""
        if sec.get("kind") == "table":
            head_cells = "".join(f"<th>{h}</th>" for h in sec["columns"])
            body_rows = ""
            for row in sec["rows"]:
                cells = "".join(f"<td class='{'num' if isinstance(v, (int, float)) else ''}'>{_fmt(v)}</td>" for v in row)
                body_rows += f"<tr>{cells}</tr>"
            if not sec["rows"]:
                body_rows = f"<tr><td colspan='{len(sec['columns'])}' class='empty'>لا توجد حركات في هذه الفترة</td></tr>"
            rows_html = f"<table><thead><tr>{head_cells}</tr></thead><tbody>{body_rows}</tbody></table>"
        elif sec.get("kind") == "kv":
            items = "".join(
                f"<div class='kv'><span>{k}</span><strong class='{'num' if isinstance(v, (int, float)) else ''}'>{_fmt(v)}</strong></div>"
                for k, v in sec["items"]
            )
            rows_html = f"<div class='kv-grid'>{items}</div>"
        body_parts.append(f"<section><h3>{sec['title']}</h3>{rows_html}</section>")

    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8" />
<title>{title}</title>
<style>
  @page {{ size: A4; margin: 0; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: "Cairo", "Arial", sans-serif; color: #0B131D; margin: 0; padding: 14mm 14mm 22mm; background: #fff; --credit-inset: 14mm; }}
  .doc-head {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 3px solid #F59E0B; padding-bottom: 10px; margin-bottom: 14px; }}
  .brand {{ display: flex; gap: 12px; align-items: center; }}
  .logo {{ width: 62px; height: 62px; object-fit: contain; }}

  h1 {{ font-size: 16px; margin: 0 0 2px; }}
  h2 {{ font-size: 18px; margin: 0 0 4px; color: #0F172A; }}
  h3 {{ font-size: 13px; margin: 16px 0 6px; padding-bottom: 4px; border-bottom: 1px solid #CBD5E1; }}
  p {{ margin: 0; font-size: 11px; }}
  .muted {{ color: #64748B; }}
  .doc-title {{ text-align: left; }}
  .kv-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }}
  .kv {{ display: flex; justify-content: space-between; gap: 8px; border: 1px solid #E2E8F0; border-radius: 6px; padding: 6px 8px; font-size: 11px; }}
  .kv span {{ color: #64748B; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
  th {{ background: #032E47; color: #fff; padding: 6px; text-align: right; font-weight: 700; }}
  td {{ border-bottom: 1px solid #E2E8F0; padding: 5px 6px; }}
  .num {{ text-align: left; font-family: "JetBrains Mono", monospace; font-variant-numeric: tabular-nums; }}
  .empty {{ text-align: center; color: #94A3B8; padding: 12px; }}
  footer {{ margin-top: 18px; border-top: 1px solid #E2E8F0; padding-top: 6px; font-size: 9.5px; color: #94A3B8; display: flex; justify-content: space-between; }}
{credit_css()}
</style>
</head>
<body>
{head}
{''.join(body_parts)}
<footer>
  <span>{__product__} · PLUTO GROUP · v{__version__}</span>
  <span>{local_now().strftime('%Y-%m-%d %H:%M')} · {local_today()}</span>
</footer>
{credit_html("ar")}
</body>
</html>"""


def _fmt(value: Any) -> str:
    # 2.10.16 — كل مستند يُبنى عبر هذه الدالة كان يطبع كائن التاريخ كما هو:
    # «2026-12-01 00:00:00» و«2026-12-02 09:00:00». على ورقة تُسلَّم لعميل أو
    # توقّعها محاسبة، الوقتُ دائماً صفرٌ مضلِّل ويوحي بدقة غير موجودة، والثواني
    # تزيح الخانة في الجدول. التاريخ يُطبع تاريخاً؛ والوقت يُطبع وقتاً إن كان
    # المقصود لحظةً فعلية (ساعة إنتاج) فيُبقى مع تاريخه.
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return "" if value is None else str(value)


# Imported last to avoid a circular import at module load (JournalLine lives with the models)
from pluto_scada.db.models import JournalLine as _Line  # noqa: E402
