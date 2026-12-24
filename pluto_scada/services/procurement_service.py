"""Purchasing: purchase orders, receipts against them, and the three-way match.

The old system could receive a truck and book a supplier invoice, but nothing compared
the three documents that a real plant signs:

1. **Purchase order** — what we agreed to buy and at what price.
2. **Goods receipt** — what actually arrived on the scale (net weight).
3. **Supplier invoice** — what the supplier claims we owe.

Without that comparison a supplier can deliver 9 tonnes of a 10-tonne order, bill for 10,
or silently raise the price by 4 %, and the only symptom is a payable that never quite
reconciles. ``match_invoice`` returns a row-by-row verdict, and
``approve_supplier_invoice`` refuses to post an unmatchable invoice unless a manager
explicitly overrides it with a written reason.

Double-entry
------------
Receiving already posts ``Dr 1200 raw inventory / Cr 2000 payable`` at the *received*
value. Approving the supplier invoice therefore only posts the **difference** between the
invoice and what was already capitalised, plus the input VAT — so nothing is counted twice:

    Dr 1200 (price uplift, if any)  ·  Dr 1300 input VAT  ·  Cr 2000 payable

A price *reduction* is posted the other way round (``Cr 1200``), which is exactly what an
auditor expects from a credit note on price.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    Material,
    PurchaseOrder,
    PurchaseOrderItem,
    RawMaterialReceipt,
    Supplier,
    SupplierInvoice,
    SupplierInvoiceItem,
    SystemSetting,
)
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now

_logger = logging.getLogger("pluto.procurement")

DEFAULT_PRICE_TOLERANCE_PCT = 2.0
DEFAULT_QTY_TOLERANCE_PCT = 0.0

STATUS_AR = {
    "DRAFT": "مسودة",
    "APPROVED": "معتمد",
    "PARTIALLY_RECEIVED": "مستلم جزئياً",
    "RECEIVED": "مستلم بالكامل",
    "CANCELLED": "ملغى",
    "UNMATCHED": "لم تُطابق",
    "MATCHED": "مطابقة تامة",
    "PRICE_VARIANCE": "فرق سعر",
    "QTY_VARIANCE": "فرق كمية",
    "OVER_RECEIPT": "زيادة استلام",
    "NOT_RECEIVED": "فُوترت قبل الاستلام",
    "NO_ORDER": "بدون أمر شراء",
    "PENDING": "قيد المراجعة",
    "REJECTED": "مرفوضة",
}


def _settings(session: Session) -> dict[str, str]:
    return {r.key: r.value for r in session.scalars(select(SystemSetting)).all()}


def _tolerance(session: Session) -> tuple[float, float]:
    rows = _settings(session)
    try:
        price = float(rows.get("purchase_price_tolerance_pct", DEFAULT_PRICE_TOLERANCE_PCT) or 0)
    except ValueError:
        price = DEFAULT_PRICE_TOLERANCE_PCT
    try:
        qty = float(rows.get("purchase_qty_tolerance_pct", DEFAULT_QTY_TOLERANCE_PCT) or 0)
    except ValueError:
        qty = DEFAULT_QTY_TOLERANCE_PCT
    return price, qty


def _today() -> str:
    return local_now().strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- #
# Purchase orders
# --------------------------------------------------------------------------- #
def create_purchase_order(
    session: Session,
    *,
    supplier_id: int,
    items: Iterable[dict[str, Any]],
    tax_rate: float = 0.0,
    expected_date: Optional[str] = None,
    order_date: Optional[str] = None,
    notes: Optional[str] = None,
    username: str = "system",
    user_role: str = "admin",
    approve_now: bool = False,
) -> PurchaseOrder:
    """Create (and optionally approve) a purchase order with its lines."""
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        raise ValueError("المورد غير موجود")
    lines = list(items)
    if not lines:
        raise ValueError("أمر الشراء يجب أن يحتوي على بند واحد على الأقل")

    po = PurchaseOrder(
        po_number=next_serial_code(session, PurchaseOrder, "po_number", "PO", width=5, with_year=True),
        supplier_id=supplier_id,
        order_date=_parse_date(order_date) or local_now(),
        expected_date=_parse_date(expected_date),
        status="DRAFT",
        tax_rate=float(tax_rate or 0.0),
        notes=notes,
        created_by=username,
    )
    session.add(po)
    session.flush()

    subtotal = money_utils.ZERO
    for row in lines:
        material_id = int(row.get("material_id") or 0)
        material = session.get(Material, material_id) if material_id else None
        if material is None:
            raise ValueError("بند بأمر الشراء يشير إلى خامة غير موجودة")
        qty = float(row.get("qty_kg") or 0)
        price = float(row.get("unit_price") or row.get("unit_price_per_kg") or 0)
        if qty <= 0:
            raise ValueError(f"كمية البند «{material.name}» يجب أن تكون أكبر من صفر")
        if price < 0:
            raise ValueError(f"سعر البند «{material.name}» لا يمكن أن يكون سالباً")
        line_total = money_utils.mul(qty, price)
        subtotal = money_utils.sub(money_utils.dec(subtotal) + money_utils.dec(line_total), 0)
        session.add(
            PurchaseOrderItem(
                po_id=po.id,
                material_id=material_id,
                qty_kg=round(qty, 3),
                unit_price=round(price, 4),
                line_total=line_total,
                notes=row.get("notes"),
            )
        )
    subtotal = money_utils.money(subtotal)
    tax_amount = money_utils.rate(subtotal, po.tax_rate)
    po.subtotal = subtotal
    po.tax_amount = tax_amount
    po.total = money_utils.money(money_utils.dec(subtotal) + money_utils.dec(tax_amount))
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_PURCHASE_ORDER",
        entity_type="PurchaseOrder",
        entity_id=po.po_number,
        new_value={"supplier": supplier.name, "total": po.total, "lines": len(lines)},
    )
    if approve_now:
        approve_purchase_order(session, po_id=po.id, username=username, user_role=user_role)
    return po


def approve_purchase_order(
    session: Session, *, po_id: int, username: str, user_role: str = "admin"
) -> PurchaseOrder:
    po = session.get(PurchaseOrder, po_id)
    if po is None:
        raise ValueError("أمر الشراء غير موجود")
    if po.status != "DRAFT":
        raise ValueError(f"أمر الشراء «{po.po_number}» حالته {STATUS_AR.get(po.status, po.status)} ولا يمكن اعتماده")
    po.status = "APPROVED"
    po.approved_by = username
    po.approved_at = local_now()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="APPROVE_PURCHASE_ORDER",
        entity_type="PurchaseOrder",
        entity_id=po.po_number,
        new_value={"total": po.total},
    )
    return po


def cancel_purchase_order(
    session: Session, *, po_id: int, reason: str, username: str, user_role: str = "admin"
) -> PurchaseOrder:
    po = session.get(PurchaseOrder, po_id)
    if po is None:
        raise ValueError("أمر الشراء غير موجود")
    if po.status in ("RECEIVED", "CANCELLED"):
        raise ValueError("لا يمكن إلغاء أمر شراء مستلم أو ملغى")
    received = session.scalar(
        select(func.coalesce(func.sum(RawMaterialReceipt.net_weight_kg), 0.0)).where(
            RawMaterialReceipt.purchase_order_id == po.id,
            RawMaterialReceipt.status != "REVERSED",
        )
    ) or 0.0
    if float(received) > 0:
        raise ValueError("لا يمكن إلغاء أمر شراء سبق استلام خامات عليه")
    po.status = "CANCELLED"
    po.cancel_reason = (reason or "")[:255]
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CANCEL_PURCHASE_ORDER",
        entity_type="PurchaseOrder",
        entity_id=po.po_number,
        new_value={"reason": po.cancel_reason},
    )
    return po


# --------------------------------------------------------------------------- #
# Receiving against an order
# --------------------------------------------------------------------------- #
def receive_order_items(
    session: Session,
    *,
    po_id: int,
    lines: Iterable[dict[str, Any]],
    vehicle_number: Optional[str] = None,
    driver_name: Optional[str] = None,
    supplier_invoice: Optional[str] = None,
    warehouse_location: str = "مخزن الخامات الرئيسي",
    allow_over_receipt: bool = False,
    notes: Optional[str] = None,
    username: str = "warehouse",
    user_role: str = "warehouse",
    received_at: Optional[str] = None,
) -> list[RawMaterialReceipt]:
    """Weigh in one or more order lines. Each line becomes a normal, audited receipt."""
    from pluto_scada.services.inventory_service import create_raw_material_receipt

    po = session.get(PurchaseOrder, po_id)
    if po is None:
        raise ValueError("أمر الشراء غير موجود")
    if po.status not in ("APPROVED", "PARTIALLY_RECEIVED"):
        raise ValueError(
            f"أمر الشراء «{po.po_number}» حالته {STATUS_AR.get(po.status, po.status)} — لا يمكن الاستلام عليه"
        )
    _, qty_tol = _tolerance(session)
    receipts: list[RawMaterialReceipt] = []

    for row in lines:
        item_id = int(row.get("item_id") or 0)
        item = session.get(PurchaseOrderItem, item_id)
        if item is None or item.po_id != po.id:
            raise ValueError("بند الاستلام لا يخص أمر الشراء المحدد")
        gross = float(row.get("gross_weight_kg") or 0)
        tare = float(row.get("tare_weight_kg") or 0)
        net = round(gross - tare, 3)
        if net <= 0:
            raise ValueError("الوزن الصافي يجب أن يكون أكبر من صفر")
        remaining = round(item.qty_kg - item.received_qty_kg, 3)
        allowed = round(remaining * (1 + qty_tol / 100.0), 3)
        if net > allowed and not allow_over_receipt:
            raise ValueError(
                f"الكمية المستلمة ({net:,.3f} كجم) تتجاوز المتبقي بأمر الشراء ({remaining:,.3f} كجم) "
                f"لبند «{item.material.name}» — يلزم إذن تجاوز استلام"
            )
        price = row.get("unit_price")
        unit_price = float(price) if price not in (None, "") else float(item.unit_price)

        rcpt = create_raw_material_receipt(
            session,
            supplier_id=po.supplier_id,
            material_id=item.material_id,
            gross_weight_kg=gross,
            tare_weight_kg=tare,
            unit_price_per_kg=unit_price,
            vehicle_number=vehicle_number,
            driver_name=driver_name,
            supplier_invoice=supplier_invoice,
            warehouse_location=warehouse_location,
            received_at=received_at,
            notes=f"استلام على أمر الشراء {po.po_number}" + (f" — {notes}" if notes else ""),
            username=username,
            user_role=user_role,
            purchase_order_id=po.id,
            purchase_order_item_id=item.id,
        )
        item.received_qty_kg = round(item.received_qty_kg + rcpt.net_weight_kg, 3)
        receipts.append(rcpt)

    session.flush()
    _refresh_order_status(session, po)
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="RECEIVE_PURCHASE_ORDER",
        entity_type="PurchaseOrder",
        entity_id=po.po_number,
        new_value={
            "receipts": [r.receipt_number for r in receipts],
            "net_kg": round(sum(r.net_weight_kg for r in receipts), 3),
            "status": po.status,
        },
    )
    return receipts


def _refresh_order_status(session: Session, po: PurchaseOrder) -> str:
    items = session.scalars(select(PurchaseOrderItem).where(PurchaseOrderItem.po_id == po.id)).all()
    if not items:
        return po.status
    fully = all(i.received_qty_kg + 1e-9 >= i.qty_kg for i in items)
    any_received = any(i.received_qty_kg > 0 for i in items)
    if po.status not in ("CANCELLED",):
        po.status = "RECEIVED" if fully else ("PARTIALLY_RECEIVED" if any_received else po.status)
    return po.status


# --------------------------------------------------------------------------- #
# Supplier invoices + the three-way match
# --------------------------------------------------------------------------- #
def create_supplier_invoice(
    session: Session,
    *,
    supplier_id: int,
    invoice_number: str,
    items: Iterable[dict[str, Any]],
    po_id: Optional[int] = None,
    tax_rate: float = 0.0,
    invoice_date: Optional[str] = None,
    username: str = "system",
    user_role: str = "accountant",
) -> SupplierInvoice:
    """Record the supplier's claim. Numbering and duplicate protection are enforced here."""
    number = (invoice_number or "").strip()
    if not number:
        raise ValueError("رقم فاتورة المورد مطلوب")
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        raise ValueError("المورد غير موجود")
    duplicate = session.scalar(
        select(SupplierInvoice).where(
            SupplierInvoice.supplier_id == supplier_id,
            func.lower(SupplierInvoice.invoice_number) == number.lower(),
        )
    )
    if duplicate is not None:
        raise ValueError(
            f"فاتورة المورد رقم «{number}» مسجّلة بالفعل لهذا المورد — لا تُسجَّل مرتين"
        )
    lines = list(items)
    if not lines:
        raise ValueError("فاتورة المورد يجب أن تحتوي على بند واحد على الأقل")

    po = session.get(PurchaseOrder, po_id) if po_id else None
    if po is not None and po.supplier_id != supplier_id:
        raise ValueError("فاتورة المورد لا تطابق مورد أمر الشراء")

    inv = SupplierInvoice(
        invoice_number=number,
        supplier_id=supplier_id,
        po_id=po.id if po else None,
        invoice_date=_parse_date(invoice_date) or local_now(),
        tax_rate=float(tax_rate or 0.0),
        status="PENDING",
        match_status="UNMATCHED",
        created_by=username,
    )
    session.add(inv)
    session.flush()

    subtotal = money_utils.ZERO
    for row in lines:
        po_item_id = row.get("po_item_id")
        po_item = session.get(PurchaseOrderItem, int(po_item_id)) if po_item_id else None
        if po_item is not None and po is not None and po_item.po_id != po.id:
            raise ValueError("بند الفاتورة لا يخص أمر الشراء المحدد")

        # 2.10.7 — ربط البند بأمر الشراء إلزامي حين تكون الفاتورة على أمر.
        #
        # بلا الربط هذا، تعتبر المطابقة أن «الكمية المفوترة لم تُستلم أبداً» (QTY_VARIANCE
        # زائف)، ثم يمرّر تجاوز إداري مسبب الفاتورة كاملة كأنها بضاعة في الطريق فتُقيَّد
        # **مرة ثانية** فوق ما سجّله الاستلام. القياس الفعلي على قاعدة نظيفة:
        #   استلام 10,000 كجم @10  → 2000 = 100,000 · 1200 = 715,110
        #   فاتورة 114,000 بلا ربط → بالتجاوز الإداري:
        #   2000 = 214,000 (الصحيح 114,000) و1200 = 815,110 (الصحيح 715,110)
        # أي 100,000 جنيه ذمة صورية ومخزون صوري بلا بضاعة مقابلة.
        material_id = row.get("material_id") or (po_item.material_id if po_item else None)

        if po_item is None and po is not None:
            # نستنتج البند من أمر الشراء نفسه: الخامة إن حُدِّدت، وإلا فالبند الوحيد المطابق.
            candidates = [
                it
                for it in po.items
                if material_id is None or int(it.material_id) == int(material_id)
            ]
            if len(candidates) == 1:
                po_item = candidates[0]
                material_id = po_item.material_id
            else:
                raise ValueError(
                    "فاتورة على أمر شراء بلا تحديد بند أمر الشراء"
                    + (f" للخامة {material_id}" if material_id else "")
                    + " — اختر البند صراحةً، وإلا استُلمت الكمية في المخزون وسُجّلت مرة أخرى هنا"
                )
        qty = float(row.get("qty_kg") or 0)
        price = float(row.get("unit_price") or 0)
        if qty <= 0:
            raise ValueError("كمية بند الفاتورة يجب أن تكون أكبر من صفر")
        if price < 0:
            raise ValueError("سعر بند الفاتورة لا يمكن أن يكون سالباً")
        line_total = money_utils.mul(qty, price)
        subtotal = money_utils.sub(money_utils.dec(subtotal) + money_utils.dec(line_total), 0)
        session.add(
            SupplierInvoiceItem(
                invoice_id=inv.id,
                po_item_id=po_item.id if po_item else None,
                material_id=int(material_id) if material_id else None,
                qty_kg=round(qty, 3),
                unit_price=round(price, 4),
                line_total=line_total,
                description=row.get("description"),
            )
        )
    subtotal = money_utils.money(subtotal)
    tax_amount = money_utils.rate(subtotal, inv.tax_rate)
    inv.subtotal = subtotal
    inv.tax_amount = tax_amount
    inv.total = money_utils.money(money_utils.dec(subtotal) + money_utils.dec(tax_amount))
    session.flush()

    match_invoice(session, invoice=inv)
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_SUPPLIER_INVOICE",
        entity_type="SupplierInvoice",
        entity_id=f"{supplier.name} / {number}",
        new_value={"total": inv.total, "po": po.po_number if po else None, "match": inv.match_status},
    )
    return inv


