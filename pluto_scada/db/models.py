"""Complete 31-Table Relational Database Schema for PLUTO SCADA & Factory Management System."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from pluto_scada.timeutil import local_now
from pluto_scada.config import DEFAULT_PLC_IP
from pluto_scada.db.engine import Base


def utcnow() -> datetime:
    return local_now()


# Association Table for Role <-> Permission (RBAC)
role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column("permission_id", Integer, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True),
)


# 1. Roles
class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(120), nullable=False)
    name_en: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    is_system: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    permissions: Mapped[list["Permission"]] = relationship(
        "Permission", secondary=role_permissions, lazy="selectin"
    )


# 2. Permissions
class Permission(Base):
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(160), nullable=False)
    name_en: Mapped[str] = mapped_column(String(160), nullable=False)


# 3. Users
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # 2.2.0 — لا يوجد عمود «خزنة» إطلاقاً: كلمة المرور موجودة هنا كـ hash أحادي الاتجاه فقط.
    # من نسي كلمته لا تُستعاد له، بل تُعاد تعيينها بكلمة مؤقتة تُعرض مرة واحدة وتُلزم بالتغيير.
    password_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="0"
    )
    password_reset_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    password_reset_by: Mapped[Optional[str]] = mapped_column(String(60))
    # رقم يتزايد مع كل تغيير/إعادة تعيين. كل رمز دخول يحمل قيمته لحظة إصداره، فأي تغيير
    # يُبطل كل الرموز القديمة فوراً — حتى لو حدث تغييران في الثانية نفسها.
    password_version: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, server_default="0"
    )
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"), nullable=False, index=True)
    phone: Mapped[Optional[str]] = mapped_column(String(40))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    role: Mapped["Role"] = relationship("Role", lazy="selectin")


# 4. Shifts
class Shift(Base):
    __tablename__ = "shifts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    name_ar: Mapped[str] = mapped_column(String(80), nullable=False)
    name_en: Mapped[str] = mapped_column(String(80), nullable=False)
    start_hour: Mapped[int] = mapped_column(Integer, nullable=False)  # 0..23
    end_hour: Mapped[int] = mapped_column(Integer, nullable=False)    # 0..23
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


# 5. Operators
class Operator(Base):
    __tablename__ = "operators"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(40))
    shift_id: Mapped[Optional[int]] = mapped_column(ForeignKey("shifts.id", ondelete="SET NULL"))
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


# 6. Customers
class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    contact_person: Mapped[Optional[str]] = mapped_column(String(120))
    phone: Mapped[Optional[str]] = mapped_column(String(50))
    address: Mapped[Optional[str]] = mapped_column(String(255))
    tax_info: Mapped[Optional[str]] = mapped_column(String(120))
    account_status: Mapped[str] = mapped_column(String(30), default="ACTIVE", nullable=False)  # ACTIVE, ON_HOLD, CLOSED
    # 0 = بلا حد ائتماني — أي قيمة أخرى تمنع إصدار فاتورة آجلة تتجاوز الرصيد المتاح
    credit_limit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # نوع التعامل: RETAIL قطاعي · WHOLESALE جملة · TOLL تصنيع لدى الغير · BOTH جملة وتصنيع
    customer_type: Mapped[str] = mapped_column(String(30), default="RETAIL", nullable=False)
    # نسبة/شروط السداد المتعارف عليها مع هذا العميل (تُطبع على الفاتورة)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


# 7. Suppliers
class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    contact_person: Mapped[Optional[str]] = mapped_column(String(120))
    phone: Mapped[Optional[str]] = mapped_column(String(50))
    address: Mapped[Optional[str]] = mapped_column(String(255))
    tax_info: Mapped[Optional[str]] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


# 8. Material_Categories
class MaterialCategory(Base):
    __tablename__ = "material_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name_ar: Mapped[str] = mapped_column(String(100), nullable=False)
    name_en: Mapped[str] = mapped_column(String(100), nullable=False)


# 9. Materials
class Material(Base):
    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    category_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_categories.id", ondelete="SET NULL"))
    unit: Mapped[str] = mapped_column(String(20), default="KG", nullable=False)  # KG, TON, LITER
    min_stock_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    avg_cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    storage_location: Mapped[str] = mapped_column(String(80), default="مخزن الخامات الرئيسي", nullable=False)
    supplier_id: Mapped[Optional[int]] = mapped_column(ForeignKey("suppliers.id", ondelete="SET NULL"))
    # 0 = no expiry tracking (minerals, bags); >0 = every receipt gets a lot with this shelf life
    shelf_life_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_oil_liquid: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_manual_micro: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    category: Mapped[Optional["MaterialCategory"]] = relationship("MaterialCategory", lazy="selectin")
    supplier: Mapped[Optional["Supplier"]] = relationship("Supplier", lazy="selectin")


# 10. Raw_Material_Stock (Current aggregated stock balance per material & location)
class RawMaterialStock(Base):
    __tablename__ = "raw_material_stock"
    __table_args__ = (
        UniqueConstraint("material_id", "warehouse_location", "is_simulated", name="uq_raw_stock_mat_loc_sim"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    warehouse_location: Mapped[str] = mapped_column(String(80), default="مخزن الخامات الرئيسي", nullable=False)
    current_qty_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    avg_cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    material: Mapped["Material"] = relationship("Material", lazy="selectin")


class MaterialPriceHistory(Base):
    """سجل تغيّر سعر الخامة: مين غيّره وامتى ومن كام لكام.

    السعر الحالي في ``materials.avg_cost_per_kg`` يُستخدم لتسعير التركيبات وأوامر
    التشغيل الجديدة فقط؛ أما ما أُنتج أو بِيع قبل التغيير فمحفوظ بتكلفته وقتها.
    """

    __tablename__ = "material_price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="CASCADE"), nullable=False, index=True
    )
    old_price_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    new_price_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    change_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    source: Mapped[str] = mapped_column(String(30), default="MANUAL", nullable=False)  # MANUAL | RECEIPT | IMPORT
    note: Mapped[Optional[str]] = mapped_column(Text)
    changed_by: Mapped[str] = mapped_column(String(80), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 11. Recipes (Master identity)
class Recipe(Base):
    __tablename__ = "recipes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    current_version_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="APPROVED", nullable=False)  # DRAFT, APPROVED, ARCHIVED
    default_batch_size_kg: Mapped[float] = mapped_column(Float, default=500.0, nullable=False)
    default_mix_time_s: Mapped[int] = mapped_column(Integer, default=120, nullable=False)
    oil_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    oil_delay_s: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    oil_duration_s: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    manual_add_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # بند التصنيع: طحن وخلط وعمالة وطاقة لكل طن — يُضاف لتكلفة الخامات في تسعير التركيبة
    manufacturing_cost_per_ton: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    approved_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    versions: Mapped[list["RecipeVersion"]] = relationship(
        "RecipeVersion", back_populates="recipe", order_by="RecipeVersion.version_no.desc()", lazy="selectin"
    )


# 12. Recipe_Versions (Immutable snapshots so historical batches never mutate on recipe update!)
class RecipeVersion(Base):
    __tablename__ = "recipe_versions"
    __table_args__ = (UniqueConstraint("recipe_id", "version_no", name="uq_recipe_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="APPROVED", nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    total_percentage: Mapped[float] = mapped_column(Float, default=100.0, nullable=False)
    batch_size_kg: Mapped[float] = mapped_column(Float, default=500.0, nullable=False)
    mix_time_s: Mapped[int] = mapped_column(Integer, default=120, nullable=False)
    oil_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    oil_delay_s: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    oil_duration_s: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    manual_add_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    manufacturing_cost_per_ton: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # سياسة تسعير الخامات لهذا الإصدار — فارغ = يتبع إعداد النظام العام (pricing_policy)
    pricing_policy: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    approved_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    recipe: Mapped["Recipe"] = relationship("Recipe", back_populates="versions")
    items: Mapped[list["RecipeItem"]] = relationship(
        "RecipeItem", back_populates="recipe_version", cascade="all, delete-orphan", lazy="selectin"
    )


# 13. Recipe_Items
class RecipeItem(Base):
    __tablename__ = "recipe_items"
    __table_args__ = (
        CheckConstraint("percentage > 0 AND percentage <= 100", name="ck_recipe_item_pct"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_version_id: Mapped[int] = mapped_column(
        ForeignKey("recipe_versions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    percentage: Mapped[float] = mapped_column(Float, nullable=False)
    qty_per_ton_kg: Mapped[float] = mapped_column(Float, nullable=False)  # percentage * 10.0
    target_qty_per_batch_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost_snapshot: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    supplier_id: Mapped[Optional[int]] = mapped_column(ForeignKey("suppliers.id", ondelete="SET NULL"))
    dosing_type: Mapped[str] = mapped_column(String(30), default="AUTO_HOPPER", nullable=False)  # AUTO_HOPPER, MANUAL_ADD, OIL_PUMP

    recipe_version: Mapped["RecipeVersion"] = relationship("RecipeVersion", back_populates="items")
    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 14. Work_Orders
class WorkOrder(Base):
    __tablename__ = "work_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    site_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"), index=True
    )
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="RESTRICT"), nullable=False, index=True)
    recipe_version_id: Mapped[int] = mapped_column(
        ForeignKey("recipe_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    total_required_kg: Mapped[float] = mapped_column(Float, nullable=False)
    batch_size_kg: Mapped[float] = mapped_column(Float, nullable=False)
    planned_batches: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_batches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    actual_produced_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    delivered_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    oil_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    oil_delay_s: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    oil_duration_s: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    # كمية الزيت المطلوبة باللتر — المدة بالثواني تُحسب من معايرة الطلمبة
    oil_liters: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # وزن الميزان المطلوب = خامات الصوامع فقط (تُكتب في WEIGHT_SP داخل الـ PLC)
    raw_weight_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # مجموع أوزان الإضافات اليدوية لهذه الباتشة — أساس بوابة التحقق من واقعة الإضافة
    manual_add_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # الصومعة التي تُغذّى منها الخامة الخام لهذا الأمر
    silo_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    mix_time_s: Mapped[int] = mapped_column(Integer, default=120, nullable=False)
    manual_add_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # قرار التغطية وقت إصدار الأمر — يُحسم مرة واحدة ولا يُترك لتقدير المشغّل:
    #   CHECK_STOCK    → لا يُصدر الأمر إلا إذا كان مخزون المصنع يغطي كل الخامات
    #   STOP_AT_STOCK_END → يُصدر ويبدأ، ويتوقف الخط تلقائياً عند نفاد أي خامة
    coverage_policy: Mapped[str] = mapped_column(String(30), default="CHECK_STOCK", nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), default="DRAFT", nullable=False, index=True
    )  # DRAFT, APPROVED, WAITING, RUNNING, PAUSED, COMPLETED, CANCELLED
    # ---------- تجميد التكلفة وقت إصدار الأمر (لا يتأثر بأي تغيير سعر لاحق) ----------
    cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_per_ton: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_snapshot_json: Mapped[Optional[str]] = mapped_column(Text)
    cost_snapshot_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    # سياسة التسعير التي حُسمت لحظة إصدار الأمر (تُنسخ أيضاً داخل cost_snapshot_json)
    pricing_policy: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    plc_dispatched: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    plc_dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    plc_dispatch_token: Mapped[Optional[str]] = mapped_column(String(80))
    # سياق الإرسال المجمّد لحظة التحميل: عدد الباتشات المتبقية + القيم المكتوبة على الـ PLC
    # (JSON) — يُنسخ إلى كل باتشة تُربط بهذا الأمر لتتبع مصدرها بدقة.
    plc_dispatch_context: Mapped[Optional[str]] = mapped_column(Text)
    planned_start_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    planned_finish_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    actual_start_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    actual_finish_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    # فني التشغيل المسؤول عن تنفيذ الأمر على الخط (يُكتب في أمر الشغل نفسه)
    technician_name: Mapped[Optional[str]] = mapped_column(String(120))
    issued_by_role: Mapped[Optional[str]] = mapped_column(String(60))
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    approved_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")
    recipe: Mapped["Recipe"] = relationship("Recipe", lazy="selectin")
    recipe_version: Mapped["RecipeVersion"] = relationship("RecipeVersion", lazy="selectin")


# 15. Production_Batches
class ProductionBatch(Base):
    __tablename__ = "production_batches"
    __table_args__ = (
        UniqueConstraint("batch_uid", name="uq_production_batch_uid"),
        Index("ix_prod_batches_date_sim", "production_date", "is_simulated"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_uid: Mapped[str] = mapped_column(String(90), nullable=False, index=True)  # Anti-duplication deterministic/unique key
    batch_number: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    plc_batch_counter: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    production_line: Mapped[str] = mapped_column(String(50), default="LINE-1", nullable=False)
    site_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"), index=True
    )
    production_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    duration_s: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        String(30), default="IN_PROGRESS", nullable=False, index=True
    )  # WEIGHING, MIXING, COMPLETED, ABORTED, INCOMPLETE
    shift_id: Mapped[Optional[int]] = mapped_column(ForeignKey("shifts.id", ondelete="SET NULL"))
    operator_id: Mapped[Optional[int]] = mapped_column(ForeignKey("operators.id", ondelete="SET NULL"))
    operator_name: Mapped[Optional[str]] = mapped_column(String(120))
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), index=True)
    work_order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_orders.id", ondelete="SET NULL"), index=True)
    recipe_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recipes.id", ondelete="SET NULL"), index=True)
    recipe_version_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recipe_versions.id", ondelete="SET NULL"))
    target_weight_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    actual_output_weight_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    oil_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    oil_delay_sp_s: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    oil_duration_sp_s: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    actual_oil_duration_s: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    oil_quantity_kg: Mapped[Optional[float]] = mapped_column(Float)  # Populated ONLY if documented calibration factor is active
    oil_calibration_factor: Mapped[Optional[float]] = mapped_column(Float)
    mix_time_sp_s: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    actual_mix_time_s: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    inventory_posted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    data_source: Mapped[str] = mapped_column(String(30), default="PLC_LIVE", nullable=False)  # PLC_LIVE, SIMULATION
    # وسم جودة البيانات: WEIGHT_MISSING = اكتمال دون قراءة وزن، WEIGHT_UNRELIABLE = قراءة
    # الميزان غير مستقرة/غير مصفّرة — وكلاهما يجمّد ترحيل المخزن حتى مراجعة المشرف.
    # قد تتعدد الأوسمة مفصولة بفواصل (مثل NEGATIVE_STOCK_CONSUMPTION).
    data_quality_flag: Mapped[Optional[str]] = mapped_column(String(120))
    # سياق أمر التشغيل الذي أُرسل للـ PLC وأنتج هذه الباتشة (رمز الإرسال + JSON السياق)
    dispatch_token: Mapped[Optional[str]] = mapped_column(String(80))
    dispatch_context_json: Mapped[Optional[str]] = mapped_column(Text)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    sampled_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)

    weights: Mapped[Optional["BatchWeight"]] = relationship(
        "BatchWeight", back_populates="batch", uselist=False, cascade="all, delete-orphan", lazy="selectin"
    )
    events: Mapped[list["BatchEvent"]] = relationship(
        "BatchEvent", back_populates="batch", cascade="all, delete-orphan", order_by="BatchEvent.event_time", lazy="selectin"
    )
    consumptions: Mapped[list["BatchConsumption"]] = relationship(
        "BatchConsumption", back_populates="batch", cascade="all, delete-orphan", lazy="selectin"
    )
    customer: Mapped[Optional["Customer"]] = relationship("Customer", lazy="selectin")
    recipe: Mapped[Optional["Recipe"]] = relationship("Recipe", lazy="selectin")
    work_order: Mapped[Optional["WorkOrder"]] = relationship("WorkOrder", lazy="selectin")
    shift: Mapped[Optional["Shift"]] = relationship("Shift", lazy="selectin")


# 16. Batch_Weights (1-to-1 Detailed Scale Telemetry Record)
class BatchWeight(Base):
    __tablename__ = "batch_weights"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("production_batches.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    weight_sp_kg: Mapped[float] = mapped_column(Float, nullable=False)
    effective_sp_kg: Mapped[float] = mapped_column(Float, nullable=False)
    cutoff_wt_kg: Mapped[float] = mapped_column(Float, nullable=False)
    stop_snap_wt_kg: Mapped[Optional[float]] = mapped_column(Float)
    settled_1_wt_kg: Mapped[Optional[float]] = mapped_column(Float)
    actual_net_wt_kg: Mapped[float] = mapped_column(Float, nullable=False)
    manual_added_wt_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_discharged_wt_kg: Mapped[float] = mapped_column(Float, nullable=False)
    measured_inflight_wt_kg: Mapped[Optional[float]] = mapped_column(Float)
    jog_pulses_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    scale_zero_ok: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    scale_stable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    weight_error_kg: Mapped[float] = mapped_column(Float, nullable=False)   # Actual Net - Target (or Effective)
    weight_error_g: Mapped[float] = mapped_column(Float, nullable=False)    # weight_error_kg * 1000.0
    accuracy_pct: Mapped[float] = mapped_column(Float, nullable=False)      # (Actual / Target) * 100
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    batch: Mapped["ProductionBatch"] = relationship("ProductionBatch", back_populates="weights")


# 17. Batch_Events (10 Lifecycle Milestones with PLC source & exact second/ms)
class BatchEvent(Base):
    __tablename__ = "batch_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("production_batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_code: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    event_name_ar: Mapped[str] = mapped_column(String(160), nullable=False)
    plc_trigger_tag: Mapped[str] = mapped_column(String(60), nullable=False)
    plc_step_value: Mapped[Optional[int]] = mapped_column(Integer)
    weight_snapshot_kg: Mapped[Optional[float]] = mapped_column(Float)
    event_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    details: Mapped[Optional[str]] = mapped_column(Text)

    batch: Mapped["ProductionBatch"] = relationship("ProductionBatch", back_populates="events")


# 18. Batch_Consumption (Actual raw material usage per completed batch)
class BatchConsumption(Base):
    __tablename__ = "batch_consumption"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("production_batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    planned_qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    actual_qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    inventory_txn_id: Mapped[Optional[int]] = mapped_column(ForeignKey("inventory_transactions.id", ondelete="SET NULL"))
    # AUTO_HOPPER | MANUAL_ADD | OIL_PUMP — keeps the additive method on the batch itself
    dosing_type: Mapped[Optional[str]] = mapped_column(String(30))
    # Which lots supplied these kilograms (LOT-…:kg, comma separated) — recall traceability
    lot_breakdown: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    batch: Mapped["ProductionBatch"] = relationship("ProductionBatch", back_populates="consumptions")
    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 18-B. Batch_Manual_Additions (وقفة الإضافة اليدوية — سطر لكل مادة بالوزن الفعلي)
class BatchManualAddition(Base):
    """The operator's data entry during the manual-additive pause, one row per material.

    The weighing hopper only sees one aggregate weight; the accountant must know that
    «15 kg of additives» were really 1 kg of methionine + 1 kg of lysine + … So every
    line the operator confirms is stored here with its planned and actual kilograms.
    """

    __tablename__ = "batch_manual_additions"
    __table_args__ = (
        UniqueConstraint("batch_id", "material_id", name="uq_batch_manual_mat"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("production_batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    work_order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_orders.id", ondelete="SET NULL"))
    recipe_version_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recipe_versions.id", ondelete="SET NULL"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    material_name: Mapped[str] = mapped_column(String(160), nullable=False)
    planned_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    actual_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # الفرق بين ما خُطط وما أدخله المشغّل فعلياً على الميزان
    deviation_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    dosing_type: Mapped[str] = mapped_column(String(30), default="MANUAL_ADD", nullable=False)
    # زيادة وزن الميزان المقاسة لحظة التأكيد (تحقق فيزيائي من الإضافة)
    verified_delta_kg: Mapped[Optional[float]] = mapped_column(Float)
    operator_name: Mapped[Optional[str]] = mapped_column(String(120))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    # هل تم خصم هذه الكمية من رصيد المخزن فعلاً؟ (يُمنع الخصم المزدوج)
    inventory_posted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    inventory_txn_id: Mapped[Optional[int]] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 19. Raw_Material_Receipts (Inbound Weighbridge / Supplier Receipts)
class RawMaterialReceipt(Base):
    __tablename__ = "raw_material_receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    receipt_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    site_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"), index=True
    )
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=False, index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    vehicle_number: Mapped[Optional[str]] = mapped_column(String(50))
    driver_name: Mapped[Optional[str]] = mapped_column(String(120))
    supplier_invoice: Mapped[Optional[str]] = mapped_column(String(80))
    gross_weight_kg: Mapped[float] = mapped_column(Float, nullable=False)
    tare_weight_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    net_weight_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_price_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    warehouse_location: Mapped[str] = mapped_column(String(80), default="مخزن الخامات الرئيسي", nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="APPROVED", nullable=False)  # APPROVED, REVERSED
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    purchase_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="SET NULL"), index=True
    )
    purchase_order_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_order_items.id", ondelete="SET NULL"), index=True
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)

    supplier: Mapped["Supplier"] = relationship("Supplier", lazy="selectin")
    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 20. Inventory_Transactions (Immutable Auditable Stock Ledger — Reversal-Only!)
class InventoryTransaction(Base):
    __tablename__ = "inventory_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    txn_number: Mapped[str] = mapped_column(String(60), unique=True, nullable=False, index=True)
    txn_type: Mapped[str] = mapped_column(
        String(40), nullable=False, index=True
    )  # RECEIPT, BATCH_CONSUMPTION, ADJUSTMENT, PHYSICAL_COUNT, REVERSAL
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    warehouse_location: Mapped[str] = mapped_column(String(80), nullable=False)
    qty_change_kg: Mapped[float] = mapped_column(Float, nullable=False)  # + inbound, - outbound
    balance_after_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    reference_type: Mapped[Optional[str]] = mapped_column(String(40))  # RECEIPT, BATCH, MANUAL_ADJ, PHYSICAL_INV
    reference_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    reversal_of_id: Mapped[Optional[int]] = mapped_column(ForeignKey("inventory_transactions.id", ondelete="RESTRICT"))
    is_reversed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    performed_by: Mapped[Optional[str]] = mapped_column(String(80))
    reason: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 21. Finished_Products (Production Output Entries into Finished Warehouse)
class FinishedProduct(Base):
    __tablename__ = "finished_products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_code: Mapped[str] = mapped_column(String(60), unique=True, nullable=False, index=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="RESTRICT"), nullable=False, index=True)
    batch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("production_batches.id", ondelete="SET NULL"), index=True)
    work_order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_orders.id", ondelete="SET NULL"), index=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), index=True)
    production_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    quantity_kg: Mapped[float] = mapped_column(Float, nullable=False)
    # تكلفة الدفعة الفعلية (من استهلاك الخامات) — أساس قيد تكلفة المبيعات
    cost_total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    unit_cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    warehouse_location: Mapped[str] = mapped_column(String(80), default="مخزن المنتج التام", nullable=False)
    delivery_status: Mapped[str] = mapped_column(String(30), default="IN_STOCK", nullable=False)  # IN_STOCK, PARTIAL, DELIVERED
    # IN_STOCK | INVOICED | DELIVERED | RETURNED — drives the "produced but not sold" view
    sales_status: Mapped[str] = mapped_column(String(30), default="IN_STOCK", nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    recipe: Mapped["Recipe"] = relationship("Recipe", lazy="selectin")
    customer: Mapped[Optional["Customer"]] = relationship("Customer", lazy="selectin")
    # Operators sell "the 3rd batch of order WO-2026-0007", never an internal id, so the
    # lot must be able to name its batch and its parent work order without a manual join.
    batch: Mapped[Optional["ProductionBatch"]] = relationship("ProductionBatch", lazy="selectin")
    work_order: Mapped[Optional["WorkOrder"]] = relationship("WorkOrder", lazy="selectin")


# 22. Finished_Product_Stock (Current Aggregated Finished Balance per Recipe & Warehouse)
class FinishedProductStock(Base):
    __tablename__ = "finished_product_stock"
    __table_args__ = (
        UniqueConstraint("recipe_id", "warehouse_location", "is_simulated", name="uq_fin_stock_rec_wh_sim"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="RESTRICT"), nullable=False, index=True)
    warehouse_location: Mapped[str] = mapped_column(String(80), default="مخزن المنتج التام", nullable=False)
    available_qty_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_produced_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_delivered_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    recipe: Mapped["Recipe"] = relationship("Recipe", lazy="selectin")


# 23. Delivery_Orders (Outbound Customer Dispatch Notes)
class DeliveryOrder(Base):
    __tablename__ = "delivery_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    delivery_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    site_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"), index=True
    )
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    work_order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_orders.id", ondelete="SET NULL"), index=True)
    vehicle_number: Mapped[Optional[str]] = mapped_column(String(50))
    driver_name: Mapped[Optional[str]] = mapped_column(String(120))
    total_delivered_kg: Mapped[float] = mapped_column(Float, nullable=False)
    remaining_order_kg: Mapped[Optional[float]] = mapped_column(Float)
    # ربط إذن التسليم بالفاتورة التي تخصّه (اتساق المخزون مع المحاسبة)
    sales_invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sales_invoices.id", ondelete="SET NULL"))
    delivery_date: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), default="APPROVED", nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")
    work_order: Mapped[Optional["WorkOrder"]] = relationship("WorkOrder", lazy="selectin")
    items: Mapped[list["DeliveryItem"]] = relationship(
        "DeliveryItem", back_populates="delivery_order", cascade="all, delete-orphan", lazy="selectin"
    )


# 24. Delivery_Items
class DeliveryItem(Base):
    __tablename__ = "delivery_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    delivery_order_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="RESTRICT"), nullable=False, index=True)
    warehouse_location: Mapped[str] = mapped_column(String(80), default="مخزن المنتج التام", nullable=False)
    delivered_qty_kg: Mapped[float] = mapped_column(Float, nullable=False)

    delivery_order: Mapped["DeliveryOrder"] = relationship("DeliveryOrder", back_populates="items")
    recipe: Mapped["Recipe"] = relationship("Recipe", lazy="selectin")


# 25. PLC_Configurations (Saved locally & restored automatically on startup)
class PLCConfiguration(Base):
    __tablename__ = "plc_configurations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_name: Mapped[str] = mapped_column(String(80), default="Kinco K606-24DR Main Line", nullable=False)
    plc_model: Mapped[str] = mapped_column(String(80), default="Kinco CPU K606-24DR", nullable=False)
    protocol: Mapped[str] = mapped_column(String(30), default="MODBUS_TCP", nullable=False)  # MODBUS_TCP, MODBUS_RTU_OVER_TCP
    ip_address: Mapped[str] = mapped_column(String(60), default=DEFAULT_PLC_IP, nullable=False)
    tcp_port: Mapped[int] = mapped_column(Integer, default=502, nullable=False)
    unit_id: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    timeout_ms: Mapped[int] = mapped_column(Integer, default=1500, nullable=False)
    poll_interval_ms: Mapped[int] = mapped_column(Integer, default=250, nullable=False)
    vw_holding_base: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    m_coil_base: Mapped[int] = mapped_column(Integer, default=320, nullable=False)
    q_coil_base: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    i_input_base: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    word_order_32bit: Mapped[str] = mapped_column(String(10), default="CDAB", nullable=False)  # CDAB (Kinco LE), ABCD, BADC, DCBA
    safe_test_vw_offset: Mapped[int] = mapped_column(Integer, default=600, nullable=False)  # Unused %VW600 scratch
    operating_mode: Mapped[str] = mapped_column(String(25), default="READ_ONLY", nullable=False)  # READ_ONLY, CONTROL_ENABLED, SIMULATION
    read_only_enforced: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    safe_write_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    safe_write_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    initial_setup_completed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_reconnect: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


# 26. PLC_Tag_Mapping (All 278 Verified Kinco PLC Tags — شاملة Q_SIREN_2)
class PLCTagMapping(Base):
    __tablename__ = "plc_tag_mapping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(60), unique=True, nullable=False, index=True)
    plc_address: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    area: Mapped[str] = mapped_column(String(10), nullable=False)  # I, Q, M, VW, VD
    data_type: Mapped[str] = mapped_column(String(20), nullable=False)  # BOOL, INT, DINT
    modbus_function: Mapped[str] = mapped_column(String(20), nullable=False)  # FC01, FC02, FC03
    modbus_address: Mapped[int] = mapped_column(Integer, nullable=False)
    register_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    scale_factor: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)  # 0.01 for DINT weights
    unit: Mapped[Optional[str]] = mapped_column(String(20))
    access_mode: Mapped[str] = mapped_column(String(10), default="R", nullable=False)  # R, RW
    category: Mapped[str] = mapped_column(String(40), default="PROCESS", nullable=False)
    is_critical_command: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    description_ar: Mapped[str] = mapped_column(Text, nullable=False)


# 27. Alarm_History
class AlarmHistory(Base):
    __tablename__ = "alarm_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alarm_code: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    description_ar: Mapped[str] = mapped_column(Text, nullable=False)
    source_tag: Mapped[str] = mapped_column(String(60), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), default="CRITICAL", nullable=False)  # CRITICAL, HIGH, WARNING, INFO
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    acknowledged_by: Mapped[Optional[str]] = mapped_column(String(80))
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    resolution_notes: Mapped[Optional[str]] = mapped_column(Text)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)


# 28. Event_History
class EventHistory(Base):
    __tablename__ = "event_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_code: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    event_category: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # PLC, COMM, MODE, SYSTEM, INVENTORY
    message_ar: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(60), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), default="INFO", nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


# 29. Equipment
class Equipment(Base):
    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(120), nullable=False)
    name_en: Mapped[str] = mapped_column(String(120), nullable=False)
    equipment_type: Mapped[str] = mapped_column(String(40), nullable=False)  # MOTOR, VALVE, PUMP, SCALE
    plc_run_tag: Mapped[Optional[str]] = mapped_column(String(50))
    plc_fault_tag: Mapped[Optional[str]] = mapped_column(String(50))
    plc_manual_sw_tag: Mapped[Optional[str]] = mapped_column(String(50))
    plc_interlock_tag: Mapped[Optional[str]] = mapped_column(String(50))
    operating_seconds_live: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    operating_seconds_sim: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    maintenance_interval_hours: Mapped[float] = mapped_column(Float, default=500.0, nullable=False)
    last_maintenance_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    # Runtime hours already consumed when the last maintenance was signed off — the only
    # honest way to know "how many hours has this bearing actually run since then".
    operating_seconds_at_last_maintenance: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)


# 30. Audit_Logs (Immutable Security, Control & Calibration Audit Trail)
class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    user_role: Mapped[Optional[str]] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    entity_id: Mapped[Optional[str]] = mapped_column(String(60))
    old_value: Mapped[Optional[str]] = mapped_column(Text)
    new_value: Mapped[Optional[str]] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(60), default="WEB_UI", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    # Tamper-evident hash chain: entry_hash = SHA256(prev_hash + canonical row).
    prev_hash: Mapped[Optional[str]] = mapped_column(String(64))
    entry_hash: Mapped[Optional[str]] = mapped_column(String(64), index=True)


# 31. System_Settings
class SystemSetting(Base):
    __tablename__ = "system_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    value: Mapped[str] = mapped_column(Text, default="", nullable=False)
    value_type: Mapped[str] = mapped_column(String(20), default="STR", nullable=False)  # STR, FLOAT, INT, BOOL, JSON
    description_ar: Mapped[Optional[str]] = mapped_column(String(255))
    updated_by: Mapped[Optional[str]] = mapped_column(String(80))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


# ===========================================================================
# SPARE PARTS, MAINTENANCE RECORDS & SALES / COLLECTION
# (plant accounting layer — see docs/PLAN_ACCOUNTING_AND_ADDITIVES_AR.md)
# ===========================================================================


class SparePartCategory(Base):
    """Spare-parts taxonomy: electrical (control, power, cables, sensors, lighting) and
    mechanical (belts, bearings, oils & greases, bolts, accessories)."""

    __tablename__ = "spare_part_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(120), nullable=False)
    section: Mapped[str] = mapped_column(String(20), nullable=False)  # ELECTRICAL | MECHANICAL
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class SparePart(Base):
    """Spare part master + current on-hand quantity (kept in sync with its movement ledger)."""

    __tablename__ = "spare_parts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(180), nullable=False, index=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("spare_part_categories.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    unit: Mapped[str] = mapped_column(String(20), default="قطعة", nullable=False)
    quantity_on_hand: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    min_qty: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String(80))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    category: Mapped["SparePartCategory"] = relationship("SparePartCategory", lazy="selectin")


class SparePartMovement(Base):
    """Every stock change of a spare part: receipt, issue to maintenance, return, count adjustment."""

    __tablename__ = "spare_part_movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("spare_parts.id", ondelete="CASCADE"), nullable=False, index=True)
    txn_type: Mapped[str] = mapped_column(String(20), nullable=False)  # RECEIPT | ISSUE | RETURN | ADJUST
    qty_change: Mapped[float] = mapped_column(Float, nullable=False)
    balance_after: Mapped[float] = mapped_column(Float, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    reference_type: Mapped[Optional[str]] = mapped_column(String(30))  # MAINTENANCE | PURCHASE | EXTERNAL | MANUAL
    reference_id: Mapped[Optional[int]] = mapped_column(Integer)
    performed_by: Mapped[str] = mapped_column(String(80), nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


class MaintenanceRecord(Base):
    """Maintenance log header (preventive / corrective / external contractor)."""

    __tablename__ = "maintenance_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    record_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    equipment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("equipment.id", ondelete="SET NULL"))
    record_type: Mapped[str] = mapped_column(String(30), default="CORRECTIVE", nullable=False)
    technician_name: Mapped[Optional[str]] = mapped_column(String(120))
    external_company: Mapped[Optional[str]] = mapped_column(String(160))
    work_description: Mapped[Optional[str]] = mapped_column(Text)
    # 2.10.11 — أجرة الفني/الورشة: بند تكلفة مستقل عن قطع الغيار.
    # بلا هذا العمود كانت الصيانة الخارجية تظهر بتكلفة صفر في التقارير،
    # وأمر الصيانة المطبوع يحمل قطع الغيار فقط.
    labor_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False, server_default="0")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20), default="OPEN", nullable=False)  # OPEN | CLOSED
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    equipment: Mapped[Optional["Equipment"]] = relationship("Equipment", lazy="selectin")


class MaintenancePart(Base):
    """Line of a maintenance record.

    source = STOCK    -> consumed from the spare-parts store (movement created, quantity deducted)
    source = EXTERNAL -> supplied by an outside technician/contractor: recorded with its own price
                         and NO store balance (it never existed in our warehouse).
    """

    __tablename__ = "maintenance_parts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    record_id: Mapped[int] = mapped_column(
        ForeignKey("maintenance_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    part_id: Mapped[Optional[int]] = mapped_column(ForeignKey("spare_parts.id", ondelete="SET NULL"))
    part_name: Mapped[str] = mapped_column(String(180), nullable=False)
    category_name_ar: Mapped[Optional[str]] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(20), default="STOCK", nullable=False)
    qty: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(20), default="قطعة", nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    movement_id: Mapped[Optional[int]] = mapped_column(ForeignKey("spare_part_movements.id", ondelete="SET NULL"))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class SalesInvoice(Base):
    """Customer invoice. Payment status is always derived from its payments — never typed."""

    __tablename__ = "sales_invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    site_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"), index=True
    )
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    invoice_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    due_date: Mapped[Optional[str]] = mapped_column(String(10))
    payment_terms: Mapped[str] = mapped_column(String(20), default="CASH", nullable=False)  # CASH | CREDIT | PARTIAL
    subtotal: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    discount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # ضريبة القيمة المضافة: النسبة (%) والمبلغ — تُحسب آلياً ولا تُكتب يدوياً
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    paid_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="CREDIT", nullable=False)  # PAID | PARTIAL | CREDIT | CANCELLED
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")


class SalesInvoiceItem(Base):
    __tablename__ = "sales_invoice_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("sales_invoices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    finished_product_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("finished_products.id", ondelete="SET NULL")
    )
    batch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("production_batches.id", ondelete="SET NULL"))
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    # 2.10.8 — وحدة السطر: الكمية تُعرض بوحدتها لا تُفترض كجماً.
    # القيمة الافتراضية KG تُبقي كل السطور القائمة كما هي بلا أي ترحيل بيانات.
    unit: Mapped[str] = mapped_column(String(20), default="KG", nullable=False, server_default="KG")
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # خصم على مستوى السطر (مبلغ) — يُخصم قبل ضريبة القيمة المضافة
    discount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # تكلفة الإنتاج وقت البيع — مجمّدة، فلا يغيّرها أي تحديث أسعار لاحق
    unit_cost_snapshot: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)


class SalesPayment(Base):
    __tablename__ = "sales_payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("sales_invoices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(20), default="CASH", nullable=False)  # CASH | BANK | CHEQUE
    reference: Mapped[Optional[str]] = mapped_column(String(80))
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    received_by: Mapped[str] = mapped_column(String(80), nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)


class SalesReturn(Base):
    __tablename__ = "sales_returns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    return_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sales_invoices.id", ondelete="SET NULL"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    return_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    total_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_qty_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text)
    restock: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="RECORDED", nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


class SalesReturnItem(Base):
    __tablename__ = "sales_return_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    return_id: Mapped[int] = mapped_column(
        ForeignKey("sales_returns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    finished_product_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("finished_products.id", ondelete="SET NULL")
    )
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    # 2.10.8 — وحدة سطر المرتجع ترث وحدة سطر الفاتورة الأصلية (KG افتراضاً)
    unit: Mapped[str] = mapped_column(String(20), default="KG", nullable=False, server_default="KG")
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

# ==========================================================================
#  Accounting — double-entry general ledger
# ==========================================================================
class Account(Base):
    """Chart-of-accounts row. Codes follow the usual 4-digit industrial pattern."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(160), nullable=False)
    name_en: Mapped[str] = mapped_column(String(160), nullable=False)
    # ASSET | LIABILITY | EQUITY | REVENUE | EXPENSE
    account_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class JournalEntry(Base):
    """One balanced accounting entry. Never edited: corrections are reversing entries."""

    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    entry_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    # SALES_INVOICE | SALES_PAYMENT | SALES_RETURN | GOODS_RECEIPT | SUPPLIER_PAYMENT
    # BATCH_COST | COGS | MANUAL
    source_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    source_id: Mapped[Optional[int]] = mapped_column(Integer)
    reference: Mapped[Optional[str]] = mapped_column(String(80))
    total_debit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_credit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    # العكس يُشتق من القيد العكسي نفسه (source_type ينتهي بـ _REVERSAL وreference = رقم القيد الأصلي)
    # لأن الدفتر append-only على مستوى قاعدة البيانات: لا UPDATE ولا DELETE إطلاقاً.

    lines: Mapped[list["JournalLine"]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="JournalLine.id"
    )


