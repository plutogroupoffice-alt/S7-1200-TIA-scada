"""مركز البيانات: تعديل وحذف أي بيان في أي جدول بصلاحية صاحبه.

القاعدة الصناعية التي طلبها المالك:

* **مدير النظام** يعدّل ويحذف أي بيان في أي جدول — بما في ذلك البيان المقفول بعد التنفيذ،
  لكن ليس بصمت: يجب أن يمرّر ``force=true`` (تأكيد صريح) ويُسجَّل الأمر في سجل التدقيق.
* **أي مستخدم يملك صلاحية إنشاء بيانات جدول** يملك أيضاً **تعديلها وحذفها** بنفس الصلاحية —
  لا صلاحية "قراءة فقط" مزيّفة ولا حاجة لطلب من مدير النظام.
* **القفل الزمني**: البيان الذي دخل حيّز التنفيذ الفعلي (أمر تشغيل محمّل على الخط أو بدأ إنتاجه،
  باتشة منفّذة، فاتورة مرحلة، جلسة خزينة مغلقة، حركة مخزن مرحّلة) لا يُعدَّل ولا يُحذف من صاحبه،
  ويُشرح له السبب بالعربية بدل رسالة خطأ عمياء.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    Account,
    BankAccount,
    BankStatementLine,
    BatchManualAddition,
    CashSession,
    Customer,
    DeliveryOrder,
    Employee,
    Equipment,
    Expense,
    FinishedProduct,
    FiscalPeriod,
    FixedAsset,
    InventoryTransaction,
    JournalEntry,
    MaintenanceRecord,
    Material,
    MaterialCategory,
    MaterialLot,
    ProductionBatch,
    PurchaseOrder,
    RawMaterialReceipt,
    Recipe,
    SalesInvoice,
    SalesPayment,
    SalesReturn,
    Site,
    SparePart,
    SparePartMovement,
    StockReservation,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    WorkOrder,
)
from pluto_scada.services.audit_service import log_audit

# أعمدة لا تُعرض ولا تُعدَّل من مركز البيانات أبداً (أسرار أو بصمات أو مفاتيح)
HIDDEN_COLUMNS: set[str] = {
    "password_hash",
    "entry_hash",
    "prev_hash",
    "plc_dispatch_token",
    "password_escrow_enc",
    "token_hash",
}

LockFn = Callable[[Any, Session], "str | None"]


@dataclass(frozen=True)
class RecordSpec:
    key: str
    label_ar: str
    model: type
    perm: str
    search_fields: tuple[str, ...] = ()
    extra_readonly: tuple[str, ...] = ()
    lock: LockFn | None = None
    on_delete: Callable[[Session, Any], "str | None"] | None = None
    # بدل الحذف الفعلي: دالة تُنشئ الأثر الصحيح (قيد عكسي مثلاً) وتُرجع رسالة عربية
    instead_of_delete: Callable[[Session, Any, Any], dict[str, Any]] | None = None
    note_ar: str = ""
    # الأعمدة المسموح تعديلها؛ None = كل الأعمدة الظاهرة
    editable: tuple[str, ...] | None = None
    # ممنوع الحذف نهائياً (ولا حتى لمدير النظام): مستند رُحِّل في الدفتر ولا يوجد له قيد عكسي مفرد.
    no_delete: bool = False
    # أعمدة تحتاج صلاحية أضيق من صلاحية الجدول (مثال: سعر الخامة يحتاج recipe.cost)
    column_perms: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# قواعد القفل — كل دالة ترجع سبباً عربياً مقروءاً أو None إذا كان البيان حرّاً
# ---------------------------------------------------------------------------
def _lock_work_order(row: WorkOrder, session: Session) -> str | None:
    if row.status in ("RUNNING", "PAUSED", "COMPLETED"):
        return f"أمر التشغيل {row.order_number} بدأ تنفيذه على الخط (الحالة {row.status}) — مقفول للتعديل والحذف"
    if row.plc_dispatched or row.actual_start_at:
        return f"أمر التشغيل {row.order_number} محمّل على وحدة التحكم — مقفول بعد دخوله حيّز التنفيذ"
    if (row.completed_batches or 0) > 0:
        return f"أمر التشغيل {row.order_number} أنتج {row.completed_batches} باتشة — مقفول"
    started = session.scalar(
        select(ProductionBatch.id).where(ProductionBatch.work_order_id == row.id).limit(1)
    )
    if started:
        return f"يوجد باتشات مسجّلة على أمر التشغيل {row.order_number} — مقفول"
    return None


def _lock_batch(row: ProductionBatch, _session: Session) -> str | None:
    if (row.status or "").upper() in ("PLANNED", "DRAFT"):
        return None
    return (
        f"الباتشة {getattr(row, 'batch_uid', row.id)} مسجّلة كتنفيذ فعلي — تُعدَّل تصحيحاً موثّقاً "
        "أو تُحذف بصلاحية مدير النظام مع تأكيد صريح"
    )


def _lock_posted(label: str, statuses: tuple[str, ...]) -> LockFn:
    def _fn(row: Any, _session: Session) -> str | None:
        st = str(getattr(row, "status", "") or "").upper()
        if st in statuses:
            return f"{label} مرحّل/معتمد (الحالة {st}) — يُلغى بقيد عكسي أو بصلاحية مدير النظام مع تأكيد"
        return None

    return _fn


def _lock_closed_period(row: FiscalPeriod, _session: Session) -> str | None:
    if (row.status or "").upper() == "CLOSED":
        return f"الفترة المالية {getattr(row, 'code', row.id)} مغلقة — لا تعديل ولا حذف"
    return None


def _lock_ledger_entry(_row: Any, _session: Session) -> str | None:
    """القيد اليومي سجل قانوني: لا يُعدَّل سطر ولا مبلغ — يُلغى بقيد عكسي فقط."""
    return (
        "القيد اليومي لا يُعدَّل: الحذف يُنشئ قيداً عكسياً موسوماً بالمنفّذ والسبب. "
        "أي تعديل يدوي في المبالغ يفصل الدفتر عن مستنداته."
    )


def _lock_never(_row: Any, _session: Session) -> str | None:
    return "حركات المخزون المرحّلة تُعالج بقيد عكسي من شاشة المخزن — لا تُحذف مباشرة"


# ---------------------------------------------------------------------------
# حذف آمن: نعيد أثر الحركة على الأرصدة حين يكون بسيطاً ومحدداً
# ---------------------------------------------------------------------------
def _after_receipt_delete(session: Session, row: RawMaterialReceipt) -> str | None:
    """حذف إذن استلام: نُنقص رصيد الخامة بقدر ما أضافه هذا الإذن."""
    qty = float(getattr(row, "net_weight_kg", 0) or 0)
    if not qty:
        return None
    from pluto_scada.db.models import RawMaterialStock

    rs = session.scalar(select(RawMaterialStock).where(RawMaterialStock.material_id == row.material_id))
    if rs is None:
        return "لا يوجد صف رصيد لهذه الخامة"
    new_balance = float(rs.current_qty_kg or 0) - qty
    if new_balance < -0.001:
        raise ValueError(
            f"حذف إذن الاستلام سيُنتج رصيداً سالباً ({new_balance:,.1f} كجم) — "
            "الخامة استُهلكت فعلياً، استخدم قيد العكس بدل الحذف"
        )
    rs.current_qty_kg = max(0.0, new_balance)
    return f"خصم {qty:,.1f} كجم من رصيد الخامة"


def _after_material_delete(session: Session, row: Material) -> str | None:
    """حذف خامة: لا يجوز ولها رصيد، وتُنظَّف صفوف الأرصدة الصفرية المرتبطة بها."""
    from pluto_scada.db.models import RawMaterialStock

    rs = session.scalar(select(RawMaterialStock).where(RawMaterialStock.material_id == row.id))
    if rs is not None:
        if float(rs.current_qty_kg or 0) > 0.001:
            raise ValueError(
                f"الخامة «{row.name}» لها رصيد {float(rs.current_qty_kg):,.1f} كجم — صفِّر الرصيد بجرد أولاً"
            )
        session.delete(rs)
    return "حُذف صف الرصيد الصفري المرتبط بالخامة"


def _after_delivery_delete(session: Session, row: DeliveryOrder) -> str | None:
    """حذف إذن تسليم: نُعيد الكمية إلى مخزن المنتج التام."""
    from pluto_scada.db.models import DeliveryItem, FinishedProductStock

    items = session.scalars(select(DeliveryItem).where(DeliveryItem.delivery_order_id == row.id)).all()
    restored = 0.0
    for it in items:
        kg = float(getattr(it, "delivered_qty_kg", 0) or 0)
        restored += kg
        st = session.scalar(select(FinishedProductStock).where(FinishedProductStock.recipe_id == it.recipe_id))
        if st is not None and kg:
            st.available_qty_kg = float(st.available_qty_kg or 0) + kg
            st.total_delivered_kg = max(0.0, float(st.total_delivered_kg or 0) - kg)
        session.delete(it)
    return f"أُعيد {restored:,.1f} كجم إلى مخزن المنتج التام" if restored else None


def _after_spare_movement_delete(session: Session, row: SparePartMovement) -> str | None:
    part = session.scalar(select(SparePart).where(SparePart.id == row.part_id))
    if part is None:
        return None
    # qty_change موجب للاستلام وسالب للصرف — نعكس إشارته على الرصيد
    delta = float(getattr(row, "qty_change", 0) or 0)
    new_balance = float(part.quantity_on_hand or 0) - delta
    if new_balance < -0.001:
        raise ValueError(
            f"عكس الحركة سيُنتج رصيداً سالباً لقطعة الغيار ({new_balance:,.2f}) — راجع حركات الصرف أولاً"
        )
    part.quantity_on_hand = max(0.0, new_balance)
    return "عُكس أثر الحركة على رصيد قطعة الغيار"


def _already(label: str) -> Callable[[Session, Any], "str | None"]:
    def _fn(_session: Session, _row: Any) -> str | None:
        return f"{label} — استخدم الإلغاء/العكس من شاشته بدل الحذف المباشر"

    return _fn


def _reverse_receipt_record(session: Session, row: RawMaterialReceipt, ctx: Any) -> dict[str, Any]:
    """«حذف» إذن استلام = عكس الحركة المخزنية + القيد المحاسبي (مسار العكس الرسمي)."""
    from pluto_scada.db.models import InventoryTransaction
    from pluto_scada.services.inventory_service import reverse_inventory_transaction

    if (row.status or "").upper() == "REVERSED":
        raise ValueError("إذن الاستلام معكوس بالفعل")
    txn = session.scalar(
        select(InventoryTransaction).where(
            InventoryTransaction.reference_type == "RECEIPT",
            InventoryTransaction.reference_id == row.id,
            InventoryTransaction.is_reversed.is_(False),
        )
    )
    if txn is None:
        raise ValueError(
            "لا توجد حركة مخزنية مرحّلة لهذا الإذن — استخدم «الحذف» فقط إن كان الإذن لم يُرحَّل بعد"
        )
    reverse_inventory_transaction(
        session,
        txn_id=txn.id,
        reason=f"عكس من مركز البيانات بواسطة {ctx.username}",
        username=ctx.username,
        user_role=ctx.role_code,
    )
    return {
        "ok": True,
        "message_ar": (
            f"عُكس إذن الاستلام {row.receipt_number}: أُعيد الرصيد وسُجّل قيد عكسي في دفتر الموردين"
        ),
    }


def _reverse_journal(session: Session, row: JournalEntry, ctx: Any) -> dict[str, Any]:
    """حذف قيد يومية = قيد عكسي تلقائي + توثيق المنفّذ والتوقيت في سجل التدقيق."""
    from pluto_scada.services.ledger_service import reverse_and_archive_entry

    return reverse_and_archive_entry(
        session,
        row,
        reason=f"إلغاء من مركز البيانات بواسطة {ctx.username}",
        username=ctx.username,
        user_role=ctx.role_code,
    )


# ---------------------------------------------------------------------------
# سجل الجداول المتاحة في مركز البيانات
# ---------------------------------------------------------------------------
def _cancel_expense_record(session: Session, row: Expense, ctx: Any) -> dict[str, Any]:
    """«حذف» مصروف = إلغاؤه بقيد عكسي — لا يُمحى مستند مالي من التاريخ."""
    from pluto_scada.services import expense_service

    if row.status == "CANCELLED":
        raise ValueError("هذا المصروف ملغى بالفعل بقيد عكسي")
    expense_service.cancel_expense(
        session,
        row.id,
        reason="إلغاء من مركز البيانات (S5)",
        username=getattr(ctx, "username", "system"),
        user_role=getattr(ctx, "role_code", ""),
    )
    return {
        "ok": True,
        "reversal": True,
        "message_ar": f"المصروف {row.expense_number} أُلغي بقيد عكسي — لم يُحذف أي مستند من الدفتر",
    }


RECORD_SPECS: tuple[RecordSpec, ...] = (
    # ------------------------------- الإنتاج -------------------------------
    RecordSpec(
        "work_orders",
        "أوامر التشغيل",
        WorkOrder,
        perm="workorder.manage",
        search_fields=("order_number", "notes", "technician_name", "created_by"),
        lock=_lock_work_order,
        note_ar="يُعدَّل ويُحذف ما دام لم يُحمَّل على الخط ولم يُنتج باتشة — وبعد التنفيذ لمدير النظام فقط",
    ),
    RecordSpec(
        "production_batches",
        "الباتشات المنفّذة",
        ProductionBatch,
        perm="workorder.manage",
        search_fields=("batch_uid",),
        lock=_lock_batch,
        note_ar="الباتشة المنفّذة أثر جودة وإنتاج — القفل تلقائي بعد التنفيذ",
    ),
    RecordSpec(
        "batch_manual_additions",
        "الإضافات اليدوية للباتشات",
        BatchManualAddition,
        perm="workorder.manage",
        search_fields=("material_name", "reason"),
        note_ar="تُعدَّل ما دامت الباتشة مفتوحة",
    ),
    RecordSpec("recipes", "التركيبات الفنية", Recipe, perm="recipe.manage", search_fields=("code", "name")),
    RecordSpec(
        "customers",
        "العملاء",
        Customer,
        perm="customer.manage",
        search_fields=("code", "name"),
    ),
    RecordSpec(
        "suppliers",
        "الموردون",
        Supplier,
        perm="customer.manage",
        search_fields=("code", "name"),
    ),
    # ------------------------------- المخازن -------------------------------
    RecordSpec(
        "materials",
        "الخامات والأصناف",
        Material,
        perm="inventory.manage",
        search_fields=("code", "name"),
        column_perms={"avg_cost_per_kg": "recipe.cost"},
        on_delete=_after_material_delete,
        note_ar="سعر تكلفة الخامة يحتاج صلاحية تسعير الخامات (recipe.cost) حتى لو كنت تدير المخزن",
    ),
    RecordSpec(
        "material_categories",
        "تصنيفات الخامات",
        MaterialCategory,
        perm="inventory.manage",
        search_fields=("name",),
    ),
    RecordSpec(
        "raw_receipts",
        "أذون استلام الخامات",
        RawMaterialReceipt,
        perm="inventory.manage",
        search_fields=("receipt_number", "vehicle_number", "driver_name"),
        lock=_lock_posted("إذن الاستلام", ("REVERSED",)),
        editable=("notes",),
        instead_of_delete=_reverse_receipt_record,
        note_ar=(
            "«الحذف» لا يحذف الإذن: يعكس حركته المخزنية **وقيد الاستلام في دفتر الموردين (2000)** "
            "ويترك الإذن بحالة REVERSED — فلا ينفصل المخزون عن الذمم"
        ),
    ),
    RecordSpec(
        "inventory_transactions",
        "حركات المخزون",
        InventoryTransaction,
        perm="inventory.manage",
        search_fields=("notes",),
        lock=_lock_never,
        note_ar="حركة مرحّلة = أثر رصيد؛ تُعالج بقيود عكسية من شاشة المخزن",
    ),
    RecordSpec(
        "materials_lots",
        "لوطات الخامات وصلاحيتها",
        MaterialLot,
        perm="inventory.manage",
        search_fields=("lot_number",),
    ),
    RecordSpec(
        "stock_reservations",
        "حجوزات الخامات للأوامر",
        StockReservation,
        perm="inventory.manage",
        search_fields=("reservation_number", "note"),
    ),
    RecordSpec(
        "delivery_orders",
        "أذون تسليم المنتج التام",
        DeliveryOrder,
        perm="inventory.manage",
        search_fields=("delivery_number",),
        lock=_lock_posted("إذن التسليم", ("REVERSED", "CANCELLED")),
        on_delete=_after_delivery_delete,
        note_ar="الحذف يعيد الكمية إلى مخزن المنتج التام",
    ),
    RecordSpec(
        "finished_products",
        "أصناف المنتج التام",
        FinishedProduct,
        perm="inventory.manage",
        search_fields=("code", "name"),
    ),
    RecordSpec(
        "spare_parts",
        "قطع الغيار",
        SparePart,
        perm="spare.parts",
        search_fields=("code", "name"),
    ),
    RecordSpec(
        "spare_movements",
        "حركات قطع الغيار",
        SparePartMovement,
        perm="spare.parts",
        search_fields=("notes", "reference_type"),
        on_delete=_after_spare_movement_delete,
        note_ar="الحذف يعكس رصيد القطعة تلقائياً",
    ),
    RecordSpec(
        "maintenance_records",
        "سجلات الصيانة",
        MaintenanceRecord,
        perm="spare.parts",
        search_fields=("description",),
    ),
    RecordSpec(
        "equipment",
        "المعدات",
        Equipment,
        perm="equipment.manage",
        search_fields=("code", "name"),
    ),
    # ------------------------------ المشتريات ------------------------------
    RecordSpec(
        "purchase_orders",
        "أوامر الشراء",
        PurchaseOrder,
        perm="purchase.manage",
        search_fields=("order_number", "notes"),
        lock=_lock_posted("أمر الشراء", ("APPROVED", "RECEIVED", "CLOSED")),
    ),
    RecordSpec(
        "supplier_invoices",
        "فواتير الموردين",
        SupplierInvoice,
        perm="purchase.manage",
        search_fields=("invoice_number",),
        lock=_lock_posted("فاتورة المورد", ("APPROVED", "PAID")),
    ),
    # ------------------------------- الحسابات -------------------------------
    RecordSpec(
        "sales_invoices",
        "فواتير البيع",
        SalesInvoice,
        perm="sales.manage",
        search_fields=("invoice_number",),
        # كل فاتورة أُصدرت رُحِّلت في الدفتر: لا تُعدَّل قيمها ولا حالتها، ويُلغى أثرها بقيد عكسي.
        editable=("notes", "due_date", "payment_terms"),
        lock=_lock_posted("فاتورة البيع", ("CREDIT", "PAID", "PARTIAL", "CANCELLED", "POSTED")),
        note_ar="الفاتورة المرحّلة تُلغى بقيد عكسي؛ الحذف المباشر لمدير النظام مع تأكيد",
    ),
    RecordSpec(
        "sales_payments",
        "تحصيلات العملاء",
        SalesPayment,
        perm="sales.manage",
        search_fields=("reference",),
        editable=(),
        no_delete=True,
        note_ar=(
            "التحصيل مقترن بقيد في دفتر العملاء (1100) وبقيمة المسدَّد على الفاتورة. حذفه يفصل "
            "الذمم عن الدفتر — للتصحيح سجّل استرداداً/قيداً عكسياً من شاشة الخزينة."
        ),
    ),
    RecordSpec(
        "sales_returns",
        "مرتجعات العملاء",
        SalesReturn,
        perm="sales.manage",
        search_fields=("return_number",),
        editable=("notes",),
        lock=_lock_posted("المرتجع", ("RECORDED", "POSTED", "SETTLED", "CANCELLED")),
    ),
    RecordSpec(
        "journal_entries",
        "القيود اليومية",
        JournalEntry,
        perm="report.financial",
        search_fields=("entry_number", "description"),
        editable=(),
        lock=_lock_ledger_entry,
        instead_of_delete=_reverse_journal,
        note_ar=(
            "«حذف» القيد لا يحذفه: يُنشئ قيداً عكسياً تلقائياً موسوماً بمن عكسه ومتى ولماذا، "
            "ويبقى القيد الأصلي للأثر — وسجل التدقيق يوثّق العملية"
        ),
    ),
    RecordSpec(
        "supplier_payments",
        "مدفوعات الموردين",
        SupplierPayment,
        perm="report.financial",
        search_fields=("reference",),
        editable=(),
        no_delete=True,
        note_ar=(
            "الدفعة مقترنة بقيد في دفتر الموردين (2000). تُصحَّح بقيد عكسي/تسوية من شاشة الخزينة، "
            "لا بالحذف."
        ),
    ),
    RecordSpec(
        "expenses",
        "المصروفات",
        Expense,
        perm="expense.manage",
        search_fields=("expense_number", "beneficiary", "description", "reference"),
        instead_of_delete=_cancel_expense_record,
        editable=("expense_date", "beneficiary", "reference", "description", "period_month", "payment_method"),
        note_ar=(
            "المصروف مُرحَّل في الدفتر: «الحذف» يلغيه بقيد عكسي بالاسم والسبب. "
            "القيمة والتصنيف لا يُعدَّلان بعد الترحيل حتى لا يختلف الدفتر عن المستند — "
            "ألغِ المصروف وسجّل الصحيح."
        ),
    ),
    RecordSpec(
        "employees",
        "الموظفون ورواتبهم",
        Employee,
        perm="expense.manage",
        search_fields=("code", "name_ar", "job_title", "department"),
        note_ar="تعديل الراتب يسري على مسيرات الأشهر التالية — المسيرات المسجَّلة لا تتغيّر",
    ),
    RecordSpec(
        "accounts",
        "دليل الحسابات",
        Account,
        perm="report.financial",
        search_fields=("code", "name"),
        editable=("name_ar", "name_en", "is_active"),
        note_ar=(
            "كود الحساب ونوعه غير قابلين للتعديل: كل سطر قيد يشير إلى الكود، وتغييره يفصل "
            "الحركة عن حسابها. أوقف الحساب (is_active) بدل تغيير كوده."
        ),
    ),
    RecordSpec(
        "fiscal_periods",
        "الفترات المالية",
        FiscalPeriod,
        perm="report.financial",
        search_fields=("code",),
        editable=("status",),
        lock=_lock_closed_period,
        no_delete=True,
    ),
    RecordSpec(
        "fixed_assets",
        "الأصول الثابتة",
        FixedAsset,
        perm="report.financial",
        search_fields=("code", "name"),
    ),
    RecordSpec(
        "bank_accounts",
        "الحسابات البنكية",
        BankAccount,
        perm="report.financial",
        search_fields=("name", "account_number"),
    ),
    RecordSpec(
        "bank_statement_lines",
        "حركات كشف البنك",
        BankStatementLine,
        perm="report.financial",
        search_fields=("description", "reference"),
    ),
    RecordSpec(
        "cash_sessions",
        "جلسات الخزينة",
        CashSession,
        perm="report.financial",
        search_fields=(),
        lock=_lock_posted("جلسة الخزينة", ("CLOSED",)),
    ),
    # -------------------------------- النظام --------------------------------
    RecordSpec(
        "sites",
        "المواقع والفروع",
        Site,
        perm="system.settings",
        search_fields=("code", "name"),
    ),
)

SPECS_BY_KEY: dict[str, RecordSpec] = {s.key: s for s in RECORD_SPECS}


# ---------------------------------------------------------------------------
# أدوات العرض والتعديل
# ---------------------------------------------------------------------------
def _columns(model: type) -> list[str]:
    return [c.key for c in sa_inspect(model).mapper.column_attrs if c.key not in HIDDEN_COLUMNS]


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def serialize_row(row: Any) -> dict[str, Any]:
    return {k: _jsonable(getattr(row, k, None)) for k in _columns(type(row))}


def editable_columns(spec: RecordSpec) -> list[str]:
    cols = _columns(spec.model)
    if spec.editable is not None:
        cols = [c for c in cols if c in spec.editable]
    return [c for c in cols if c not in spec.extra_readonly and c != "id"]


def row_lock_reason(spec: RecordSpec, row: Any, session: Session) -> str | None:
    if spec.lock is None:
        return None
    return spec.lock(row, session)


def is_admin(ctx: Any) -> bool:
    return getattr(ctx, "role_code", "") == "admin"


def may_manage(spec: RecordSpec, ctx: Any) -> bool:
    """مدير النظام يملك كل الجداول؛ غيره يملك الجدول بصلاحيته التشغيلية نفسها."""
    return is_admin(ctx) or spec.perm in getattr(ctx, "permissions", set())


def catalog(ctx: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in RECORD_SPECS:
        allowed = may_manage(spec, ctx)
        out.append(
            {
                "key": spec.key,
                "label_ar": spec.label_ar,
                "perm": spec.perm,
                "note_ar": spec.note_ar,
                "allowed": allowed,
                "editable_columns": editable_columns(spec),
                "admin": is_admin(ctx),
            }
        )
    return [c for c in out if c["allowed"]]


def fetch_rows(
    session: Session, spec: RecordSpec, *, query: str = "", limit: int = 200, offset: int = 0
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(spec.model)
    if query and spec.search_fields:
        like = f"%{query.strip()}%"
        stmt = stmt.where(or_(*[getattr(spec.model, f).like(like) for f in spec.search_fields]))
    total = len(session.scalars(stmt).all())
    stmt = stmt.order_by(spec.model.id.desc()).limit(max(1, min(limit, 500))).offset(max(0, offset))
    rows = []
    for row in session.scalars(stmt).all():
        item = serialize_row(row)
        item["_locked_reason"] = row_lock_reason(spec, row, session)
        rows.append(item)
    return rows, total


def _coerce(model: type, column: str, raw: Any) -> Any:
    try:
        py = sa_inspect(model).mapper.columns[column].type.python_type
    except Exception:
        return raw
    if raw is None or raw == "":
        return None
    try:
        if py is bool:
            return str(raw).strip().lower() in ("1", "true", "yes", "on", "نعم")
        if py is int:
            return int(float(raw))
        if py is float:
            return float(raw)
        if py is datetime:
            return datetime.fromisoformat(str(raw).replace("Z", "").replace("T", " "))
        if py is date:
            return date.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"القيمة «{raw}» غير صالحة للعمود {column}") from exc
    return raw


def update_record(
    session: Session,
    spec: RecordSpec,
    row: Any,
    changes: dict[str, Any],
    ctx: Any,
    *,
    force: bool = False,
) -> dict[str, Any]:
    if not may_manage(spec, ctx):
        raise PermissionError(f"ليس لديك صلاحية ({spec.perm}) لإدارة {spec.label_ar}")
    reason = row_lock_reason(spec, row, session)
    if reason and not (is_admin(ctx) and force):
        raise PermissionError(reason)

    allowed = set(editable_columns(spec))
    if not allowed:
        raise PermissionError(
            f"{spec.label_ar}: هذا السجل للقراءة والعكس فقط — لا تُعدَّل حقوله من مركز البيانات"
        )
    applied: dict[str, Any] = {}
    before: dict[str, Any] = {}
    for col, raw in changes.items():
        if col not in allowed:
            continue
        new_val = _coerce(spec.model, col, raw)
        old_val = getattr(row, col, None)
        if new_val == old_val:
            continue
        needed = spec.column_perms.get(col)
        if needed and not is_admin(ctx) and needed not in getattr(ctx, "permissions", set()):
            raise PermissionError(
                f"العمود «{col}» يحتاج صلاحية إضافية ({needed}) — لا تكفي صلاحية إدارة {spec.label_ar}"
            )
        before[col] = _jsonable(old_val)
        setattr(row, col, new_val)
        applied[col] = _jsonable(new_val)
    if not applied:
        return {"ok": True, "changed": {}, "message_ar": "لا تغيير — القيم المدخلة مطابقة للموجود"}

    # سعر الخامة يُكتب دائماً في سجل الأسعار، سواء جاء من شاشة الخامات أو من محرر السجلات،
    # حتى يُعرف من غيّره وامتى وأي أوامر تشغيل ستتأثر (الجديدة فقط).
    if spec.key == "materials" and "avg_cost_per_kg" in applied:
        from pluto_scada.db.models import MaterialPriceHistory, utcnow

        old_price = float(before.get("avg_cost_per_kg") or 0.0)
        new_price = float(applied["avg_cost_per_kg"] or 0.0)
        session.add(
            MaterialPriceHistory(
                material_id=row.id,
                old_price_per_kg=old_price,
                new_price_per_kg=new_price,
                change_pct=round(((new_price - old_price) / old_price * 100.0), 2) if old_price > 0 else 0.0,
                source="MANUAL",
                note="تعديل من محرر السجلات",
                changed_by=ctx.username,
                changed_at=utcnow(),
            )
        )
        from sqlalchemy import select as _select

        from pluto_scada.db.models import RawMaterialStock

        for stk in session.scalars(
            _select(RawMaterialStock).where(RawMaterialStock.material_id == row.id)
        ).all():
            stk.avg_cost_per_kg = new_price

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="RECORD_EDIT",
        entity_type=spec.key,
        entity_id=row.id,
        old_value=before,
        new_value=applied,
    )
    session.flush()
    return {
        "ok": True,
        "changed": applied,
        "message_ar": f"تم تعديل {len(applied)} حقل في {spec.label_ar} #{row.id}",
        "forced": bool(reason and is_admin(ctx) and force),
    }


def delete_record(
    session: Session, spec: RecordSpec, row: Any, ctx: Any, *, force: bool = False
) -> dict[str, Any]:
    if not may_manage(spec, ctx):
        raise PermissionError(f"ليس لديك صلاحية ({spec.perm}) لحذف {spec.label_ar}")
    if spec.no_delete:
        raise PermissionError(
            f"{spec.label_ar}: لا يُحذف مستند مُرحَّل في الدفتر من هنا — "
            "سجّل القيد العكسي/الاسترداد من شاشة الحسابات ليظل الدفتر مطابقاً للمستندات"
        )
    if spec.instead_of_delete is not None:
        # لا حذف: أثر محاسبي صحيح (قيد عكسي) مع بقاء الأصل
        result = spec.instead_of_delete(session, row, ctx)
        session.flush()
        return result

    reason = row_lock_reason(spec, row, session)
    if reason and not (is_admin(ctx) and force):
        raise PermissionError(reason)

    snapshot = serialize_row(row)
    side_effect = spec.on_delete(session, row) if spec.on_delete else None
    session.delete(row)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="RECORD_DELETE",
        entity_type=spec.key,
        entity_id=snapshot.get("id"),
        old_value=snapshot,
        new_value={"forced": bool(reason and is_admin(ctx) and force), "side_effect": side_effect},
    )
    session.flush()
    msg = f"تم حذف البيان #{snapshot.get('id')} من {spec.label_ar}"
    if side_effect:
        msg += f" — {side_effect}"
    if reason:
        msg += " (حذف إداري رغم القفل، مسجّل في سجل التدقيق)"
    return {"ok": True, "message_ar": msg, "side_effect": side_effect}