def match_invoice(session: Session, *, invoice: SupplierInvoice) -> dict[str, Any]:
    """Compare order → receipt → invoice line by line and stamp the verdict on the invoice."""
    price_tol, qty_tol = _tolerance(session)
    invoice.tolerance_pct = price_tol
    rows: list[dict[str, Any]] = []
    statuses: list[str] = []

    for line in invoice.items:
        po_item = session.get(PurchaseOrderItem, line.po_item_id) if line.po_item_id else None
        material = session.get(Material, line.material_id) if line.material_id else None
        material_name = material.name if material else (line.description or "—")
        if po_item is None:
            rows.append(
                {
                    "material": material_name,
                    "ordered_kg": 0.0,
                    "received_kg": 0.0,
                    "invoiced_kg": line.qty_kg,
                    "po_price": 0.0,
                    "invoice_price": line.unit_price,
                    "price_variance": 0.0,
                    "qty_variance": line.qty_kg,
                    "verdict": "NO_ORDER" if invoice.po_id is None else "QTY_VARIANCE",
                }
            )
            statuses.append("NO_ORDER" if invoice.po_id is None else "QTY_VARIANCE")
            continue

        received = session.scalar(
            select(func.coalesce(func.sum(RawMaterialReceipt.net_weight_kg), 0.0)).where(
                RawMaterialReceipt.purchase_order_item_id == po_item.id,
                RawMaterialReceipt.status != "REVERSED",
            )
        )
        received = round(float(received or 0.0), 3)
        ordered = round(float(po_item.qty_kg or 0.0), 3)
        allowed_qty = round(received * (1 + qty_tol / 100.0) + 1e-9, 3)
        price_limit = po_item.unit_price * (1 + price_tol / 100.0)
        price_var = money_utils.money(
            money_utils.dec(line.unit_price) - money_utils.dec(po_item.unit_price)
        )
        qty_var = round(line.qty_kg - received, 3)

        if line.qty_kg > allowed_qty:
            # Billing for goods that never arrived is worse than a quantity mismatch: the
            # money leaves as a payable while the warehouse stays empty.
            verdict = "QTY_VARIANCE" if received > 0 else "NOT_RECEIVED"
        elif line.unit_price > price_limit + 1e-9:
            verdict = "PRICE_VARIANCE"
        elif received > ordered * (1 + qty_tol / 100.0) + 1e-9:
            verdict = "OVER_RECEIPT"
        else:
            verdict = "MATCHED"
        statuses.append(verdict)
        rows.append(
            {
                "material": material_name,
                "ordered_kg": ordered,
                "received_kg": received,
                "invoiced_kg": round(line.qty_kg, 3),
                "po_price": round(po_item.unit_price, 4),
                "invoice_price": round(line.unit_price, 4),
                "price_variance": price_var,
                "price_variance_pct": round(
                    (price_var / po_item.unit_price * 100.0) if po_item.unit_price else 0.0, 2
                ),
                "qty_variance": qty_var,
                "verdict": verdict,
            }
        )

    if not statuses:
        overall = "NO_ORDER" if invoice.po_id is None else "UNMATCHED"
    elif all(s == "MATCHED" for s in statuses):
        overall = "MATCHED"
    elif "OVER_RECEIPT" in statuses:
        overall = "OVER_RECEIPT"
    elif "NOT_RECEIVED" in statuses:
        overall = "NOT_RECEIVED"
    elif "QTY_VARIANCE" in statuses:
        overall = "QTY_VARIANCE"
    elif "PRICE_VARIANCE" in statuses:
        overall = "PRICE_VARIANCE"
    else:
        overall = "NO_ORDER"

    invoice.match_status = overall
    invoice.match_note = _match_note(overall, rows, price_tol)
    session.flush()
    return {
        "invoice_id": invoice.id,
        "invoice_number": invoice.invoice_number,
        "match_status": overall,
        "match_status_ar": STATUS_AR.get(overall, overall),
        "tolerance_pct": price_tol,
        "rows": rows,
        "lines_matched": sum(1 for s in statuses if s == "MATCHED"),
        "lines_total": len(statuses),
        "note_ar": invoice.match_note,
    }