class JournalLine(Base):
    __tablename__ = "journal_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_id: Mapped[int] = mapped_column(
        ForeignKey("journal_entries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_code: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    account_name: Mapped[str] = mapped_column(String(160), nullable=False)
    debit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    credit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(200))

    entry: Mapped["JournalEntry"] = relationship(back_populates="lines")


class SupplierPayment(Base):
    """Cash paid to a raw-material supplier — settles the accounts-payable balance."""

    __tablename__ = "supplier_payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    supplier_id: Mapped[int] = mapped_column(
        ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(20), default="CASH", nullable=False)  # CASH | BANK | CHEQUE
    reference: Mapped[Optional[str]] = mapped_column(String(80))
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    paid_by: Mapped[str] = mapped_column(String(80), nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)


class IdempotencyKey(Base):
    """Remembers a client request so a double-click can never post twice."""

    __tablename__ = "idempotency_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),)


# 32. Fiscal_Periods — monthly accounting periods that can be closed by the admin
class FiscalPeriod(Base):
    __tablename__ = "fiscal_periods"
    __table_args__ = (UniqueConstraint("year", "month", name="uq_fiscal_period"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="OPEN", nullable=False)  # OPEN | CLOSED
    closed_by: Mapped[Optional[str]] = mapped_column(String(80))
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    reopened_by: Mapped[Optional[str]] = mapped_column(String(80))
    note: Mapped[Optional[str]] = mapped_column(String(255))


# 33. Finished_Product_Movements — the missing finished-goods ledger
class FinishedProductMovement(Base):
    """Every finished-goods movement: issue on delivery, return, opening balance correction.

    Until now a delivery only reduced an aggregated balance, so a delivered batch could never
    be traced to its delivery note or invoice. Each row here closes that gap.
    """

    __tablename__ = "finished_product_movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    movement_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    finished_product_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("finished_products.id", ondelete="SET NULL"), index=True
    )
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="RESTRICT"), nullable=False, index=True)
    warehouse_location: Mapped[str] = mapped_column(String(80), nullable=False)
    # FG_ISSUE | FG_RETURN | FG_ADJUST | FG_REVERSAL
    movement_type: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    qty_change_kg: Mapped[float] = mapped_column(Float, nullable=False)
    balance_after_kg: Mapped[float] = mapped_column(Float, nullable=False)
    delivery_id: Mapped[Optional[int]] = mapped_column(ForeignKey("delivery_orders.id", ondelete="SET NULL"), index=True)
    invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sales_invoices.id", ondelete="SET NULL"), index=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    performed_by: Mapped[Optional[str]] = mapped_column(String(80))
    reason: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    finished_product: Mapped[Optional["FinishedProduct"]] = relationship("FinishedProduct", lazy="selectin")
    recipe: Mapped["Recipe"] = relationship("Recipe", lazy="selectin")


