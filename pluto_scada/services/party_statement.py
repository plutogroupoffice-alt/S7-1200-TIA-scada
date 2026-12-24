"""مُنشئ كشف حساب الطرف — كل ما يُطبع يختاره المستخدم بنفسه.

الفكرة: بطاقة الطرف فيها أزرار طباعة جاهزة، لكن المدير/المحاسب يحتاج تحكّماً كاملاً:
أي فترة، أي أقسام، أي ترتيب، تجميع شهري، رصيد افتتاحي، إخفاء الأصفار، نوع الحركة،
ملاحظات، توقيعات، وختم. هذا الملف يحوّل تلك الاختيارات إلى ورقة A4 عربية احترافية.

كل الأرقام تأتي من `party_service` (المصدر الوحيد لرصيد الطرف) — فلا يخرج ورق يخالف
الشاشة، وكل خيار هنا يغيّر **العرض** فقط لا الحساب.
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from pluto_scada import __product__, __version__
from pluto_scada.services.branding import credit_css, credit_html
from pluto_scada.services import party_service
from pluto_scada.timeutil import local_now

# --------------------------------------------------------------------------- #
# أقسام الكشف — أسماؤها في الواجهة وفي الورق من مكان واحد
# --------------------------------------------------------------------------- #
CUSTOMER_SECTIONS: dict[str, str] = {
    "summary": "ملخّص الرصيد",
    "period": "حركة الفترة (افتتاحي · مدين · دائن · إقفال)",
    "aging": "أعمار المديونية",
    "ledger": "كشف الحساب الجاري",
    "sales_invoices": "فواتير المبيعات",
    "sales_returns": "مرتجعات المبيعات",
    "toll_invoices": "فواتير التصنيع لدى الغير",
    "toll_collections": "تحصيلات التصنيع",
    "toll_orders": "أوامر التصنيع لدى الغير",
    "materials": "أرصدة خامات العميل (أمانة)",
    "materials_consumption": "استهلاك أوامر تصنيع العميل (يشمل تغطية المصنع)",
    "finished_goods": "منتج تام بأمانة العميل (لم يُسلَّم)",
}

SUPPLIER_SECTIONS: dict[str, str] = {
    "summary": "ملخّص الرصيد",
    "period": "حركة الفترة (افتتاحي · مدين · دائن · إقفال)",
    "aging": "أعمار المستحق",
    "ledger": "كشف الحساب الجاري",
    "receipts": "أذون استلام الخامات",
    "payments": "دفعات المورد",
    "supplier_invoices": "فواتير المورد (مطابقة)",
}

DEFAULT_SECTIONS_CUSTOMER = [
    "summary",
    "period",
    "aging",
    "ledger",
    "sales_invoices",
    "sales_returns",
    "toll_invoices",
    "materials",
    "materials_consumption",
    "finished_goods",
]
DEFAULT_SECTIONS_SUPPLIER = [
    "summary",
    "period",
    "aging",
    "ledger",
    "receipts",
    "payments",
]

AGING_AR = {
    "not_due": "لم يحلّ",
    "0-30": "0–30 يوم",
    "31-60": "31–60 يوم",
    "61-90": "61–90 يوم",
    "90+": "أكثر من 90 يوم",
}

STATUS_AR = {
    "PAID": "مسددة",
    "PARTIAL": "مسددة جزئياً",
    "CREDIT": "آجلة",
    "CANCELLED": "ملغاة",
    "APPROVED": "معتمد",
    "PENDING": "معلّق",
    "REJECTED": "مرفوض",
    "UNMATCHED": "غير مطابقة",
    "MATCHED": "مطابقة",
    "PRICE_VARIANCE": "فرق سعر",
    "QTY_VARIANCE": "فرق كمية",
    "OVER_RECEIPT": "زيادة استلام",
    "NO_ORDER": "بلا أمر شراء",
    "RELEASED": "مُفرج عنه",
    "IN_PROGRESS": "قيد التنفيذ",
    "COMPLETED": "مكتمل",
    "DRAFT": "مسودة",
    "RECORDED": "مسجّل",
}

MATCH_AR = {
    "CASH": "نقدي",
    "BANK": "تحويل بنكي",
    "CHEQUE": "شيك",
}

KIND_AR = {
    "SALES_INVOICE": "فاتورة مبيعات",
    "SALES_PAYMENT": "تحصيل",
    "SALES_RETURN": "مرتجع",
    "TOLL_INVOICE": "فاتورة تصنيع",
    "TOLL_PAYMENT": "تحصيل تصنيع",
    "PURCHASE_RECEIPT": "استلام خامة",
    "SUPPLIER_PAYMENT": "دفعة",
}

COMPANY_FALLBACK = "المصنع"  # اسم المطوّر لا يدخل أي ترويسة


def section_catalog(kind: str) -> list[dict[str, str]]:
    """قائمة الأقسام المتاحة للواجهة (لكل نوع طرف) مع الاسم العربي."""
    catalog = CUSTOMER_SECTIONS if kind == "customer" else SUPPLIER_SECTIONS
    return [{"key": k, "label": v} for k, v in catalog.items()]


def default_sections(kind: str) -> list[str]:
    return list(DEFAULT_SECTIONS_CUSTOMER if kind == "customer" else DEFAULT_SECTIONS_SUPPLIER)


# --------------------------------------------------------------------------- #
# أدوات تنسيق
# --------------------------------------------------------------------------- #
def _num(value: Any, decimals: int = 2) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value):,.{decimals}f}"
    except (TypeError, ValueError):
        return str(value)


def _kg(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value):,.3f}"
    except (TypeError, ValueError):
        return str(value)


def _ar(raw: Any) -> str:
    if raw is None:
        return "—"
    text = str(raw)
    return STATUS_AR.get(text) or MATCH_AR.get(text) or KIND_AR.get(text) or text


def _esc(text: Any) -> str:
    """تهريب HTML — الأسماء والملاحظات يكتبها المستخدم، لا تُحقن كوسوم."""
    if text is None:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _factory(session: Session) -> dict[str, str]:
    from sqlalchemy import select

    from pluto_scada.db.models import SystemSetting

    rows = {r.key: r.value for r in session.scalars(select(SystemSetting)).all()}
    return {
        "name_ar": rows.get("factory_name_ar", "") or "",
        "name_en": rows.get("factory_name_en", "") or "",
        "tax_id": rows.get("factory_tax_id", "") or "",
        "phone": rows.get("factory_phone", "") or "",
        "address": rows.get("factory_address", "") or "",
        "currency": rows.get("currency_symbol", "") or "",
    }


def _in_range(day: Optional[str], date_from: Optional[str], date_to: Optional[str]) -> bool:
    if not day:
        return False
    if date_from and day < date_from:
        return False
    if date_to and day > date_to:
        return False
    return True


# --------------------------------------------------------------------------- #
# 2.9.5 — استهلاك خامات العميل في فترة، من سجل الباتشات الفعلي
# --------------------------------------------------------------------------- #
def _consumption_rows(
    session: Session,
    customer_id: Optional[int],
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    material_ids: Optional[list[int]] = None,
) -> list[dict[str, Any]]:
    """كل مسحوبات خامة العميل (customer_material_issues) في الفترة — صفاً صفاً.

    المصدر هو **سجل الإنتاج الفعلي** (مسحوبات الخامة لكل باتش)، لا حساب تقديري:
    الكمية «المستهلكة فعلياً» هي qty_actual_kg المسجَّلة لحظة الإنتاج، وبجانبها
    المطلوب النظري للفرق، ورقم أمر التصنيع والباتش والتاريخ.
    """
    from sqlalchemy import select, func

    from pluto_scada.db.models import (
        CustomerMaterial,
        CustomerMaterialIssue,
        Material,
        TollWorkOrder,
    )

    stmt = (
        select(CustomerMaterialIssue, CustomerMaterial, Material, TollWorkOrder)
        .join(CustomerMaterial, CustomerMaterial.id == CustomerMaterialIssue.customer_material_id)
        .outerjoin(Material, Material.id == CustomerMaterial.material_id)
        .outerjoin(TollWorkOrder, TollWorkOrder.id == CustomerMaterialIssue.toll_work_order_id)
        .order_by(CustomerMaterialIssue.issued_at.asc(), CustomerMaterialIssue.id.asc())
    )
    if customer_id is not None:
        stmt = stmt.where(CustomerMaterial.customer_id == customer_id)
    if date_from:
        stmt = stmt.where(func.date(CustomerMaterialIssue.issued_at) >= date_from)
    if date_to:
        stmt = stmt.where(func.date(CustomerMaterialIssue.issued_at) <= date_to)
    if material_ids:
        stmt = stmt.where(CustomerMaterial.material_id.in_(list(material_ids)))

    rows: list[dict[str, Any]] = []
    for issue, cm, mat, wo in session.execute(stmt).all():
        day = str(issue.issued_at or "")[:10]
        rows.append(
            {
                "customer_id": cm.customer_id,
                "date": day,
                "batch_ref": issue.batch_ref or "",
                "order_number": getattr(wo, "order_number", "") or "",
                "material_id": cm.material_id,
                "material_code": (getattr(mat, "code", "") or cm.code or ""),
                "material_name": (getattr(mat, "name", "") or cm.name or ""),
                "unit": (getattr(mat, "unit", "") or cm.unit or "KG"),
                "planned_kg": float(issue.qty_theoretical_kg or 0),
                "actual_kg": float(issue.qty_actual_kg or 0),
            }
        )
    return rows


def _consumption_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """تجميع لكل خامة: كم استُهلك فعلياً، وكم كان مطلوباً، وعدد الباتشات."""
    buckets: dict[int, dict[str, Any]] = {}
    for r in rows:
        b = buckets.setdefault(
            r["material_id"],
            {
                "material_id": r["material_id"],
                "material_code": r["material_code"],
                "material_name": r["material_name"],
                "unit": r["unit"],
                "planned_kg": 0.0,
                "actual_kg": 0.0,
                "batches": set(),
            },
        )
        b["planned_kg"] += r["planned_kg"]
        b["actual_kg"] += r["actual_kg"]
        if r["batch_ref"]:
            b["batches"].add(r["batch_ref"])
    out = []
    for b in buckets.values():
        b = dict(b)
        b["batch_count"] = len(b.pop("batches"))
        b["variance_kg"] = round(b["actual_kg"] - b["planned_kg"], 3)
        out.append(b)
    out.sort(key=lambda x: (-x["actual_kg"], x["material_name"]))
    return out


def material_withdrawals(session, customer_id, material_id, date_from, date_to):
    """Same issues and per-material aggregation as the printed statement; count a batch once."""
    from sqlalchemy import select
    from pluto_scada.db.models import Customer

    issues = _consumption_rows(session, customer_id, date_from, date_to, [material_id] if material_id else None)
    by_customer = {}
    for row in issues:
        by_customer.setdefault(row["customer_id"], []).append(row)
    names = dict(session.execute(select(Customer.id, Customer.name).where(Customer.id.in_(by_customer))).all())
    rows = []
    for cid, entries in by_customer.items():
        for mat in _consumption_summary(entries):
            rows.append({**mat, "customer_id": cid, "customer_name": names[cid], "batches": mat["batch_count"],
                         "row_key": f"{cid}:{mat['material_code']}"})
    rows.sort(key=lambda r: (-r["actual_kg"], r["customer_name"]))
    totals = {key: round(sum(r[key] for r in issues), 3) for key in ("planned_kg", "actual_kg")}
    totals["variance_kg"] = round(totals["actual_kg"] - totals["planned_kg"], 3)
    totals["batches"] = len({(r["customer_id"], r["batch_ref"]) for r in issues if r["batch_ref"]})
    return {"rows": rows, "count": len(rows), "totals": totals}


def customer_material_options(
    session: Session,
    customer_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> list[dict[str, Any]]:
    """الخامات التي لها استهلاك فعلي للعميل في الفترة (لمربّعات الاختيار في الواجهة)."""
    return _consumption_summary(_consumption_rows(session, customer_id, date_from, date_to))


# --------------------------------------------------------------------------- #
# بناء الكشف
# --------------------------------------------------------------------------- #
def build_statement_html(session: Session, kind: str, party_id: int, spec: dict[str, Any]) -> str:
    """توليد ورقة كشف الحساب A4 حسب اختيارات المستخدم (spec)."""
    is_customer = kind == "customer"
    acc = (
        party_service.customer_account(session, party_id)
        if is_customer
        else party_service.supplier_account(session, party_id)
    )

    date_from = (spec.get("date_from") or "").strip() or None
    date_to = (spec.get("date_to") or "").strip() or None
    raw_decimals = spec.get("decimals", 2)
    decimals = 2 if raw_decimals is None else int(raw_decimals)
    decimals = 0 if decimals < 0 else (4 if decimals > 4 else decimals)
    currency = _esc(spec.get("currency") or _factory(session).get("currency") or "ج.م")
    currency = currency or "ج.م"

    sections = spec.get("sections")
    available = [s["key"] for s in section_catalog(kind)]
    if not sections:
        sections = default_sections(kind)
    sections = [s for s in sections if s in available]

    sort_desc = (spec.get("sort") or "asc") == "desc"
    group_by = spec.get("group_by") or ""
    hide_zero = bool(spec.get("hide_zero"))
    show_opening = bool(spec.get("show_opening", True))
    show_running = bool(spec.get("show_running", True))
    show_details = bool(spec.get("show_details", True))
    show_signatures = bool(spec.get("show_signatures", True))
    watermark = bool(spec.get("watermark"))
    compact = bool(spec.get("compact"))
    party = acc["party"]
    totals = acc["totals"]

    # ---- الحركة: كامل السجل ثم فلترة الفترة (الرصيد الافتتاحي يحتاج ما قبل الفترة) ----
    ledger: list[dict[str, Any]] = list(acc["ledger"])

    def delta(row: dict[str, Any]) -> float:
        return float(row.get("debit") or 0.0) - float(row.get("credit") or 0.0) if is_customer else float(
            row.get("credit") or 0.0
        ) - float(row.get("debit") or 0.0)

    opening = 0.0
    if date_from or date_to:
        opening = round(sum(delta(r) for r in ledger if date_from and (r.get("date") or "") < date_from), 2)
    rows = [r for r in ledger if _in_range(r.get("date"), date_from, date_to)]
    if hide_zero:
        rows = [r for r in rows if abs(float(r.get("debit") or 0)) > 0.005 or abs(float(r.get("credit") or 0)) > 0.005]

    # الرصيد الجاري يُحسب على الترتيب الزمني دائماً، ثم يُعكس العرض فقط عند الطلب
    computed: list[dict[str, Any]] = []
    running = opening
    for row in rows:
        d = delta(row)
        running = round(running + d, 2)
        item = dict(row)
        item["_balance"] = running
        item["_delta"] = d
        computed.append(item)

    period_debit = round(sum(float(r.get("debit") or 0) for r in computed), 2)
    period_credit = round(sum(float(r.get("credit") or 0) for r in computed), 2)
    closing = round(opening + sum(r["_delta"] for r in computed), 2)

    shown = list(reversed(computed)) if sort_desc else computed

    # ---- الترويسة ----
    factory = _factory(session)
    factory_name = _esc(factory.get("name_ar") or COMPANY_FALLBACK)
    factory_en = _esc(factory.get("name_en") or "")
    contact_bits = [b for b in (factory.get("address"), factory.get("phone")) if b]
    contact = " · ".join(contact_bits)
    if factory.get("tax_id"):
        contact = f"{contact} · الرقم الضريبي: {factory['tax_id']}" if contact else f"الرقم الضريبي: {factory['tax_id']}"

    title = _esc(spec.get("title") or ("كشف حساب عميل" if is_customer else "كشف حساب مورد"))
    period_text = f"من {date_from or 'البداية'} إلى {date_to or 'الآن'}"
    if not date_from and not date_to:
        period_text = "كل الحركات (من البداية حتى الآن)"

    filters: list[str] = [period_text]
    if hide_zero:
        filters.append("بدون الحركات الصفرية")
    if group_by == "month":
        filters.append("تجميع شهري")
    if sort_desc:
        filters.append("الأحدث أولاً")

    party_meta = [
        ("الكود", party.get("code") or "—"),
        ("الهاتف", party.get("phone") or "—"),
        ("مسؤول التواصل", party.get("contact_person") or "—"),
        ("الرقم الضريبي", party.get("tax_info") or "—"),
        ("العنوان", party.get("address") or "—"),
    ]
    if is_customer:
        party_meta.append(("نوع التعامل", party.get("customer_type") or "RETAIL"))

    head = f"""
    <header class="doc-head">
      <div class="brand">
        <div class="brand-text">
          <h1>{factory_name}</h1>
          {f'<p class="en">{factory_en}</p>' if factory_en else ''}
          {f'<p class="muted">{_esc(contact)}</p>' if contact else ''}
        </div>
      </div>
      <div class="doc-title">
        <h2>{title}</h2>
        <p class="party-name">{_esc(party.get('name'))}</p>
        <p class="muted">{_esc(party.get('code'))} · {period_text}</p>
      </div>
    </header>
    """

    meta_html = "".join(
        f"<div class='meta'><span>{_esc(k)}</span><strong>{_esc(v)}</strong></div>" for k, v in party_meta
    )

    # ---- الملخّص ----
    summary_items = (
        [
            ("إجمالي المفوتر (مبيعات + تصنيع)", _num(totals.get("sales_invoiced", 0) + totals.get("toll_invoiced", 0), decimals)),
            ("إجمالي المحصّل", _num(totals.get("sales_collected", 0) + totals.get("toll_collected", 0), decimals)),
            ("المرتجعات", _num(totals.get("sales_returns", 0), decimals)),
            ("الرصيد المستحق", _num(totals.get("outstanding", 0), decimals)),
            ("حد الائتمان", _num(totals.get("credit_limit", 0), decimals)),
            ("المتاح من الحد", _num(totals.get("credit_available"), decimals) if totals.get("credit_available") is not None else "بلا حد"),
            ("رصيد خاماته (أمانة) كجم", _kg(totals.get("materials_balance_kg", 0))),
            ("منتجه التام لدينا (أمانة) كجم", _kg(totals.get("finished_goods_kg", 0))),
        ]
        if is_customer
        else [
            ("قيمة الاستلامات المعتمدة", _num(totals.get("received_total", 0), decimals)),
            ("إجمالي المدفوع", _num(totals.get("paid_total", 0), decimals)),
            ("المستحق للمورد", _num(totals.get("outstanding", 0), decimals)),
            ("فواتير المورد (مطابقة)", _num(totals.get("invoices_total", 0), decimals)),
            ("عدد الاستلامات", str(totals.get("receipts_count", 0))),
            ("عدد الدفعات", str(totals.get("payments_count", 0))),
        ]
    )
    summary_html = "".join(
        f"<div class='card'><span>{_esc(k)}</span><strong>{_esc(v)}</strong></div>" for k, v in summary_items
    )

    # ---- الفترة ----
    period_html = f"""
    <div class="period-grid">
      <div class="pcell"><span>رصيد افتتاحي</span><strong>{_num(opening, decimals)}</strong></div>
      <div class="pcell"><span>مدين الفترة</span><strong>{_num(period_debit, decimals)}</strong></div>
      <div class="pcell"><span>دائن الفترة</span><strong>{_num(period_credit, decimals)}</strong></div>
      <div class="pcell"><span>صافي الحركة</span><strong>{_num(period_debit - period_credit if is_customer else period_credit - period_debit, decimals)}</strong></div>
      <div class="pcell accent"><span>رصيد الإقفال</span><strong>{_num(closing, decimals)}</strong></div>
    </div>
    """

    # ---- أعمار المديونية ----
    aging = acc.get("aging") or {}
    aging_rows = "".join(
        f"<tr><td>{AGING_AR[k]}</td><td class='num'>{_num(aging.get(k, 0), decimals)}</td></tr>" for k in AGING_AR
    )
    aging_total = round(sum(float(aging.get(k, 0) or 0) for k in AGING_AR), 2)
    aging_html = f"""
    <table class="aging">
      <thead><tr><th>الشريحة الزمنية</th><th class="num">القيمة ({currency})</th></tr></thead>
      <tbody>{aging_rows}</tbody>
      <tfoot><tr><td>الإجمالي</td><td class="num">{_num(aging_total, decimals)}</td></tr></tfoot>
    </table>
    """

    # ---- كشف الحساب ----
    def ledger_rows_html() -> str:
        if not shown:
            return "<tr><td colspan='6' class='empty'>لا توجد حركات في هذه الفترة</td></tr>"
        out: list[str] = []
        if show_opening:
            out.append(
                f"<tr class='opening'><td>{date_from or '—'}</td><td>رصيد افتتاحي</td>"
                f"<td>—</td><td class='num'>—</td><td class='num'>—</td>"
                f"<td class='num'>{_num(opening, decimals)}</td></tr>"
            )
        current_month = ""
        for row in shown:
            month = (row.get("date") or "")[:7]
            if group_by == "month" and month and month != current_month and not sort_desc:
                current_month = month
                out.append(f"<tr class='month'><td colspan='6'>{month}</td></tr>")
            out.append(
                "<tr>"
                f"<td class='mono'>{_esc(row.get('date') or '—')}</td>"
                f"<td>{_esc(row.get('kind_ar') or _ar(row.get('kind')))}</td>"
                f"<td class='mono'>{_esc(row.get('reference') or '—')}</td>"
                f"<td class='num'>{_num(row.get('debit'), decimals)}</td>"
                f"<td class='num'>{_num(row.get('credit'), decimals)}</td>"
                + (f"<td class='num'>{_num(row.get('_balance'), decimals)}</td>" if show_running else "<td class='num'>—</td>")
                + "</tr>"
            )
            if show_details and row.get("description"):
                out.append(
                    f"<tr class='detail'><td colspan='6'>{_esc(row.get('description'))}</td></tr>"
                )
        return "".join(out)

    ledger_total_debit = round(sum(float(r.get("debit") or 0) for r in computed), 2)
    ledger_total_credit = round(sum(float(r.get("credit") or 0) for r in computed), 2)
    ledger_tfoot = (
        f"<tfoot><tr><td colspan='3'>إجمالي الفترة</td>"
        f"<td class='num'>{_num(ledger_total_debit, decimals)}</td>"
        f"<td class='num'>{_num(ledger_total_credit, decimals)}</td>"
        f"<td class='num'>{_num(closing, decimals)}</td></tr></tfoot>"
    )
    ledger_head = (
        "<tr><th>التاريخ</th><th>الحركة</th><th>المستند</th><th class='num'>مدين</th>"
        "<th class='num'>دائن</th><th class='num'>الرصيد</th></tr>"
    )
    ledger_html = (
        f"<table class='ledger'><thead>{ledger_head}</thead><tbody>{ledger_rows_html()}</tbody>{ledger_tfoot}</table>"
    )

    # ---- جداول المستندات ----
    docs = acc.get("documents") or {}
    # 2.10.16 — كان هنا ثابت `money_cols` لا يقرأه أحد (كل جدول يمرّر مجموعته
    # الصريحة)؛ حُذف كي لا يوهم بأنه يحكم تنسيق الأرقام.

    def doc_table(key: str, columns: list[tuple[str, str]], rows: list[dict[str, Any]], money: set[str]) -> str:
        if not rows:
            return ""
        head_cells = "".join(f"<th class='{'num' if f in money else ''}'>{_esc(label)}</th>" for f, label in columns)
        body = ""
        for row in rows:
            cells = []
            for field, _label in columns:
                raw = row.get(field)
                if field in money:
                    cells.append(f"<td class='num'>{_num(raw, decimals)}</td>")
                elif field in ("date", "number", "reference", "supplier_invoice", "reference_no"):
                    cells.append(f"<td class='mono'>{_esc(raw if raw is not None else '—')}</td>")
                elif field in ("status", "match_status", "method", "kind", "payment_terms"):
                    cells.append(f"<td>{_esc(_ar(raw))}</td>")
                elif field in ("qty_kg", "net_weight_kg", "required_kg", "produced_kg"):
                    cells.append(f"<td class='num'>{_kg(raw)}</td>")
                else:
                    cells.append(f"<td>{_esc(raw if raw is not None else '—')}</td>")
            body += f"<tr>{''.join(cells)}</tr>"
        # صف الإجمالي: العمود الأول عنوان، وكل عمود مالي يُجمع، والباقي فارغ
        has_money = any(f in money for f, _l in columns)
        tfoot = ""
        if has_money:
            foot_cells = []
            for idx, (field, _label) in enumerate(columns):
                if idx == 0:
                    foot_cells.append("<td>الإجمالي</td>")
                elif field in money:
                    foot_cells.append(f"<td class='num'>{_num(sum(float(r.get(field) or 0) for r in rows), decimals)}</td>")
                else:
                    foot_cells.append("<td></td>")
            tfoot = f"<tfoot><tr>{''.join(foot_cells)}</tr></tfoot>"
        return (
            f"<section><h3>{_esc(SECTION_LABELS.get(key, key))}</h3>"
            f"<table><thead><tr>{head_cells}</tr></thead><tbody>{body}</tbody>{tfoot}</table></section>"
        )

    SECTION_LABELS = CUSTOMER_SECTIONS if is_customer else SUPPLIER_SECTIONS

    sections_html: list[str] = []
    for key in sections:
        if key == "summary":
            sections_html.append(f"<section><h3>{_esc(SECTION_LABELS[key])}</h3><div class='cards'>{summary_html}</div></section>")
        elif key == "period":
            sections_html.append(f"<section><h3>{_esc(SECTION_LABELS[key])}</h3>{period_html}</section>")
        elif key == "aging":
            sections_html.append(f"<section><h3>{_esc(SECTION_LABELS[key])}</h3>{aging_html}</section>")
        elif key == "ledger":
            sections_html.append(f"<section><h3>{_esc(SECTION_LABELS[key])}</h3>{ledger_html}</section>")
        elif key == "sales_invoices":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "الفاتورة"),
                        ("date", "التاريخ"),
                        ("due_date", "الاستحقاق"),
                        ("total", "الإجمالي"),
                        ("paid", "المدفوع"),
                        ("status", "الحالة"),
                    ],
                    docs.get("sales_invoices", []),
                    {"total", "paid"},
                )
            )
        elif key == "sales_returns":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "المرتجع"),
                        ("date", "التاريخ"),
                        ("qty_kg", "الكمية (كجم)"),
                        ("total", "القيمة"),
                        ("reason", "السبب"),
                    ],
                    docs.get("sales_returns", []),
                    {"total"},
                )
            )
        elif key == "toll_invoices":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "الفاتورة"),
                        ("date", "التاريخ"),
                        ("kind", "النوع"),
                        ("total", "الإجمالي"),
                        ("paid", "المدفوع"),
                        ("status", "الحالة"),
                    ],
                    docs.get("toll_invoices", []),
                    {"total", "paid"},
                )
            )
        elif key == "toll_collections":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "السند"),
                        ("date", "التاريخ"),
                        ("amount", "المبلغ"),
                        ("allocated", "الموزَّع"),
                        ("method", "الطريقة"),
                    ],
                    docs.get("toll_collections", []),
                    {"amount", "allocated"},
                )
            )
        elif key == "toll_orders":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "الأمر"),
                        ("released_at", "التاريخ"),
                        ("required_kg", "مطلوب كجم"),
                        ("produced_kg", "منتج كجم"),
                        ("fee_per_kg", "أجرة/كجم"),
                        ("status", "الحالة"),
                    ],
                    docs.get("toll_orders", []),
                    {"fee_per_kg"},
                )
            )
        elif key == "materials":
            mats = acc.get("materials") or []
            rows_html = "".join(
                "<tr>"
                f"<td>{_esc(m.get('material') or m.get('name'))}</td>"
                f"<td class='mono'>{_esc(m.get('code'))}</td>"
                f"<td class='num'>{_kg(m.get('received_kg'))}</td>"
                f"<td class='num'>{_kg(m.get('used_kg'))}</td>"
                f"<td class='num'>{_kg(m.get('supplied_kg'))}</td>"
                f"<td class='num'>{_kg(m.get('balance_kg'))}</td>"
                "</tr>"
                for m in mats
            )
            if not rows_html:
                rows_html = "<tr><td colspan='6' class='empty'>لا توجد خامات أمانة مسجّلة</td></tr>"
            total_bal = sum(float(m.get("balance_kg") or 0) for m in mats)
            sections_html.append(
                f"<section><h3>{_esc(SECTION_LABELS[key])}</h3><table><thead><tr>"
                "<th>الخامة</th><th>الكود</th><th class='num'>المستلم كجم</th><th class='num'>المستهلك كجم</th>"
                "<th class='num'>مُورَّد من المصنع كجم</th><th class='num'>الرصيد كجم</th>"
                f"</tr></thead><tbody>{rows_html}</tbody>"
                f"<tfoot><tr><td colspan='5'>إجمالي الأمانة</td><td class='num'>{_kg(total_bal)}</td></tr></tfoot>"
                "</table></section>"
            )
        elif key == "materials_consumption":
            # 2.9.5 — أهم قسم في كشف «خامات العميل»: ماذا استُهلك فعلياً، في أي باتش، وبأي أمر
            mrel_ids = spec.get("material_ids") or None
            try:
                mrel_ids = [int(x) for x in mrel_ids] if mrel_ids else None
            except (TypeError, ValueError):
                mrel_ids = None
            m_from = spec.get("material_from") or date_from
            m_to = spec.get("material_to") or date_to
            mrows = _consumption_rows(session, party_id, m_from, m_to, mrel_ids) if is_customer else []
            msum = _consumption_summary(mrows)
            if not is_customer:
                sections_html.append(
                    f"<section><h3>{_esc(SECTION_LABELS[key])}</h3>"
                    "<div class='empty'>استهلاك الخامات يخصّ العميل (أمانة تُشغَّل له) — لا ينطبق على كشف المورد.</div></section>"
                )
            elif not msum:
                sections_html.append(
                    f"<section><h3>{_esc(SECTION_LABELS[key])}</h3>"
                    "<div class='empty'>لا استهلاك خامات مسجَّل لهذا العميل في الفترة المختارة"
                    + (" للخامات المحدَّدة" if mrel_ids else "")
                    + ".</div></section>"
                )
            else:
                total_actual = sum(m["actual_kg"] for m in msum)
                total_planned = sum(m["planned_kg"] for m in msum)
                sum_rows = "".join(
                    "<tr>"
                    f"<td>{_esc(m['material_name'])}</td>"
                    f"<td class='mono'>{_esc(m['material_code'])}</td>"
                    f"<td class='num'>{_kg(m['planned_kg'])}</td>"
                    f"<td class='num'><b>{_kg(m['actual_kg'])}</b></td>"
                    f"<td class='num'>{_kg(m['variance_kg'])}</td>"
                    f"<td class='num'>{m['batch_count']}</td>"
                    "</tr>"
                    for m in msum
                )
                period_note = f"من {_esc(m_from or 'البداية')} إلى {_esc(m_to or 'اليوم')}"
                detail_html = ""
                if spec.get("material_detail", True):
                    det_rows = "".join(
                        "<tr>"
                        f"<td>{_esc(r['date'])}</td>"
                        f"<td class='mono'>{_esc(r['order_number'])}</td>"
                        f"<td class='mono'>{_esc(r['batch_ref'])}</td>"
                        f"<td>{_esc(r['material_name'])}</td>"
                        f"<td class='num'>{_kg(r['planned_kg'])}</td>"
                        f"<td class='num'>{_kg(r['actual_kg'])}</td>"
                        "</tr>"
                        for r in mrows
                    )
                    detail_html = (
                        "<h4 style='margin:12px 0 4px;font-size:11px'>تفصيل المسحوبات لكل باتش</h4>"
                        "<table class='compact'><thead><tr>"
                        "<th>التاريخ</th><th>أمر التصنيع</th><th>الباتش</th><th>الخامة</th>"
                        "<th class='num'>المطلوب كجم</th><th class='num'>المستهلك فعلياً كجم</th>"
                        f"</tr></thead><tbody>{det_rows}</tbody></table>"
                    )
                sections_html.append(
                    f"<section><h3>{_esc(SECTION_LABELS[key])}</h3>"
                    f"<div class='hint'>{period_note} · المصدر: سجل الباتشات الفعلي المسلَّم للعميل</div>"
                    "<table><thead><tr>"
                    "<th>الخامة</th><th>الكود</th>"
                    "<th class='num'>المطلوب النظري كجم</th><th class='num'>المستهلك فعلياً كجم</th>"
                    "<th class='num'>الفرق كجم</th><th class='num'>باتشات</th>"
                    f"</tr></thead><tbody>{sum_rows}</tbody>"
                    f"<tfoot><tr><td colspan='2'>الإجمالي</td>"
                    f"<td class='num'>{_kg(total_planned)}</td>"
                    f"<td class='num'>{_kg(total_actual)}</td>"
                    f"<td class='num'>{_kg(round(total_actual - total_planned, 3))}</td>"
                    f"<td class='num'>{len({r['batch_ref'] for r in mrows if r['batch_ref']})}</td></tr></tfoot>"
                    f"</table>{detail_html}</section>"
                )
        elif key == "finished_goods":
            fg = acc.get("finished_goods") or []
            rows_html = "".join(
                "<tr>"
                f"<td>{_esc(f.get('order_number'))}</td>"
                f"<td>{_esc(f.get('product_name'))}</td>"
                f"<td>{_esc(f.get('produced_at'))}</td>"
                f"<td class='num'>{_kg(f.get('qty_produced_kg'))}</td>"
                f"<td class='num'>{_kg(f.get('qty_delivered_kg'))}</td>"
                f"<td class='num'>{_kg(f.get('qty_remaining_kg'))}</td>"
                f"<td>{_esc(f.get('owner_ar'))}</td>"
                "</tr>"
                for f in fg
            )
            if not rows_html:
                rows_html = "<tr><td colspan='7' class='empty'>لا يوجد منتج تام بأمانة العميل</td></tr>"
            total_fg = sum(float(f.get("qty_remaining_kg") or 0) for f in fg)
            sections_html.append(
                f"<section><h3>{_esc(SECTION_LABELS[key])}</h3><table><thead><tr>"
                "<th>الأمر</th><th>المنتج</th><th>تاريخ الإنتاج</th><th class='num'>منتج كجم</th>"
                "<th class='num'>مُسلَّم كجم</th><th class='num'>المتبقي كجم</th><th>المالك</th>"
                f"</tr></thead><tbody>{rows_html}</tbody>"
                f"<tfoot><tr><td colspan='5'>إجمالي المنتج التام بأمانة العميل</td>"
                f"<td class='num'>{_kg(total_fg)}</td><td></td></tr></tfoot>"
                "</table></section>"
            )
        elif key == "receipts":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "الإذن"),
                        ("date", "التاريخ"),
                        ("net_weight_kg", "الصافي كجم"),
                        ("total_value", "القيمة"),
                        ("supplier_invoice", "فاتورة المورد"),
                    ],
                    docs.get("receipts", []),
                    {"total_value"},
                )
            )
        elif key == "payments":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "الدفعة"),
                        ("date", "التاريخ"),
                        ("amount", "المبلغ"),
                        ("method", "الطريقة"),
                        ("reference", "المرجع"),
                    ],
                    docs.get("payments", []),
                    {"amount"},
                )
            )
        elif key == "supplier_invoices":
            sections_html.append(
                doc_table(
                    key,
                    [
                        ("number", "الفاتورة"),
                        ("date", "التاريخ"),
                        ("total", "الإجمالي"),
                        ("match_status", "المطابقة"),
                        ("status", "الحالة"),
                    ],
                    docs.get("supplier_invoices", []),
                    {"total"},
                )
            )

    # ---- الملاحظات والتوقيعات ----
    notes = _esc(spec.get("notes") or "").strip()
    notes_html = f"<section class='notes'><h3>ملاحظات</h3><p>{notes.replace(chr(10), '<br/>')}</p></section>" if notes else ""

    signature_labels = spec.get("signatures") or ["المحاسب", "المراجع", "المدير المالي"]
    sig_html = ""
    if show_signatures:
        cells = "".join(
            f"<div class='sig'><span>{_esc(label)}</span><div class='line'></div></div>" for label in signature_labels[:4]
        )
        sig_html = f"<div class='signatures'>{cells}</div>"

    stamp = _esc(spec.get("stamp") or "")
    stamp_html = f"<div class='stamp'>{stamp}</div>" if stamp else ""
    watermark_html = (
        f"<div class='watermark'>{_esc(spec.get('watermark_text') or 'كشف حساب — نسخة غير معتمدة')}</div>"
        if watermark
        else ""
    )

    footer_note = _esc(spec.get("footer_note") or "")
    generated = local_now().strftime("%Y-%m-%d %H:%M")
    note_line = f"<span>{footer_note}</span>" if footer_note else f"<span>{_esc(party.get('name'))} · {period_text}</span>"

    density = "compact" if compact else "normal"

    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8" />
<title>{title} — {_esc(party.get('name'))}</title>
<style>
  @page {{ size: A4; margin: 0; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: "Cairo", "Tahoma", "Arial", sans-serif; color: #0B131D; background: #fff;
          margin: 0; padding: 12mm 12mm 20mm; --credit-inset: 12mm; font-size: {11 if compact else 12}px; }}
  .doc-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 16px;
               border-bottom: 3px solid #F59E0B; padding-bottom: 10px; margin-bottom: 12px; }}
  .brand {{ display: flex; gap: 12px; align-items: center; min-width: 0; }}
  .logo {{ width: 58px; height: 58px; object-fit: contain; }}

  h1 {{ font-size: 16px; margin: 0 0 2px; }}
  h2 {{ font-size: 19px; margin: 0 0 3px; color: #0F172A; }}
  h3 {{ font-size: 12.5px; margin: 14px 0 6px; padding-bottom: 4px; border-bottom: 1px solid #CBD5E1;
        color: #032E47; }}
  p {{ margin: 0; font-size: 10.5px; }}
  .muted {{ color: #64748B; }}
  .en {{ font-size: 10px; letter-spacing: .06em; color: #475569; text-transform: uppercase; }}
  .doc-title {{ text-align: left; max-width: 52%; }}
  .party-name {{ font-weight: 800; font-size: 13px; color: #032E47; }}
  .meta-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 5px; margin-bottom: 4px; }}
  .meta {{ display: flex; justify-content: space-between; gap: 8px; border: 1px solid #E2E8F0;
           border-radius: 6px; padding: 4px 7px; font-size: 10px; }}
  .meta span {{ color: #64748B; }}
  .filters {{ font-size: 9.5px; color: #64748B; margin: 6px 0 2px; }}
  .filters b {{ color: #032E47; }}
  .cards {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; }}
  .card {{ border: 1px solid #E2E8F0; border-radius: 7px; padding: 6px 8px; }}
  .card span {{ display: block; font-size: 9.5px; color: #64748B; margin-bottom: 2px; }}
  .card strong {{ font-size: 12.5px; font-family: "JetBrains Mono", monospace; }}
  .period-grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px; }}
  .pcell {{ border: 1px solid #E2E8F0; border-radius: 7px; padding: 6px 8px; }}
  .pcell span {{ display: block; font-size: 9.5px; color: #64748B; margin-bottom: 2px; }}
  .pcell strong {{ font-family: "JetBrains Mono", monospace; font-size: 12px; }}
  .pcell.accent {{ border-color: #F59E0B; background: #FFF7E6; }}
  table {{ width: 100%; border-collapse: collapse; font-size: {10 if compact else 10.5}px; margin-top: 4px; }}
  th {{ background: #032E47; color: #fff; padding: 5px 6px; text-align: right; font-weight: 700; }}
  td {{ border-bottom: 1px solid #E2E8F0; padding: 4px 6px; vertical-align: top; }}
  tbody tr:nth-child(even) td {{ background: #F8FAFC; }}
  tfoot td {{ background: #EEF2F6; font-weight: 800; border-top: 2px solid #94A3B8; }}
  .num {{ text-align: left; font-family: "JetBrains Mono", monospace; font-variant-numeric: tabular-nums; }}
  .mono {{ font-family: "JetBrains Mono", monospace; }}
  .empty {{ text-align: center; color: #94A3B8; padding: 10px; }}
  tr.opening td {{ background: #FFF7E6 !important; font-weight: 800; }}
  tr.month td {{ background: #E2E8F0 !important; font-weight: 800; color: #032E47; }}
  tr.detail td {{ color: #64748B; font-size: 9.5px; padding-top: 0; border-bottom: 1px dashed #E2E8F0; }}
  .aging {{ max-width: 58%; }}
  section {{ page-break-inside: auto; }}
  table {{ page-break-inside: auto; }}
  thead {{ display: table-header-group; }}
  tr {{ page-break-inside: avoid; }}
  .notes p {{ font-size: 10.5px; line-height: 1.7; background: #F8FAFC; border: 1px solid #E2E8F0;
              border-radius: 6px; padding: 7px 9px; }}
  .signatures {{ display: flex; justify-content: space-between; gap: 14px; margin-top: 22px; }}
  .sig {{ flex: 1; text-align: center; font-size: 10px; color: #475569; }}
  .sig .line {{ margin-top: 22px; border-top: 1px solid #94A3B8; }}
  .stamp {{ margin-top: 16px; display: inline-block; border: 2px dashed #94A3B8; color: #64748B;
            border-radius: 8px; padding: 8px 16px; font-weight: 800; transform: rotate(-4deg); }}
  .watermark {{ position: fixed; inset: 0; display: flex; align-items: center; justify-content: center;
                font-size: 78px; color: rgba(15, 23, 42, 0.06); transform: rotate(-28deg);
                pointer-events: none; z-index: 0; font-weight: 900; }}
  footer {{ margin-top: 18px; border-top: 1px solid #E2E8F0; padding-top: 6px; font-size: 9px;
            color: #94A3B8; display: flex; justify-content: space-between; gap: 10px; }}
{credit_css()}
</style>
</head>
<body class="{density}">
{watermark_html}
{head}
<div class="meta-grid">{meta_html}</div>
<div class="filters"><b>الفلاتر المطبّقة:</b> {_esc(" · ".join(filters))} · العملة: {currency} · المنازل العشرية: {decimals}</div>
{''.join(sections_html)}
{notes_html}
{sig_html}
{stamp_html}
<footer>
  <span>{__product__} · PLUTO GROUP · v{__version__}</span>
  {note_line}
  <span>أُنشئ: {generated}</span>
</footer>
{credit_html("ar")}
</body>
</html>"""