def _match_note(overall: str, rows: list[dict[str, Any]], price_tol: float) -> str:
    if overall == "MATCHED":
        return f"الأمر والاستلام والفاتورة متطابقون (سماحية السعر ±{price_tol:g}%)"
    if overall == "NO_ORDER":
        return "فاتورة بدون أمر شراء — تحتاج اعتماداً إدارياً صريحاً"
    parts = []
    for row in rows:
        if row["verdict"] == "MATCHED":
            continue
        if row["verdict"] == "PRICE_VARIANCE":
            parts.append(
                f"{row['material']}: سعر الفاتورة {row['invoice_price']} مقابل {row['po_price']} "
                f"بأمر الشراء ({row['price_variance_pct']:+.2f}%)"
            )
        elif row["verdict"] == "NOT_RECEIVED":
            parts.append(f"{row['material']}: فُوتر {row['invoiced_kg']:,.3f} كجم ولم يُستلم منها شيء بعد")
        elif row["verdict"] in ("QTY_VARIANCE", "OVER_RECEIPT"):
            parts.append(
                f"{row['material']}: فُوتر {row['invoiced_kg']:,.3f} كجم مقابل مستلم {row['received_kg']:,.3f} كجم"
            )
    return " · ".join(parts) or STATUS_AR.get(overall, overall)