# 34. Purchase_Orders — what we asked the supplier to deliver, and at what price
class PurchaseOrder(Base):
    """A purchase order: the first leg of the three-way match (order → receipt → invoice).

    Without it a receipt and a supplier invoice could never be compared, so a supplier could
    bill 5 % more than agreed and nobody would notice.
    """

    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=False, index=True)
    order_date: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    expected_date: Mapped[Optional[datetime]] = mapped_column(DateTime)
    # DRAFT | APPROVED | PARTIALLY_RECEIVED | RECEIVED | CANCELLED
    status: Mapped[str] = mapped_column(String(30), default="DRAFT", nullable=False, index=True)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    approved_by: Mapped[Optional[str]] = mapped_column(String(80))
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    cancel_reason: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)

    supplier: Mapped["Supplier"] = relationship("Supplier", lazy="selectin")
    items: Mapped[list["PurchaseOrderItem"]] = relationship(
        "PurchaseOrderItem", back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    line_total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    received_qty_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(String(255))

    order: Mapped["PurchaseOrder"] = relationship("PurchaseOrder", back_populates="items")
    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 35. Supplier_Invoices — the supplier's claim, matched against order + receipt
class SupplierInvoice(Base):
    __tablename__ = "supplier_invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_number: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=False, index=True)
    po_id: Mapped[Optional[int]] = mapped_column(ForeignKey("purchase_orders.id", ondelete="SET NULL"), index=True)
    invoice_date: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # UNMATCHED | MATCHED | PRICE_VARIANCE | QTY_VARIANCE | OVER_RECEIPT | NO_ORDER
    match_status: Mapped[str] = mapped_column(String(30), default="UNMATCHED", nullable=False, index=True)
    match_note: Mapped[Optional[str]] = mapped_column(Text)
    tolerance_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # PENDING | APPROVED | REJECTED
    status: Mapped[str] = mapped_column(String(20), default="PENDING", nullable=False, index=True)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    approved_by: Mapped[Optional[str]] = mapped_column(String(80))
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)

    supplier: Mapped["Supplier"] = relationship("Supplier", lazy="selectin")
    items: Mapped[list["SupplierInvoiceItem"]] = relationship(
        "SupplierInvoiceItem", back_populates="invoice", cascade="all, delete-orphan", lazy="selectin"
    )


