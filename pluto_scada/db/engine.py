"""SQLite WAL Engine, Session Factory, and Schema Migration Runner."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from pluto_scada.config import DB_PATH, DEFAULT_PLC_IP, DEFAULT_PLC_PORT


class Base(DeclarativeBase):
    pass


def build_sqlite_engine(db_file: Path | None = None) -> Engine:
    target = db_file or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{target.as_posix()}"
    eng = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 15},
        future=True,
    )

    @event.listens_for(eng, "connect")
    def _configure_sqlite(dbapi_conn, _conn_record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("PRAGMA busy_timeout=10000;")
        cur.close()

    return eng


engine: Engine = build_sqlite_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)


def reconfigure_engine(db_file: Path) -> None:
    """Rebind global engine & SessionLocal (used by isolated test suites and DB restore)."""
    global engine, SessionLocal
    try:
        engine.dispose()
    except Exception:
        pass
    engine = build_sqlite_engine(db_file)
    SessionLocal.configure(bind=engine)


@contextmanager
def db_session() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _ensure_column(conn, table: str, column: str, ddl_type: str) -> bool:
    """Add a column to an existing SQLite table when it is missing (idempotent)."""
    cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}
    if column in cols:
        return False
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"))
    return True


def run_schema_migrations(target_engine: Engine | None = None) -> int:
    """Create tables and apply idempotent versioned schema migrations."""
    from pluto_scada.db import models  # noqa: F401

    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )
        )
        cur_ver = conn.execute(text("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")).scalar() or 0
        migrations = [
            (1, "Initial 31-table industrial SCADA & MES schema with WAL mode and FK constraints"),
            (2, "Historian pipeline state persistence & simulation segregation indexes"),
            (3, "Admin credential escrow columns (password_vault, password_changed_at) on users"),
            (4, "PLC command event journal indexes"),
            (5, f"PLC endpoint corrected to the installed controller at {DEFAULT_PLC_IP}:{DEFAULT_PLC_PORT}"),
            (6, "Spare parts & maintenance log, sales invoices/payments/returns, additive dosing snapshot"),
            (7, "Work-order technician & issuer, per-batch manual additive data entry, auto document codes"),
            (8, "Manual additive stock posting flags and batch weight data-quality flag"),
            (9, "Double-entry general ledger, supplier payments, VAT columns and batch costing"),
            (10, "Tamper-evident audit hash chain, append-only DB guards and fiscal period close"),
            (11, "Finished-goods movement ledger, credit limits, line discounts, delivery-invoice link"),
            (12, "Purchase orders, supplier invoices and the three-way match receipt links"),
            (13, "Fixed assets & monthly depreciation, bank accounts & statements, daily cash sessions"),
            (14, "Material lots with shelf life (FEFO) and stock reservations for work orders"),
            (15, "Multi-site scoping, downtime events and equipment runtime since last maintenance"),
            (16, "Weighbridge driver name on receipts; human-readable document references"),
            (17, "Toll manufacturing: customer-owned materials, customer recipes, tranche work orders and fees"),
            (18, "Toll on the single material master: ownership balances, plant-supply invoicing, recipe pricing, collections"),
            (19, "Journal entries are reversed, never deleted: reversal link, who, when and why"),
            (
                20,
                "Recipe costing: manufacturing cost per ton, material price history, "
                "work-order cost freeze and invoice cost snapshot",
            ),
            (
                21,
                "Expenses module: expense categories & documents, employees & monthly payroll, "
                "spare-parts consumption and spare-parts inventory accounts (1215/2200/5110…5190)",
            ),
            (
                22,
                "Oil dosing by liters with pump calibration, raw-material silo on the work order "
                "and the manual-addition weight tolerance setting",
            ),
            (
                23,
                "Recipe-derived work-order weights: scale setpoint (silo only) and manual-addition "
                "weight carried on the order for the PLC verification gate",
            ),
            (
                24,
                "Dosing types follow the material master so oil and manual additives are never "
                "counted as silo material",
            ),
            (
                25,
                "One explicit coverage decision per work order: plant orders check stock or stop "
                "at stock end; toll orders use the customer trust only or let the plant cover the "
                "shortfall and invoice it",
            ),
            (
                26,
                "Central recipe registry: toll orders carry a versioned snapshot derived from the "
                "standard approved recipe, so no customer-specific recipe needs to be entered",
            ),
            (
                27,
                "Toll material statement: weighbridge readings and the declared price are stored on "
                "the customer trust receipt, so a single-material statement can show scales, "
                "vehicles and a real (not fabricated) value",
            ),
            (
                28,
                "No back door: the reversible password vault column is destroyed, scrypt hashing and "
                "the forced-change-on-reset flag replace it",
            ),
            (
                29,
                "Monotonic password version per account: every reset invalidates that account's "
                "existing session tokens immediately (same-second resets included)",
            ),
            (
                30,
                "Batch↔work-order dispatch traceability: frozen dispatch context on the work "
                "order (remaining batches + PLC writes) copied onto each produced batch, "
                "plus wider data-quality flag column for multi-flag batches",
            ),
            (
                31,
                "Material pricing policy: pricing_policy stored on recipe versions and work "
                "orders (empty = follow the system pricing_policy setting)",
            ),
            (
                32,
                "Sale lines carry a unit (KG / قطعة / لتر): items sold by piece no longer print "
                "under a kilogram heading, and quantities are rendered with their own unit",
            ),
        ]
        for ver, desc in migrations:
            if ver > cur_ver:
                if ver == 5:
                    # One-time correction of the factory placeholder address (192.168.0.250)
                    # to the controller actually installed on the line.
                    conn.execute(
                        text(
                            "UPDATE plc_configurations SET ip_address = :new_ip, tcp_port = :port "
                            "WHERE ip_address = '192.168.0.250'"
                        ),
                        {"new_ip": DEFAULT_PLC_IP, "port": DEFAULT_PLC_PORT},
                    )
                if ver == 6:
                    _ensure_column(conn, "batch_consumption", "dosing_type", "VARCHAR(30)")
                    _ensure_column(
                        conn, "finished_products", "sales_status", "VARCHAR(30) NOT NULL DEFAULT 'IN_STOCK'"
                    )
                if ver == 7:
                    _ensure_column(conn, "work_orders", "technician_name", "VARCHAR(120)")
                    _ensure_column(conn, "work_orders", "issued_by_role", "VARCHAR(60)")
                if ver == 8:
                    _ensure_column(conn, "batch_manual_additions", "inventory_posted", "BOOLEAN NOT NULL DEFAULT 0")
                    _ensure_column(conn, "batch_manual_additions", "inventory_txn_id", "INTEGER")
                    _ensure_column(conn, "production_batches", "data_quality_flag", "VARCHAR(40)")
                if ver == 11:
                    _ensure_column(conn, "customers", "credit_limit", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "delivery_orders", "sales_invoice_id", "INTEGER")
                    _ensure_column(conn, "sales_invoice_items", "discount", "FLOAT NOT NULL DEFAULT 0")
                    _install_unique_names(conn)
                if ver == 14:
                    _ensure_column(conn, "materials", "shelf_life_days", "INTEGER NOT NULL DEFAULT 0")
                    _ensure_column(conn, "batch_consumption", "lot_breakdown", "VARCHAR(255)")
                if ver == 18:
                    _ensure_column(conn, "customers", "customer_type", "VARCHAR(30) NOT NULL DEFAULT 'RETAIL'")
                    _ensure_column(conn, "customers", "payment_terms_days", "INTEGER NOT NULL DEFAULT 0")
                    _ensure_column(conn, "customer_materials", "material_id", "INTEGER")
                    _ensure_column(conn, "customer_recipes", "fee_per_ton", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "toll_fee_invoices", "kind", "VARCHAR(20) NOT NULL DEFAULT 'FEE'")
                    _ensure_column(conn, "toll_fee_invoices", "note", "TEXT")
                    _ensure_column(conn, "toll_fee_payments", "collection_id", "INTEGER")
                    # ربط أمانة الخامات بجدول الخامات الموحّد بالاسم (لمن أنشأها قبل الترحيل)
                    conn.execute(
                        text(
                            "UPDATE customer_materials SET material_id = ("
                            " SELECT m.id FROM materials m"
                            " WHERE lower(trim(m.name)) = lower(trim(customer_materials.name)) LIMIT 1)"
                            " WHERE material_id IS NULL"
                        )
                    )
                    conn.execute(
                        text(
                            "UPDATE customers SET customer_type = 'TOLL' WHERE id IN "
                            "(SELECT customer_id FROM customer_materials)"
                        )
                    )
                if ver == 19:
                    # القيد العكسي يُشتق من القيد نفسه (reference + source_type) — الدفتر يبقى append-only
                    conn.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS ix_journal_reversal_ref "
                            "ON journal_entries (reference, source_type)"
                        )
                    )

                if ver == 20:
                    _ensure_column(conn, "recipes", "manufacturing_cost_per_ton", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "recipe_versions", "manufacturing_cost_per_ton", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "work_orders", "cost_per_kg", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "work_orders", "cost_per_ton", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "work_orders", "cost_snapshot_json", "TEXT")
                    _ensure_column(conn, "work_orders", "cost_snapshot_at", "DATETIME")
                    _ensure_column(conn, "sales_invoice_items", "unit_cost_snapshot", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "sales_invoice_items", "cost_total", "FLOAT NOT NULL DEFAULT 0")
                    # الفواتير القديمة: نجمد تكلفتها من تكلفة الدفعة المنتجة المعروفة الآن،
                    # حتى تصبح ربحية كل بيع سابق ثابتة لا تتأثر بأي تحديث سعر قادم.
                    conn.execute(
                        text(
                            "UPDATE sales_invoice_items SET "
                            "  unit_cost_snapshot = COALESCE((SELECT fp.unit_cost_per_kg FROM finished_products fp "
                            "    WHERE fp.id = sales_invoice_items.finished_product_id), 0), "
                            "  cost_total = ROUND(sales_invoice_items.qty_kg * COALESCE((SELECT fp.unit_cost_per_kg "
                            "    FROM finished_products fp WHERE fp.id = sales_invoice_items.finished_product_id), 0), 2) "
                            "WHERE (unit_cost_snapshot IS NULL OR unit_cost_snapshot = 0) "
                            "  AND finished_product_id IS NOT NULL"
                        )
                    )
                if ver == 16:
                    _ensure_column(conn, "raw_material_receipts", "driver_name", "VARCHAR(120)")
                if ver == 15:
                    _ensure_column(
                        conn,
                        "equipment",
                        "operating_seconds_at_last_maintenance",
                        "INTEGER NOT NULL DEFAULT 0",
                    )
                    for table in (
                        "work_orders",
                        "sales_invoices",
                        "raw_material_receipts",
                        "delivery_orders",
                        "production_batches",
                    ):
                        _ensure_column(conn, table, "site_id", "INTEGER")
                    conn.execute(
                        text(
                            "UPDATE equipment SET operating_seconds_at_last_maintenance = operating_seconds_sim "
                            "WHERE operating_seconds_at_last_maintenance = 0 AND operating_seconds_sim > 0"
                        )
                    )
                if ver == 12:
                    _ensure_column(conn, "raw_material_receipts", "purchase_order_id", "INTEGER")
                    _ensure_column(conn, "raw_material_receipts", "purchase_order_item_id", "INTEGER")
                if ver == 10:
                    if _ensure_column(conn, "audit_logs", "prev_hash", "VARCHAR(64)"):
                        pass
                    _ensure_column(conn, "audit_logs", "entry_hash", "VARCHAR(64)")
                    # Legacy rows predate the chain: seal them now, before the append-only
                    # triggers are installed, so the trail is verifiable from day one.
                    _backfill_audit_chain(conn)
                if ver == 9:
                    _ensure_column(conn, "sales_invoices", "tax_rate", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "sales_invoices", "tax_amount", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "finished_products", "cost_total", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "finished_products", "unit_cost_per_kg", "FLOAT NOT NULL DEFAULT 0")
                if ver == 3:
                    _ensure_column(conn, "users", "password_vault", "VARCHAR(1024)")
                    _ensure_column(conn, "users", "password_changed_at", "DATETIME")
                if ver == 31:
                    _ensure_column(
                        conn, "recipe_versions", "pricing_policy", "VARCHAR(20) NOT NULL DEFAULT ''"
                    )
                    _ensure_column(
                        conn, "work_orders", "pricing_policy", "VARCHAR(20) NOT NULL DEFAULT ''"
                    )
                if ver == 29:
                    _ensure_column(conn, "users", "password_version", "INTEGER NOT NULL DEFAULT 0")
                    # كل رمز قائم قبل الترقية يبقى صالحاً حتى أول تغيير لكلمة المرور
                    conn.execute(text("UPDATE users SET password_version = COALESCE(password_version, 0)"))
                if ver == 28:
                    # 2.2.0 — إتلاف الخزنة القابلة للفك: العمود نفسه يُحذف من الملف.
                    # من كان يملك نسخة احتياطية قديمة يجب أن يعتبرها مكشوفة ويغيّر كلمات المرور.
                    conn.execute(text("UPDATE users SET password_vault = NULL"))
                    try:
                        conn.execute(text("ALTER TABLE users DROP COLUMN password_vault"))
                    except Exception:
                        # SQLite أقدم من 3.35: نُبقي العمود فارغاً إلى الأبد بدل النص المشفَّر
                        pass
                    _ensure_column(
                        conn, "users", "must_change_password", "BOOLEAN NOT NULL DEFAULT 0"
                    )
                    _ensure_column(conn, "users", "password_reset_at", "DATETIME")
                    _ensure_column(conn, "users", "password_reset_by", "VARCHAR(60)")
                if ver == 30:
                    _ensure_column(conn, "work_orders", "plc_dispatch_context", "TEXT")
                    _ensure_column(conn, "production_batches", "dispatch_token", "VARCHAR(80)")
                    _ensure_column(conn, "production_batches", "dispatch_context_json", "TEXT")
                    try:
                        conn.execute(text("ALTER TABLE production_batches ALTER COLUMN data_quality_flag TYPE VARCHAR(120)"))
                    except Exception:
                        pass  # SQLite لا يفرض طول VARCHAR — التوسعة للأنظمة الأخرى فقط
                if ver == 32:
                    # الأصناف التي تُباع بالعدد (قطعة/لتر/متر)، لا بالكيلو.
                    # `sales_invoice_items` كانت بلا عمود وحدة، وكل سطر يُفترض كجماً في
                    # العناوين والتقارير. الافتراضي KG يحافظ على سلوك كل البيانات القائمة.
                    _ensure_column(conn, "sales_invoice_items", "unit", "VARCHAR(20) NOT NULL DEFAULT 'KG'")
                    _ensure_column(conn, "sales_return_items", "unit", "VARCHAR(20) NOT NULL DEFAULT 'KG'")
                    # أجرة الفني/الورشة على أمر الصيانة — بند تكلفة مستقل عن قطع الغيار
                    _ensure_column(conn, "maintenance_records", "labor_cost", "FLOAT NOT NULL DEFAULT 0")
                if ver == 27:
                    # كشف خامة واحدة: قراءتا الميزان والسعر المعلن تُحفظ على إذن الأمانة نفسه
                    _ensure_column(conn, "customer_material_receipts", "gross_weight_kg", "FLOAT")
                    _ensure_column(conn, "customer_material_receipts", "tare_weight_kg", "FLOAT")
                    _ensure_column(conn, "customer_material_receipts", "unit_price_per_kg", "FLOAT")
                if ver == 26:
                    # أثر التركيبة القياسية على نسخة أمر الغير — لا إدخال تركيبة عميل بعد اليوم
                    _ensure_column(conn, "customer_recipes", "source_recipe_id", "INTEGER")
                    _ensure_column(conn, "customer_recipes", "source_version_no", "INTEGER")
                if ver == 25:
                    # القرار يُخزَّن على الأمر نفسه، فلا يُترك لتقدير المشغّل لحظة التشغيل
                    _ensure_column(conn, "work_orders", "coverage_policy", "TEXT NOT NULL DEFAULT 'CHECK_STOCK'")
                    _ensure_column(
                        conn, "toll_work_orders", "coverage_policy", "TEXT NOT NULL DEFAULT 'CUSTOMER_ONLY'"
                    )
                if ver == 24:
                    # خامات معلَّمة «زيت/سائل» أو «إضافة يدوية دقيقة» في بطاقة الأصناف تُصحَّح
                    # في كل إصدارات التركيبات القائمة — بدون إعادة إدخال أي تركيبة.
                    conn.execute(
                        text(
                            "UPDATE recipe_items SET dosing_type = 'OIL_PUMP' WHERE material_id IN "
                            "(SELECT id FROM materials WHERE is_oil_liquid = 1) "
                            "AND COALESCE(dosing_type, '') <> 'OIL_PUMP'"
                        )
                    )
                    conn.execute(
                        text(
                            "UPDATE recipe_items SET dosing_type = 'MANUAL_ADD' WHERE material_id IN "
                            "(SELECT id FROM materials WHERE is_manual_micro = 1 AND is_oil_liquid = 0) "
                            "AND COALESCE(dosing_type, 'AUTO_HOPPER') = 'AUTO_HOPPER'"
                        )
                    )
                if ver == 23:
                    _ensure_column(conn, "work_orders", "raw_weight_kg", "FLOAT NOT NULL DEFAULT 0")
                    _ensure_column(conn, "work_orders", "manual_add_kg", "FLOAT NOT NULL DEFAULT 0")
                    # الأوامر القديمة: وزن الميزان = وزن الباتشة (لا توجد إضافات مسجّلة عليها)
                    conn.execute(
                        text(
                            "UPDATE work_orders SET raw_weight_kg = batch_size_kg "
                            "WHERE raw_weight_kg = 0 OR raw_weight_kg IS NULL"
                        )
                    )
                if ver == 22:
                    # الصومعة التي تُغذّى منها الخامة الخام + كمية الزيت باللتر لأمر التشغيل
                    _ensure_column(conn, "work_orders", "silo_no", "INTEGER NOT NULL DEFAULT 1")
                    _ensure_column(conn, "work_orders", "oil_liters", "FLOAT NOT NULL DEFAULT 0")
                    # إعدادات معايرة طلمبة الزيت (للمهندس فقط — غير قابلة لتعديل المشغّل)
                    for key, (value, vtype, desc) in (
                        ("oil_pump_lps", ("1.00", "FLOAT", "معدل طلمبة الزيت (لتر/ثانية) — شهادة المعايرة")),
                        ("oil_start_delay_s", ("20", "INT", "تأخير بدء رش الزيت بعد بدء الخلط (ثانية)")),
                        ("oil_density_kg_l", ("0.92", "FLOAT", "كثافة الزيت كجم/لتر لتحويل الوزن إلى لترات")),
                        (
                            "manual_add_tolerance_kg",
                            ("2.00", "FLOAT", "تسامح تحقق الإضافة اليدوية (± كجم)"),
                        ),
                    ):
                        exists = conn.execute(
                            text("SELECT 1 FROM system_settings WHERE key = :k"), {"k": key}
                        ).fetchone()
                        if not exists:
                            conn.execute(
                                text(
                                    "INSERT INTO system_settings "
                                    "(key, value, value_type, description_ar, updated_by, updated_at) "
                                    "VALUES (:k, :v, :t, :d, 'system', CURRENT_TIMESTAMP)"
                                ),
                                {"k": key, "v": value, "t": vtype, "d": desc},
                            )
                conn.execute(
                    text("INSERT INTO schema_migrations (version, description) VALUES (:v, :d)"),
                    {"v": ver, "d": desc},
                )
        _install_append_only_guards(conn)
        return int(conn.execute(text("SELECT MAX(version) FROM schema_migrations")).scalar() or 0)


# --------------------------------------------------------------------------- #
# Duplicate-name guards
# --------------------------------------------------------------------------- #
def _install_unique_names(conn) -> list[str]:
    """Reject duplicate material / customer names — but only where the data is already clean.

    A plant that already has duplicates keeps working; the migration installs no index and the
    duplicate report tells the admin exactly what to merge first.
    """
    installed: list[str] = []
    for table, label in (("materials", "material"), ("customers", "customer"), ("suppliers", "supplier")):
        try:
            dup = conn.execute(
                text(
                    f"SELECT lower(trim(name)) AS n, COUNT(*) FROM {table} "
                    "GROUP BY lower(trim(name)) HAVING COUNT(*) > 1 LIMIT 1"
                )
            ).fetchone()
            if dup is not None:
                continue
            conn.execute(
                text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{table}_name_ci "
                    f"ON {table} (lower(trim(name)))"
                )
            )
            installed.append(table)
        except Exception:
            continue
    return installed


# --------------------------------------------------------------------------- #
# Audit chain backfill
# --------------------------------------------------------------------------- #
def _backfill_audit_chain(conn) -> int:
    """Compute prev_hash/entry_hash for audit rows written before version 10."""
    from pluto_scada.services.audit_service import GENESIS_HASH, compute_hash

    rows = conn.execute(
        text(
            "SELECT id, username, user_role, action, entity_type, entity_id, old_value, new_value, "
            "source, created_at, entry_hash FROM audit_logs ORDER BY id"
        )
    ).fetchall()
    prev = GENESIS_HASH
    sealed = 0
    for row in rows:
        if row[10]:
            prev = row[10]
            continue
        raw_stamp = row[9]
        try:
            from datetime import datetime as _dt

            stamp = _dt.fromisoformat(str(raw_stamp).replace("T", " "))
        except Exception:
            stamp = None
        digest = compute_hash(
            prev_hash=prev,
            username=row[1],
            user_role=row[2],
            action=row[3],
            entity_type=row[4],
            entity_id=row[5],
            old_value=row[6],
            new_value=row[7],
            source=row[8],
            created_at=stamp,
        )
        conn.execute(
            text("UPDATE audit_logs SET prev_hash = :p, entry_hash = :h WHERE id = :i"),
            {"p": prev, "h": digest, "i": row[0]},
        )
        prev = digest
        sealed += 1
    return sealed


# --------------------------------------------------------------------------- #
# Append-only database guards
# --------------------------------------------------------------------------- #
# supplier_payments is deliberately excluded: its journal_entry_id link is written one
# statement after the insert, inside the same transaction.
_APPEND_ONLY_TABLES = ("audit_logs", "journal_entries", "journal_lines")


def _install_append_only_guards(conn) -> None:
    """Reject UPDATE/DELETE on the audit trail and the general ledger at the DB level.

    Application code never edits these rows — corrections are reversing entries — so an
    UPDATE can only come from a manual sqlite3 session or a tampered script, and is
    blocked here. Restores replace the whole database file and are unaffected.
    """
    for table in _APPEND_ONLY_TABLES:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                text(
                    f"""
                    CREATE TRIGGER IF NOT EXISTS trg_{table}_no_{op.lower()}
                    BEFORE {op} ON {table}
                    BEGIN
                        SELECT RAISE(ABORT, '{table} is append-only: {op} is forbidden (audit/ledger history)');
                    END;
                    """
                )
            )