def approve_supplier_invoice(
    session: Session,
    *,
    invoice_id: int,
    username: str,
    user_role: str = "accountant",
    force: bool = False,
    reason: Optional[str] = None,
) -> SupplierInvoice:
    """Post the invoice to the ledger — only the delta that receiving has not booked yet."""
    from pluto_scada.services import ledger_service as ledger

    inv = session.get(SupplierInvoice, invoice_id)
    if inv is None:
        raise ValueError("فاتورة المورد غير موجودة")
    if inv.status == "APPROVED":
        raise ValueError("الفاتورة معتمدة بالفعل")
    if inv.status == "REJECTED":
        raise ValueError("الفاتورة مرفوضة — لا يمكن اعتمادها")
    if inv.match_status in ("PRICE_VARIANCE", "QTY_VARIANCE", "OVER_RECEIPT", "NOT_RECEIVED", "NO_ORDER") and not force:
        raise ValueError(
            f"الفاتورة غير مطابقة ({STATUS_AR.get(inv.match_status, inv.match_status)}): "
            f"{inv.match_note} — يلزم تجاوز إداري مسبب"
        )
    if force and not (reason or "").strip():
        raise ValueError("التجاوز الإداري يتطلب كتابة سبب")

    # Split the invoice value into three economically different pieces:
    #   * what was received and correctly priced  → already booked by the receipt
    #   * a price difference on received goods    → adjust raw inventory
    #   * quantities invoiced before delivery     → goods in transit (never inflate stock)
    inventory_delta = money_utils.ZERO
    in_transit = money_utils.ZERO
    for line in inv.items:
        po_item = session.get(PurchaseOrderItem, line.po_item_id) if line.po_item_id else None
        if po_item is None:
            inventory_delta = money_utils.money(
                money_utils.dec(inventory_delta) + money_utils.dec(line.line_total)
            )
            continue
        received = float(
            session.scalar(
                select(func.coalesce(func.sum(RawMaterialReceipt.net_weight_kg), 0.0)).where(
                    RawMaterialReceipt.purchase_order_item_id == po_item.id,
                    RawMaterialReceipt.status != "REVERSED",
                )
            )
            or 0.0
        )
        base_qty = min(float(line.qty_kg), received)
        undelivered = max(0.0, float(line.qty_kg) - received)
        inventory_delta = money_utils.money(
            money_utils.dec(inventory_delta)
            + money_utils.dec(money_utils.mul(base_qty, money_utils.dec(line.unit_price) - money_utils.dec(po_item.unit_price)))
        )
        in_transit = money_utils.money(
            money_utils.dec(in_transit) + money_utils.dec(money_utils.mul(undelivered, line.unit_price))
        )

    inv_date = str(inv.invoice_date)[:10]
    delta_in = money_utils.money(max(0.0, inventory_delta))
    delta_out = money_utils.money(max(0.0, -inventory_delta))
    entry = ledger.post_entry(
        session,
        entry_date=inv_date,
        description=(
            f"فاتورة مورد — {inv.supplier.name} ({inv.invoice_number})"
            + (" [تجاوز إداري]" if force else "")
        ),
        lines=[
            (ledger.RAW_INVENTORY, delta_in, delta_out),
            (ledger.GOODS_IN_TRANSIT, in_transit, 0.0),
            (ledger.VAT_INPUT, inv.tax_amount, 0.0),
            # Only what receiving has NOT already credited to the supplier: the price delta,
            # the goods still in transit and the VAT. Crediting inv.total here would double
            # the payable, because every receipt already credited its own value.
            (
                ledger.AP,
                0.0,
                money_utils.money(
                    money_utils.dec(inventory_delta) + money_utils.dec(in_transit) + money_utils.dec(inv.tax_amount)
                ),
            ),
        ],
        source_type="SUPPLIER_INVOICE",
        source_id=inv.id,
        reference=inv.invoice_number,
        username=username,
    )
    inv.status = "APPROVED"
    inv.approved_by = username
    inv.approved_at = local_now()
    inv.journal_entry_id = entry.id if entry else None
    if force:
        inv.match_note = f"{inv.match_note} — تجاوز إداري: {reason}"
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="APPROVE_SUPPLIER_INVOICE",
        entity_type="SupplierInvoice",
        entity_id=f"{inv.supplier.name} / {inv.invoice_number}",
        old_value={"status": "PENDING", "match": inv.match_status},
        new_value={
            "status": "APPROVED",
            "total": inv.total,
            "delta_to_inventory": inventory_delta,
            "goods_in_transit": in_transit,
            "journal_entry": entry.entry_number if entry else None,
            "forced": bool(force),
            "reason": reason,
        },
    )
    return inv