class SupplierInvoiceItem(Base):
    __tablename__ = "supplier_invoice_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("supplier_invoices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    po_item_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_order_items.id", ondelete="SET NULL"), index=True
    )
    material_id: Mapped[Optional[int]] = mapped_column(ForeignKey("materials.id", ondelete="SET NULL"), index=True)
    qty_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    line_total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255))

    invoice: Mapped["SupplierInvoice"] = relationship("SupplierInvoice", back_populates="items")
    material: Mapped[Optional["Material"]] = relationship("Material", lazy="selectin")


# 36. Fixed_Assets + monthly depreciation
class FixedAsset(Base):
    """Machinery, vehicles, buildings — capitalised once, depreciated every month.

    Without this the plant's balance sheet only ever showed inventory and cash: a
    million-pound mixer was expensed on the day it arrived, and the monthly profit was
    quietly wrong for the next ten years.
    """

    __tablename__ = "fixed_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    # MACHINERY | VEHICLES | BUILDINGS | FURNITURE | IT | TOOLS | OTHER
    category: Mapped[str] = mapped_column(String(30), default="MACHINERY", nullable=False, index=True)
    cost: Mapped[float] = mapped_column(Float, nullable=False)
    salvage_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    useful_life_months: Mapped[int] = mapped_column(Integer, default=120, nullable=False)
    purchase_date: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    depreciation_start: Mapped[Optional[str]] = mapped_column(String(10))  # YYYY-MM-DD, first month charged
    accumulated_depreciation: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # IN_SERVICE | FULLY_DEPRECIATED | DISPOSED
    status: Mapped[str] = mapped_column(String(30), default="IN_SERVICE", nullable=False, index=True)
    location: Mapped[Optional[str]] = mapped_column(String(120))
    serial_number: Mapped[Optional[str]] = mapped_column(String(120))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    disposed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    disposal_proceeds: Mapped[Optional[float]] = mapped_column(Float)
    disposal_reason: Mapped[Optional[str]] = mapped_column(String(255))
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)

    @property
    def book_value(self) -> float:
        return round(money2(self.cost) - money2(self.accumulated_depreciation), 2)

    @property
    def depreciable_base(self) -> float:
        return round(max(0.0, money2(self.cost) - money2(self.salvage_value)), 2)


class AssetDepreciation(Base):
    """One row per asset per month — the proof that depreciation was never charged twice."""

    __tablename__ = "asset_depreciations"
    __table_args__ = (UniqueConstraint("asset_id", "period", name="uq_asset_depreciation_period"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("fixed_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)  # YYYY-MM
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    accumulated_after: Mapped[float] = mapped_column(Float, nullable=False)
    book_value_after: Mapped[float] = mapped_column(Float, nullable=False)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    posted_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)

    asset: Mapped["FixedAsset"] = relationship("FixedAsset", lazy="selectin")


# 37. Bank accounts & their statements (for reconciliation)
class BankAccount(Base):
    __tablename__ = "bank_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    bank_name: Mapped[Optional[str]] = mapped_column(String(120))
    account_number: Mapped[Optional[str]] = mapped_column(String(60))
    gl_code: Mapped[str] = mapped_column(String(20), default="1010", nullable=False)  # GL account
    opening_balance: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)


class BankStatementLine(Base):
    """A line as it appears on the bank statement, waiting to be matched to the books."""

    __tablename__ = "bank_statement_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bank_account_id: Mapped[int] = mapped_column(
        ForeignKey("bank_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    statement_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(String(255))
    reference: Mapped[Optional[str]] = mapped_column(String(80))
    deposit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    withdrawal: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    balance_after: Mapped[Optional[float]] = mapped_column(Float)
    # UNMATCHED | MATCHED | IGNORED
    status: Mapped[str] = mapped_column(String(20), default="UNMATCHED", nullable=False, index=True)
    matched_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("journal_lines.id", ondelete="SET NULL"))
    matched_by: Mapped[Optional[str]] = mapped_column(String(80))
    matched_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)