def reject_supplier_invoice(
    session: Session, *, invoice_id: int, reason: str, username: str, user_role: str = "accountant"
) -> SupplierInvoice:
    inv = session.get(SupplierInvoice, invoice_id)
    if inv is None:
        raise ValueError("فاتورة المورد غير موجودة")
    if inv.status == "APPROVED":
        raise ValueError("لا يمكن رفض فاتورة معتمدة — استخدم قيداً عكسياً")
    inv.status = "REJECTED"
    inv.match_note = f"{(inv.match_note or '')} — رفض: {reason}".strip(" —")
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="REJECT_SUPPLIER_INVOICE",
        entity_type="SupplierInvoice",
        entity_id=f"{inv.supplier.name} / {inv.invoice_number}",
        new_value={"reason": reason},
    )
    return inv


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def three_way_report(session: Session, *, po_id: Optional[int] = None) -> dict[str, Any]:
    """Order vs receipt vs invoice for every order line — the sheet a purchasing clerk signs."""
    q = select(PurchaseOrder).order_by(PurchaseOrder.id.desc())
    if po_id:
        q = q.where(PurchaseOrder.id == po_id)
    orders = session.scalars(q.limit(200)).all()
    price_tol, qty_tol = _tolerance(session)
    result = []
    for po in orders:
        lines = []
        for item in sorted(po.items, key=lambda i: i.id):
            received = float(
                session.scalar(
                    select(func.coalesce(func.sum(RawMaterialReceipt.net_weight_kg), 0.0)).where(
                        RawMaterialReceipt.purchase_order_item_id == item.id,
                        RawMaterialReceipt.status != "REVERSED",
                    )
                )
                or 0.0
            )
            invoiced = float(
                session.scalar(
                    select(func.coalesce(func.sum(SupplierInvoiceItem.qty_kg), 0.0))
                    .join(SupplierInvoice, SupplierInvoice.id == SupplierInvoiceItem.invoice_id)
                    .where(
                        SupplierInvoiceItem.po_item_id == item.id,
                        SupplierInvoice.status != "REJECTED",
                    )
                )
                or 0.0
            )
            lines.append(
                {
                    "item_id": item.id,
                    "material": item.material.name,
                    "unit": item.material.unit,
                    "ordered_kg": round(item.qty_kg, 3),
                    "received_kg": round(received, 3),
                    "invoiced_kg": round(invoiced, 3),
                    "remaining_kg": round(item.qty_kg - received, 3),
                    "po_price": round(item.unit_price, 4),
                    "ordered_value": round(item.line_total, 2),
                    "received_value": round(received * item.unit_price, 2),
                }
            )
        result.append(
            {
                "id": po.id,
                "po_number": po.po_number,
                "supplier": po.supplier.name if po.supplier else "",
                "order_date": po.order_date.strftime("%Y-%m-%d"),
                "expected_date": po.expected_date.strftime("%Y-%m-%d") if po.expected_date else None,
                "status": po.status,
                "status_ar": STATUS_AR.get(po.status, po.status),
                "subtotal": po.subtotal,
                "tax_amount": po.tax_amount,
                "total": po.total,
                "received_pct": round(
                    sum(l["received_kg"] for l in lines) / (sum(l["ordered_kg"] for l in lines) or 1) * 100, 1
                ),
                "lines": lines,
            }
        )
    return {
        "tolerance": {"price_pct": price_tol, "qty_pct": qty_tol},
        "orders": result,
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def purchasing_summary(session: Session) -> dict[str, Any]:
    def _count(model, *where):
        stmt = select(func.count()).select_from(model)
        if where:
            stmt = stmt.where(*where)
        return int(session.scalar(stmt) or 0)

    open_orders = session.scalars(
        select(PurchaseOrder).where(PurchaseOrder.status.in_(("APPROVED", "PARTIALLY_RECEIVED")))
    ).all()
    pending_invoices = session.scalars(
        select(SupplierInvoice).where(SupplierInvoice.status == "PENDING")
    ).all()
    pending_value = money_utils.total(i.total for i in pending_invoices)
    variance_invoices = [i for i in pending_invoices if i.match_status not in ("MATCHED", "UNMATCHED")]
    all_variance = session.scalars(
        select(SupplierInvoice).where(
            SupplierInvoice.match_status.notin_(("MATCHED", "UNMATCHED")),
            SupplierInvoice.status != "REJECTED",
        )
    ).all()
    tolerance = _tolerance(session)
    return {
        "open_orders": len(open_orders),
        "open_order_value": money_utils.total(o.total for o in open_orders),
        "pending_invoices": len(pending_invoices),
        "pending_invoice_value": pending_value,
        "variance_invoices": len(variance_invoices),
        "variance_value": money_utils.total(i.total for i in variance_invoices),
        "variance_invoices_total": len(all_variance),
        "variance_value_total": money_utils.total(i.total for i in all_variance),
        "received_orders": _count(PurchaseOrder, PurchaseOrder.status == "RECEIVED"),
        "approved_invoices": _count(SupplierInvoice, SupplierInvoice.status == "APPROVED"),
        "tolerance": {"price_pct": tolerance[0], "qty_pct": tolerance[1]},
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[: len(datetime.now().strftime(fmt))], fmt)
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# One-step purchase: order + weighbridge receipt + supplier invoice in one screen
# --------------------------------------------------------------------------- #
def one_step_purchase(
    session: Session,
    *,
    supplier_id: int,
    material_id: int,
    gross_weight_kg: float,
    tare_weight_kg: float,
    unit_price: float,
    supplier_invoice: str,
    tax_rate: float = 0.0,
    vehicle_number: Optional[str] = None,
    driver_name: Optional[str] = None,
    warehouse_location: str = "مخزن الخامات الرئيسي",
    invoice_date: Optional[str] = None,
    notes: Optional[str] = None,
    username: str = "system",
    user_role: str = "accountant",
) -> dict[str, Any]:
    """Post a whole purchase in one action and return the match verdict as a *warning*.

    The old flow asked the yard and the accountant for three separate documents (order,
    receipt, invoice) in three screens. Forgetting one of them left stock or payables
    wrong. Here the order and the receipt are created from the weighed quantity, then the
    supplier's invoice is recorded against them and matched automatically — the three-way
    match no longer gates the work; it reports.

    The only hard stops are impossible ones: a scale reading that nets to zero or less.
    Quantity/price differences outside tolerance come back as ``warnings`` with their
    Arabic explanation, and the invoice is stamped with its match status either way.
    """
    import uuid as _uuid

    net = round(float(gross_weight_kg or 0) - float(tare_weight_kg or 0), 3)
    if net <= 0:
        raise ValueError("الوزن الصافي يجب أن يكون أكبر من صفر — راجع الوزن القائم والوزن الفارغ")
    number = (supplier_invoice or "").strip()
    if not number:
        raise ValueError("رقم فاتورة المورد مطلوب — بدونه لا يمكن المطابقة الثلاثية")

    po = create_purchase_order(
        session,
        supplier_id=supplier_id,
        items=[{"material_id": material_id, "qty_kg": net, "unit_price": unit_price}],
        tax_rate=tax_rate,
        notes=notes or f"شراء سريع — فاتورة المورد {number}",
        username=username,
        user_role=user_role,
        approve_now=True,
    )
    items = session.scalars(select(PurchaseOrderItem).where(PurchaseOrderItem.po_id == po.id)).all()
    receipts = receive_order_items(
        session,
        po_id=po.id,
        lines=[
            {
                "item_id": items[0].id,
                "gross_weight_kg": float(gross_weight_kg or 0),
                "tare_weight_kg": float(tare_weight_kg or 0),
                "unit_price": unit_price,
            }
        ],
        vehicle_number=vehicle_number,
        driver_name=driver_name,
        supplier_invoice=number,
        warehouse_location=warehouse_location,
        username=username,
        user_role=user_role,
    )
    # The weighbridge's own net weight is authoritative; the order is corrected to it so
    # the receipt never looks like an over-receipt of a rounded, typed quantity.
    items[0].qty_kg = net
    session.flush()

    invoice = create_supplier_invoice(
        session,
        supplier_id=supplier_id,
        invoice_number=number,
        items=[
            {
                "po_item_id": items[0].id,
                "material_id": material_id,
                "qty_kg": net,
                "unit_price": unit_price,
            }
        ],
        po_id=po.id,
        tax_rate=tax_rate,
        invoice_date=invoice_date,
        username=username,
        user_role=user_role,
    )
    match = match_invoice(session, invoice=invoice)
    warnings: list[str] = [match["note_ar"]] if match["match_status"] != "MATCHED" else []
    for row in match.get("rows", []):
        if row.get("verdict") == "MATCHED":
            continue
        warnings.append(
            f"{row['material']} — أمر {row['ordered_kg']:,.3f} كجم · مستلم {row['received_kg']:,.3f} كجم · "
            f"مفوتر {row['invoiced_kg']:,.3f} كجم · سعر الأمر {row['po_price']:,.4f} · سعر الفاتورة {row['invoice_price']:,.4f}"
        )

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="ONE_STEP_PURCHASE",
        entity_type="SupplierInvoice",
        entity_id=number,
        new_value={
            "po": po.po_number,
            "net_kg": net,
            "total": invoice.total,
            "match": invoice.match_status,
            "warnings": len(warnings),
        },
        source=f"ONE_STEP:{_uuid.uuid4().hex[:6]}",
    )
    return {
        "ok": True,
        "po_number": po.po_number,
        "po_id": po.id,
        "receipt_number": receipts[0].receipt_number if receipts else None,
        "invoice_id": invoice.id,
        "invoice_number": invoice.invoice_number,
        "net_weight_kg": net,
        "subtotal": invoice.subtotal,
        "tax_amount": invoice.tax_amount,
        "total": invoice.total,
        "match_status": invoice.match_status,
        "warnings": warnings,
        "message_ar": (
            f"تم تسجيل الشراء: {net:,.3f} كجم بإجمالي {invoice.total:,.2f} ج.م — "
            + ("المطابقة سليمة" if not warnings else f"يوجد {len(warnings)} تنبيه مطابقة (لم يمنع الترحيل)")
        ),
    }