# 38. Daily cash session (الخزينة اليومية)
class CashSession(Base):
    """Opening float, every cash movement of the day, then the counted drawer at closing."""

    __tablename__ = "cash_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    session_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    shift: Mapped[Optional[str]] = mapped_column(String(40))
    opening_float: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    expected_cash: Mapped[Optional[float]] = mapped_column(Float)
    counted_cash: Mapped[Optional[float]] = mapped_column(Float)
    variance: Mapped[Optional[float]] = mapped_column(Float)
    # OPEN | CLOSED
    status: Mapped[str] = mapped_column(String(20), default="OPEN", nullable=False, index=True)
    opened_by: Mapped[str] = mapped_column(String(80), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    closed_by: Mapped[Optional[str]] = mapped_column(String(80))
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    notes: Mapped[Optional[str]] = mapped_column(Text)


def money2(value: float) -> float:
    """Local cent rounding for model properties (no float drift in book values)."""
    from pluto_scada.services.money import money

    return money(value)


# 39. Material_Lots — batch/lot traceability with expiry (FEFO)
class MaterialLot(Base):
    """One physical delivery of one material, with its own expiry date.

    Feed additives and oils degrade: consuming an expired premix silently ruins a whole
    production run. Every receipt therefore becomes a lot, consumption follows **FEFO**
    (first-expired, first-out), and an expired or quarantined lot can never be consumed.
    """

    __tablename__ = "material_lots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lot_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    supplier_id: Mapped[Optional[int]] = mapped_column(ForeignKey("suppliers.id", ondelete="SET NULL"))
    receipt_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("raw_material_receipts.id", ondelete="SET NULL"), index=True
    )
    received_qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    remaining_qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    production_date: Mapped[Optional[str]] = mapped_column(String(10))
    expiry_date: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    storage_location: Mapped[Optional[str]] = mapped_column(String(80))
    # ACTIVE | QUARANTINE | EXPIRED | EXHAUSTED
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)

    material: Mapped["Material"] = relationship("Material", lazy="selectin")
    supplier: Mapped[Optional["Supplier"]] = relationship("Supplier", lazy="selectin")


# 40. Stock_Reservations — material held for a specific work order
class StockReservation(Base):
    """Kilograms promised to a work order, so two orders can never plan the same bag."""

    __tablename__ = "stock_reservations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reservation_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    work_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("work_orders.id", ondelete="CASCADE"), index=True
    )
    lot_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_lots.id", ondelete="SET NULL"))
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    # ACTIVE | RELEASED | CONSUMED
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(String(255))
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    material: Mapped["Material"] = relationship("Material", lazy="selectin")


# 41. Sites — one database, several plants/branches
class Site(Base):
    """A physical plant/branch. Operational documents carry its id; the ledger stays global.

    This is *single-database multi-site*, not multi-tenancy: one chart of accounts, one audit
    trail, one ledger — several sites' work orders, receipts, deliveries, invoices and
    downtime events, each tagged and filterable by site.
    """

    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    address: Mapped[Optional[str]] = mapped_column(String(255))
    phone: Mapped[Optional[str]] = mapped_column(String(50))
    tax_id: Mapped[Optional[str]] = mapped_column(String(60))
    timezone: Mapped[Optional[str]] = mapped_column(String(60))
    currency: Mapped[str] = mapped_column(String(10), default="EGP", nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)


# 42. Downtime_Events — the availability half of OEE
class DowntimeEvent(Base):
    """A stop of the line or of one machine, with a reason and a duration.

    Without these rows OEE is a guess: availability is exactly the time the plant was
    supposed to run and did not. An unplanned stop longer than the configured threshold
    automatically opens a corrective maintenance record, so the loss becomes a work item
    instead of a line in a report nobody reads.
    """

    __tablename__ = "downtime_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    site_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sites.id", ondelete="SET NULL"), index=True)
    equipment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("equipment.id", ondelete="SET NULL"))
    line_code: Mapped[Optional[str]] = mapped_column(String(40))
    # PLANNED | UNPLANNED | SETUP | MATERIAL | QUALITY | NO_DEMAND
    category: Mapped[str] = mapped_column(String(20), default="UNPLANNED", nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    minutes: Mapped[Optional[float]] = mapped_column(Float)
    batch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("production_batches.id", ondelete="SET NULL"))
    work_order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_orders.id", ondelete="SET NULL"))
    maintenance_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("maintenance_records.id", ondelete="SET NULL")
    )
    source: Mapped[str] = mapped_column(String(20), default="MANUAL", nullable=False)
    recorded_by: Mapped[Optional[str]] = mapped_column(String(80))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)

    equipment: Mapped[Optional["Equipment"]] = relationship("Equipment", lazy="selectin")


# --------------------------------------------------------------------------- #
# 31-b. Toll Manufacturing (customer-owned raw materials)
#
# These tables are deliberately separate from the factory's own material, batch
# and stock tables. Customer material is a bailment: it is never an asset of the
# mill, never valued in inventory reports and never mixed with factory stock, so
# the mill's own costing and stock reports can never be polluted by it.
# --------------------------------------------------------------------------- #
class CustomerMaterial(Base):
    __tablename__ = "customer_materials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    # الخامة نفسها من جدول خامات المصنع — لا يوجد جدول خامات ثانٍ.
    # ما يُميَّز هنا هو *مِلكية الرصيد*: هذا الرصيد أمانة لهذا العميل لا مخزون المصنع.
    material_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("materials.id", ondelete="RESTRICT"), index=True
    )
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    spec: Mapped[Optional[str]] = mapped_column(String(255))
    unit: Mapped[str] = mapped_column(String(20), default="KG", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")


class CustomerMaterialReceipt(Base):
    __tablename__ = "customer_material_receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    receipt_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_material_id: Mapped[int] = mapped_column(
        ForeignKey("customer_materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    vehicle_number: Mapped[Optional[str]] = mapped_column(String(50))
    driver_name: Mapped[Optional[str]] = mapped_column(String(120))
    # 2.1.0 — الموازين كما قُرئت، لا تُعاد حسبة صافي فقط:
    #   قائم − فارغ = الصافي (qty_kg). تُخزَّن القراءتان ليُطابَق الإذن بالميزان لاحقاً.
    gross_weight_kg: Mapped[Optional[float]] = mapped_column(Float)
    tare_weight_kg: Mapped[Optional[float]] = mapped_column(Float)
    # سعر يعلنه العميل لخامته (اختياري). وجوده يعني أن تقييم أمانته رقم حقيقي لا تقديري.
    unit_price_per_kg: Mapped[Optional[float]] = mapped_column(Float)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    material: Mapped["CustomerMaterial"] = relationship("CustomerMaterial", lazy="selectin")


class CustomerRecipe(Base):
    __tablename__ = "customer_recipes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    batch_size_kg: Mapped[float] = mapped_column(Float, default=1000.0, nullable=False)
    # سعر التصنيع المتعاقد عليه لهذه التركيبة: جنيه لكل طن (يُحوَّل للكيلو عند الفاتورة)
    fee_per_ton: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # 2.0.0 — «التركيبة سنترال»: لا تُدخل تركيبة عميل يدوياً بعد اليوم. أي أمر تصنيع لدى الغير
    # يحمل نسخة مرجعية مشتقة من إصدار التركيبة القياسية، وهذان العمودان يثبتان أثر الإصدار للأبد.
    source_recipe_id: Mapped[Optional[int]] = mapped_column(Integer)
    source_version_no: Mapped[Optional[int]] = mapped_column(Integer)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")
    items: Mapped[list["CustomerRecipeItem"]] = relationship(
        "CustomerRecipeItem", lazy="selectin", cascade="all, delete-orphan"
    )


class CustomerRecipeItem(Base):
    __tablename__ = "customer_recipe_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_recipe_id: Mapped[int] = mapped_column(
        ForeignKey("customer_recipes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_material_id: Mapped[int] = mapped_column(
        ForeignKey("customer_materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    qty_per_batch_kg: Mapped[float] = mapped_column(Float, nullable=False)

    material: Mapped["CustomerMaterial"] = relationship("CustomerMaterial", lazy="selectin")


class TollWorkOrder(Base):
    __tablename__ = "toll_work_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    customer_recipe_id: Mapped[int] = mapped_column(
        ForeignKey("customer_recipes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    qty_required_kg: Mapped[float] = mapped_column(Float, nullable=False)
    qty_produced_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    fee_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # قرار التغطية وقت الإصدار لأوامر التصنيع لدى الغير:
    #   CUSTOMER_ONLY → أمانة العميل فقط، ويتوقف الخط عند نفادها
    #   PLANT_COVERS  → يغطي المصنع العجز من مخزونه ويُفوتر للعميل كخامة
    coverage_policy: Mapped[str] = mapped_column(String(30), default="CUSTOMER_ONLY", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="RELEASED", nullable=False, index=True)
    released_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)
    produced_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")
    recipe: Mapped["CustomerRecipe"] = relationship("CustomerRecipe", lazy="selectin")


class CustomerMaterialIssue(Base):
    __tablename__ = "customer_material_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    toll_work_order_id: Mapped[int] = mapped_column(
        ForeignKey("toll_work_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_material_id: Mapped[int] = mapped_column(
        ForeignKey("customer_materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    batch_ref: Mapped[Optional[str]] = mapped_column(String(60))
    qty_theoretical_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    qty_actual_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))

    material: Mapped["CustomerMaterial"] = relationship("CustomerMaterial", lazy="selectin")


class CustomerFinishedGoods(Base):
    """منتج تام ناتج عن تصنيع خامة عميل — **ملكيته للعميل** حتى التسليم.

    2.0.0: كل رقم إنتاج يجب أن يحمل مالكه. إنتاج المصنع يدخل مخزون المنتج التام؛ أما إنتاج
    تصنيع الغير فيقف هنا كأمانة، لا يُزيد مخزون المصنع ولا يظهر في تقارير مخزونه، ويُسلَّم
    للعميل بكميات جزئية مع سجل تسليمات موثّق.
    """

    __tablename__ = "customer_finished_goods"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    toll_work_order_id: Mapped[int] = mapped_column(
        ForeignKey("toll_work_orders.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    product_name: Mapped[str] = mapped_column(String(160), nullable=False)
    owner: Mapped[str] = mapped_column(String(20), default="CUSTOMER", nullable=False)
    qty_produced_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    qty_delivered_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    produced_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False)
    last_delivery_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")
    deliveries: Mapped[list["CustomerFinishedDelivery"]] = relationship(
        "CustomerFinishedDelivery", lazy="selectin", cascade="all, delete-orphan"
    )

    @property
    def qty_remaining_kg(self) -> float:
        return round(float(self.qty_produced_kg or 0.0) - float(self.qty_delivered_kg or 0.0), 3)


class CustomerFinishedDelivery(Base):
    """تسليم منتج تام مملوك للعميل — أثر لا يُحذف، والكمية لا تتجاوز المتبقي."""

    __tablename__ = "customer_finished_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_finished_id: Mapped[int] = mapped_column(
        ForeignKey("customer_finished_goods.id", ondelete="CASCADE"), nullable=False, index=True
    )
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    delivered_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))


class TollFeeInvoice(Base):
    __tablename__ = "toll_fee_invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    toll_work_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("toll_work_orders.id", ondelete="SET NULL"), index=True
    )
    invoice_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    fee_per_kg: Mapped[float] = mapped_column(Float, nullable=False)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    paid_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="CREDIT", nullable=False)
    # FEE = أجرة تصنيع فقط · MATERIAL = خامة سُحبت من مخزون المصنع وحُسبت على العميل
    kind: Mapped[str] = mapped_column(String(20), default="FEE", nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")


class TollMaterialSupply(Base):
    """خامة سُحبت من مخزون المصنع لتغطية عجز خامة العميل — تُخصم من مخزننا وتُفوتر عليه."""

    __tablename__ = "toll_material_supplies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    toll_work_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("toll_work_orders.id", ondelete="SET NULL"), index=True
    )
    customer_material_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("customer_materials.id", ondelete="SET NULL"), index=True
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=False, index=True)
    qty_kg: Mapped[float] = mapped_column(Float, nullable=False)
    unit_price_per_kg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    inventory_txn_id: Mapped[Optional[int]] = mapped_column(Integer)
    invoice_id: Mapped[Optional[int]] = mapped_column(ForeignKey("toll_fee_invoices.id", ondelete="SET NULL"))
    supplied_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))

    material: Mapped["Material"] = relationship("Material", lazy="selectin")


class TollCollection(Base):
    """تحصيل من عميل تصنيع: تاريخ وطريقة ومبلغ — ويُوزَّع تلقائياً على أقدم الفواتير المفتوحة."""

    __tablename__ = "toll_collections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    allocated_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    method: Mapped[str] = mapped_column(String(20), default="CASH", nullable=False)
    reference: Mapped[Optional[str]] = mapped_column(String(80))
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text)
    # صورة إشعار التحويل/الشيك (تُخزَّن على القرص ويُحفظ مسارها هنا)
    attachment_name: Mapped[Optional[str]] = mapped_column(String(200))
    attachment_path: Mapped[Optional[str]] = mapped_column(String(400))
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    created_by: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship("Customer", lazy="selectin")


class TollFeePayment(Base):
    __tablename__ = "toll_fee_payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("toll_fee_invoices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(20), default="CASH", nullable=False)
    reference: Mapped[Optional[str]] = mapped_column(String(80))
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, nullable=False, index=True)
    paid_by: Mapped[Optional[str]] = mapped_column(String(80))
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    collection_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("toll_collections.id", ondelete="SET NULL"), index=True
    )


# ==========================================================================
# 43. Expenses — المصروفات (رواتب، صيانة خارجية، وكل ما يُخصم من الإيرادات)
# --------------------------------------------------------------------------
# كل مصروف يُرحَّل قيداً مزدوجاً: مدين حساب المصروف (5xxx) ودائن الخزينة/البنك
# أو الموردين (مستحق). لذلك يظهر تلقائياً في قائمة الأرباح والخسائر، ويُخصم من
# إيرادات نفس الفترة — بلا أي حساب موازٍ خارج الدفتر.
# ==========================================================================
class ExpenseCategory(Base):
    """تصنيف المصروف — كل تصنيف مرتبط بحساب في دليل الحسابات.

    التصنيفات النظامية (is_system=True) تُزرع تلقائياً ولا تُحذف، ويمكن إضافة
    تصنيفات خاصة بالمصنع (مثلاً «مصاريف ترخيص» أو «مكافآت») بحساب مصروف مناسب.
    """

    __tablename__ = "expense_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(160), nullable=False)
    name_en: Mapped[Optional[str]] = mapped_column(String(160))
    # SALARY | MAINTENANCE | UTILITY | TRANSPORT | RENT | ADMIN | SALES | GOV | SPARE_PARTS | OTHER
    kind: Mapped[str] = mapped_column(String(30), default="OTHER", nullable=False)
    account_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # تصنيف محسوب آلياً من حركات المخزن (قطع الغيار) ولا يُدخل يدوياً
    is_derived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class Employee(Base):
    """بيانات الموظف اللازمة لتشغيل مسير الرواتب الشهري.

    لا علاقة له بجدول المستخدمين (users): الموظف قد يكون عاملاً على الخط بلا
    حساب دخول للنظام، والمستخدم قد يكون مديراً بلا راتب مسجَّل هنا.
    """

    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name_ar: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    job_title: Mapped[Optional[str]] = mapped_column(String(120))
    department: Mapped[Optional[str]] = mapped_column(String(120))
    phone: Mapped[Optional[str]] = mapped_column(String(40))
    basic_salary: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    allowances: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    insurance_deduction: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    hired_on: Mapped[Optional[str]] = mapped_column(String(10))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    @property
    def gross_salary(self) -> float:
        return round(float(self.basic_salary or 0.0) + float(self.allowances or 0.0), 2)

    @property
    def net_salary(self) -> float:
        return round(self.gross_salary - float(self.insurance_deduction or 0.0), 2)


class Expense(Base):
    """مستند مصروف واحد — تاريخ، تصنيف، مبلغ، طريقة السداد، والمستفيد.

    amount   = القيمة المحاسبية المحمَّلة على حساب المصروف (للراتب: الإجمالي).
    tax      = ضريبة مدخلات (إن وُجدت) تُقيَّد على حساب 1300.
    deduction= استقطاعات تُخصم من المدفوع (تأمينات/جزاءات) وتُقيَّد التزاماً.
    total    = amount + tax.
    صافي المدفوع = total - deduction.
    """

    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expense_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    expense_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("expense_categories.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    deduction_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # CASH | BANK | ACCRUAL (مستحق لم يُدفع بعد)
    payment_method: Mapped[str] = mapped_column(String(20), default="CASH", nullable=False)
    beneficiary: Mapped[Optional[str]] = mapped_column(String(180))
    supplier_id: Mapped[Optional[int]] = mapped_column(ForeignKey("suppliers.id", ondelete="SET NULL"))
    employee_id: Mapped[Optional[int]] = mapped_column(ForeignKey("employees.id", ondelete="SET NULL"))
    # شهر الاستحقاق (YYYY-MM) — للرواتب والإيجارات والمرافق المتكررة
    period_month: Mapped[Optional[str]] = mapped_column(String(7), index=True)
    reference: Mapped[Optional[str]] = mapped_column(String(120))
    description: Mapped[Optional[str]] = mapped_column(Text)
    # POSTED | CANCELLED (الإلغاء = قيد عكسي، ولا يُحذف المستند من التاريخ)
    status: Mapped[str] = mapped_column(String(20), default="POSTED", nullable=False, index=True)
    journal_entry_id: Mapped[Optional[int]] = mapped_column(Integer)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    cancelled_by: Mapped[Optional[str]] = mapped_column(String(80))
    cancel_reason: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    category: Mapped["ExpenseCategory"] = relationship("ExpenseCategory", lazy="selectin")


# حدود وسرعات التنسيب لكل خزان (DTS1) — مصدر الحقيقة في SCADA، تُبثّ للـPLC في DB3
class DoseTankSetting(Base):
    __tablename__ = "dose_tank_settings"

    tank_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    medium_g: Mapped[int] = mapped_column(Integer, nullable=False)
    slow_g: Mapped[int] = mapped_column(Integer, nullable=False)
    flight_g: Mapped[int] = mapped_column(Integer, nullable=False)
    tolerance_g: Mapped[int] = mapped_column(Integer, nullable=False)
    err_low_g: Mapped[int] = mapped_column(Integer, nullable=False, default=-10000)
    err_high_g: Mapped[int] = mapped_column(Integer, nullable=False, default=10000)
    corr_max_g: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by: Mapped[Optional[str]] = mapped_column(String(80))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class ProcessSetting(Base):
    __tablename__ = "process_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dump_open_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=20000)
    dump_close_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=10000)
    dump_cycles: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    updated_by: Mapped[Optional[str]] = mapped_column(String(80))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
