"""Idempotent Database Bootstrapper for Roles, Permissions, PLC Tag Catalog, Equipment, Shifts & Settings."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from pluto_scada.timeutil import local_now
from pluto_scada.config import DEFAULT_PLC_IP, DEFAULT_PLC_PORT
from pluto_scada.db.engine import db_session, run_schema_migrations
from pluto_scada.db.models import (
    SparePartCategory,
    Equipment,
    MaterialCategory,
    Operator,
    Permission,
    PLCConfiguration,
    PLCTagMapping,
    Role,
    Shift,
    SystemSetting,
    User,
)
from pluto_scada.plc.tag_catalog import load_verified_tag_specs
from pluto_scada.security import PERMISSIONS, ROLE_DEFINITIONS, hash_password, verify_password

DEFAULT_EQUIPMENT: list[dict] = [
    {
        "code": "EQ-SAQ-MEZ",
        "name_ar": "ساقية رفع الخامة للميزان",
        "name_en": "Scale Feeding Elevator",
        "equipment_type": "MOTOR",
        "plc_run_tag": "Q_SAQ_MEZ",
        "plc_fault_tag": "ALM_L_SQMZ",
        "plc_manual_sw_tag": "SW_SAQ_MEZ",
        "plc_interlock_tag": "MAN_OK_SQMZ",
        "maintenance_interval_hours": 500.0,
    },
    {
        "code": "EQ-SCALE",
        "name_ar": "نظام وحلة الميزان الإلكتروني (BST106-M60S)",
        "name_en": "Electronic Weighing Hopper",
        "equipment_type": "SCALE",
        "plc_run_tag": "WT_IS_STABLE",
        "plc_fault_tag": "ALM_MB_SCALE",
        "plc_manual_sw_tag": "ZERO_SCL_BTN",
        "plc_interlock_tag": "BCH_ZERO_OK",
        "maintenance_interval_hours": 1000.0,
    },
    {
        "code": "EQ-GATE-MEZ",
        "name_ar": "بوابة تفريغ الميزان إلى الخلاط",
        "name_en": "Weighing Hopper Discharge Gate",
        "equipment_type": "VALVE",
        "plc_run_tag": "Q_GATE_MEZ",
        "plc_fault_tag": "ALM_DUMP_TMO",
        "plc_manual_sw_tag": "SW_GATE_MEZ",
        "plc_interlock_tag": "MAN_OK_GATE",
        "maintenance_interval_hours": 750.0,
    },
    {
        "code": "EQ-MIXER",
        "name_ar": "محرك الخلاط الرئيسي",
        "name_en": "Main Feed Mixer",
        "equipment_type": "MOTOR",
        "plc_run_tag": "Q_MIXER",
        "plc_fault_tag": "ALM_L_MIX",
        "plc_manual_sw_tag": "SW_MIXER",
        "plc_interlock_tag": "MAN_OK_MIX",
        "maintenance_interval_hours": 600.0,
    },
    {
        "code": "EQ-OIL-PMP",
        "name_ar": "مضخة ضخ الزيت الموقوتة للخلاط",
        "name_en": "Mixer Oil Injection Pump",
        "equipment_type": "PUMP",
        "plc_run_tag": "Q_OIL_PMP",
        "plc_fault_tag": "ALM_L_OIL",
        "plc_manual_sw_tag": "SW_OIL_PMP",
        "plc_interlock_tag": "MAN_OK_OIL",
        "maintenance_interval_hours": 400.0,
    },
    {
        "code": "EQ-GATE-MIX",
        "name_ar": "بوابة تفريغ الخلاط النيوماتيك",
        "name_en": "Pneumatic Mixer Discharge Gate",
        "equipment_type": "VALVE",
        "plc_run_tag": "Q_GATE_MIX",
        "plc_fault_tag": None,
        "plc_manual_sw_tag": "SW_GATE_MIX",
        "plc_interlock_tag": "MAN_OK_MXG",
        "maintenance_interval_hours": 750.0,
    },
    {
        "code": "EQ-SC-MIX",
        "name_ar": "بريمة التفريغ تحت الخلاط",
        "name_en": "Under-Mixer Discharge Auger",
        "equipment_type": "MOTOR",
        "plc_run_tag": "Q_SC_MIX",
        "plc_fault_tag": "ALM_L_SCMX",
        "plc_manual_sw_tag": "SW_SC_MIX",
        "plc_interlock_tag": "MAN_OK_SCMX",
        "maintenance_interval_hours": 500.0,
    },
    {
        "code": "EQ-SAQ-FIN",
        "name_ar": "ساقية رفع المنتج النهائي",
        "name_en": "Finished Product Elevator",
        "equipment_type": "MOTOR",
        "plc_run_tag": "Q_SAQ_FIN",
        "plc_fault_tag": "ALM_L_SQFN",
        "plc_manual_sw_tag": "SW_SAQ_FIN",
        "plc_interlock_tag": "MAN_OK_SQFN",
        "maintenance_interval_hours": 500.0,
    },
]

DEFAULT_SYSTEM_SETTINGS: list[tuple[str, str, str, str]] = [
    # بيانات المصنع تُدخَل يدوياً من شاشة «إعدادات النظام → بيانات المصنع والترويسة».
    # تُترك فارغة عمداً: لا نكتب بيانات مصنع لم يكتبها صاحب المصنع.
    ("factory_name_ar", "", "STR", "اسم المصنع بالعربية كما يظهر في ترويسة كل الأوراق (فارغ = «المصنع» — وهو الاسم الوحيد الذي يُطبع في الترويسة)"),
    ("factory_name_en", "", "STR", "اسم المصنع بالإنجليزية في ترويسة الأوراق"),
    ("factory_address", "", "STR", "عنوان المصنع (يظهر في الفواتير والتقارير)"),
    ("factory_phone", "", "STR", "هاتف المصنع"),
    ("factory_tax_id", "", "STR", "البطاقة الضريبية / السجل التجاري"),
    ("production_line_code", "LINE-1 (Kinco K606-24DR)", "STR", "كود خط الإنتاج الرئيسي"),
    ("oil_calibration_documented", "false", "BOOL", "هل تم توثيق واعتماد معامل معايرة مضخة الزيت؟"),
    ("oil_calibration_kg_per_sec", "0.0", "FLOAT", "معامل معايرة تدفق مضخة الزيت الموثق (كجم لكل ثانية تشغيل)"),
    ("oil_density_kg_per_liter", "0.92", "FLOAT", "كثافة الزيت المرجعية لتحويل اللتر إلى كجم"),
    ("currency_symbol", "ج.م", "STR", "العملة المعتمدة للتكاليف والتقارير المالية"),
    ("auto_backup_enabled", "true", "BOOL", "تفعيل النسخ الاحتياطي التلقائي لقاعدة البيانات"),
    ("auto_backup_interval_hours", "12", "INT", "الفترة الزمنية للنسخ الاحتياطي التلقائي بالساعات"),
    ("stale_data_threshold_ms", "3000", "INT", "الحد الزمني باعتبار القراءات الحية متقادمة (Stale) بالمللي ثانية"),
    ("manual_add_min_kg", "0.5", "FLOAT", "أقل زيادة وزن حقيقية مطلوبة لاعتماد الإضافة اليدوية قبل استئناف الدورة وفتح بوابة الميزان"),
    ("approved_batch_weight_kg", "", "FLOAT", "الوزن المطلوب للباتشة الذي اعتمده المشغّل من شاشة الخط الحية — يبقى فارغاً حتى يعتمده المشغّل فعلياً"),
    ("vat_rate", "0", "FLOAT", "نسبة ضريبة القيمة المضافة الافتراضية على الفواتير (0 = بدون ضريبة) — تُعدَّل من شاشة الإعدادات"),
    ("retention_months", "24", "INT", "مدة الاحتفاظ بحركات التشغيل والإنذارات (بالأشهر) قبل الأرشفة والحذف — الفواتير والقيود وسجل المراجعة لا تُحذف أبداً"),
    ("purchase_price_tolerance_pct", "2.0", "FLOAT", "سماحية فرق سعر المورد في المطابقة الثلاثية (٪) قبل اعتبار الفاتورة مخالفة"),
    ("oee_planned_hours_per_day", "16", "FLOAT", "ساعات التشغيل المخططة يومياً لحساب الإتاحية في OEE"),
    ("oee_line_rated_kg_per_hour", "12000", "FLOAT", "الطاقة التصميمية للخط (كجم/ساعة) لحساب الأداء في OEE"),
    ("oee_weight_tolerance_pct", "2.0", "FLOAT", "تسامح وزن الباتشة (٪) — الوزن داخل التسامح يُعد إنتاجاً سليماً في الجودة"),
    ("downtime_auto_maintenance_min", "30", "FLOAT", "أي توقف غير مخطط يتجاوز هذه الدقائق يفتح أمر صيانة تصحيحية آلياً"),
    ("purchase_qty_tolerance_pct", "0", "FLOAT", "سماحية زيادة الكمية المستلمة عن أمر الشراء (٪) — صفر يعني رفض أي زيادة"),
    ("retention_auto_enabled", "false", "BOOL", "تشغيل الأرشفة والحذف الآلي كل 30 يوماً (الحركات التشغيلية فقط — الفواتير والقيود وسجل المراجعة لا تُمس)"),
    ("backup_keep_files", "30", "INT", "عدد ملفات النسخ الاحتياطي والأرشيف التي تُحفظ — الأقدم يُحذف تلقائياً"),
    ("raw_silo_count", "1", "INT", "عدد صوامع الخام الظاهرة على المخطط التشغيلي (1 إلى 3) — العدد الحالي للمصنع: صومعة واحدة"),
    ("raw_silo_materials", "", "STR", "أكواد الخامات المخصصة لكل صومعة بالترتيب مفصولة بفاصلة (مثال: YC,SB) — اتركها فارغة لعرض إجمالي رصيد الخام"),
    ("pricing_policy", "REFERENCE", "STR", "سياسة تسعير التركيبات: REFERENCE = السعر المرجعي للخامة · HIGHEST = أعلى سعر معتمد · AVERAGE = المتوسط المرجّح للمخزون · MANUAL = سعر يدوي لكل سطر تركيبة"),
]


SPARE_PART_CATEGORIES: list[tuple[str, str, str, int]] = [
    ("ELEC_CONTROL", "كنترول ولوحات تحكم", "ELECTRICAL", 10),
    ("ELEC_POWER", "باور وقواطع ومحركات", "ELECTRICAL", 20),
    ("ELEC_CABLES", "كابلات وأسلاك", "ELECTRICAL", 30),
    ("ELEC_SENSORS", "حساسات ومفاتيح نهاية", "ELECTRICAL", 40),
    ("ELEC_LIGHT", "إنارة وكشافات", "ELECTRICAL", 50),
    ("MECH_BELTS", "سيور نقل", "MECHANICAL", 60),
    ("MECH_BEARINGS", "رولمان بلي", "MECHANICAL", 70),
    ("MECH_OILS", "زيوت وشحوم", "MECHANICAL", 80),
    ("MECH_BOLTS", "مسامير وربط", "MECHANICAL", 90),
    ("MECH_ACC", "إكسسوارات ميكانيكية", "MECHANICAL", 100),
]


def _install_seed_template_if_needed() -> None:
    """2.10.13 — لا تُنسخ قاعدة عرض جاهزة على تثبيت جديد.

    كانت `install_seed_template` تنسخ `demo_year.db` (سنة كاملة من فواتير
    ورواتب وتوقفات معدات مُختلقة، موسومة DEMO-YEAR) فوق قاعدة التثبيت الجديد
    **قبل** فتح أي اتصال، فلا يمر التأسيس على الكتالوج النظيف أصلاً. التثبيت
    الجديد الآن يبدأ بقاعدة يبنيها `bootstrap_database` وحدها: كتالوج وأرصدة
    مقيَّدة، بلا مستندات لم تحدث.
    """
    return None


def bootstrap_database() -> None:
    # 0. البيانات تُشحن مع الحزمة: إن كان تثبيتاً جديداً، تُنسخ قاعدة العرض الجاهزة
    #    **قبل** فتح أي اتصال، فيجد المستخدم سنة العمل كاملة من أول فتح بلا انتظار.
    _install_seed_template_if_needed()
    run_schema_migrations()
    with db_session() as s:
        # 1. Permissions
        existing_perms = {p.code: p for p in s.scalars(select(Permission)).all()}
        for code, ar, en in PERMISSIONS:
            if code not in existing_perms:
                p = Permission(code=code, name_ar=ar, name_en=en)
                s.add(p)
                existing_perms[code] = p
        s.flush()

        # 2. Roles (5 standard roles)
        existing_roles = {r.code: r for r in s.scalars(select(Role)).all()}
        for rdef in ROLE_DEFINITIONS:
            role = existing_roles.get(rdef["code"])
            if not role:
                role = Role(
                    code=rdef["code"],
                    name_ar=rdef["name_ar"],
                    name_en=rdef["name_en"],
                    description=rdef["description"],
                    is_system=True,
                )
                s.add(role)
                existing_roles[rdef["code"]] = role
            role.permissions = [existing_perms[c] for c in rdef["permissions"] if c in existing_perms]
        s.flush()

        # ---- ترقية قاعدة قائمة: النظام خمسة أدوار فقط ----
        # أي دور خارج الخمسة (بقايا أنظمة سابقة) يُطوى إلى أقرب دور قائم، ويُحذف.
        # لا أسماء أدوار قديمة مكتوبة هنا: الترقية تعمل على أي قاعدة قديمة مهما كانت.
        # من كان دوره للقراءة فقط يُعطَّل حسابه بعد النقل حتى لا تتوسّع صلاحياته.
        _CANONICAL = {"admin", "manager", "accountant", "warehouse", "operator"}
        _KEYWORDS = (
            ("admin", "admin"), ("system", "admin"), ("it", "admin"),
            ("manager", "manager"), ("director", "manager"),
            ("account", "accountant"), ("financ", "accountant"), ("money", "accountant"),
            ("warehouse", "warehouse"), ("store", "warehouse"), ("stock", "warehouse"),
        )

        def _canonical_code(raw_code: str) -> str:
            code = (raw_code or "").strip().lower()
            if code in _CANONICAL:
                return code
            for token, target in _KEYWORDS:
                if token in code:
                    return target
            return "operator"

        for old_role in list(existing_roles.values()):
            if old_role.code in _CANONICAL:
                continue
            target_code = _canonical_code(old_role.code)
            new_role = existing_roles.get(target_code)
            if new_role is None or new_role.id == old_role.id:
                continue
            read_only = bool(old_role.permissions) and not any(
                c.endswith(".manage") or c.endswith(".control") or c.endswith(".settings")
                for c in (perm.code for perm in old_role.permissions)
            )
            for linked_user in s.scalars(select(User).where(User.role_id == old_role.id)).all():
                linked_user.role_id = new_role.id
                if read_only:
                    linked_user.is_active = False
            old_role.permissions = []
            s.delete(old_role)

        # 3. Default Users (five standard roles)
        if s.scalar(select(User.id).limit(1)) is None:
            default_accounts = [
                ("admin", "الأدمن / مطور النظام", "Pluto@2026", "admin"),
                ("manager", "مدير المصنع", "Manager@2026", "manager"),
                ("accountant", "المحاسب", "Acc@2026", "accountant"),
                ("warehouse", "أمين المخازن", "Store@2026", "warehouse"),
                ("operator", "مشغل الخط", "Oper@2026", "operator"),
            ]
            for uname, fname, pwd, rcode in default_accounts:
                s.add(
                    User(
                        username=uname,
                        full_name=fname,
                        password_hash=hash_password(pwd),
                        role_id=existing_roles[rcode].id,
                        is_active=True,
                    )
                )

            # Persist all newly seeded users into the current transaction.
            s.flush()

        for uname in ("admin", "manager", "operator", "warehouse", "accountant"):
            u = s.scalar(select(User).where(User.username == uname))
            if u is not None and u.password_changed_at is None:
                u.password_changed_at = local_now()

        # كلمة المرور لا تُفرض على المستخدم عند الدخول. مسح العلامة القديمة يحافظ على توافق
        # قواعد البيانات التي سبق أن خزّنت حسابات كـ«مؤقتة»؛ التغيير الإداري يتم من شاشة المستخدمين.
        for account in s.scalars(select(User)).all():
            if bool(account.must_change_password):
                account.must_change_password = False

        # 3b. Spare-parts taxonomy (electrical / mechanical sections)
        existing_spc = {c.code for c in s.scalars(select(SparePartCategory)).all()}
        for code_, name_ar, section, order in SPARE_PART_CATEGORIES:
            if code_ not in existing_spc:
                s.add(
                    SparePartCategory(code=code_, name_ar=name_ar, section=section, sort_order=order)
                )
        s.flush()

        # 3c. Default site — every operational document is tagged with it.
        from pluto_scada.services.site_service import ensure_default_site

        ensure_default_site(s)

        # 4. Shifts & Default Operator Link
        if s.scalar(select(Shift.id).limit(1)) is None:
            sh1 = Shift(code="SH-MORNING", name_ar="الوردية الصباحية", name_en="Morning Shift", start_hour=8, end_hour=16)
            sh2 = Shift(code="SH-EVENING", name_ar="الوردية المسائية", name_en="Evening Shift", start_hour=16, end_hour=0)
            sh3 = Shift(code="SH-NIGHT", name_ar="الوردية الليلية", name_en="Night Shift", start_hour=0, end_hour=8)
            s.add_all([sh1, sh2, sh3])
            s.flush()
            s.add(Operator(code="OP-01", name="مشغّل الوردية الأساسي", shift_id=sh1.id, is_active=True))

        # 5. Material Categories
        existing_cats = {c.code for c in s.scalars(select(MaterialCategory)).all()}
        for code, ar, en in [
            ("GRAINS", "حبوب ومصادر طاقة", "Grains & Energy"),
            ("PROTEINS", "كسب ومصادر بروتين", "Proteins & Meals"),
            ("LIQUIDS", "زيوت وسوائل", "Oils & Liquids"),
            ("MICRO", "إضافات وأملاح وفيتامينات", "Premix, Minerals & Micro"),
        ]:
            if code not in existing_cats:
                s.add(MaterialCategory(code=code, name_ar=ar, name_en=en))

        # 6. Equipment (8 verified units)
        existing_eq = {e.code for e in s.scalars(select(Equipment)).all()}
        for eq in DEFAULT_EQUIPMENT:
            if eq["code"] not in existing_eq:
                s.add(Equipment(**eq))

        # 7. PLC Configuration (saved locally, defaults to Read-Only Mode for safety!)
        cfg = s.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        if cfg is None:
            cfg = PLCConfiguration(
                profile_name="Kinco K606-24DR Ethernet Main",
                plc_model="Kinco CPU K606-24DR",
                protocol="MODBUS_TCP",
                ip_address=DEFAULT_PLC_IP,
                tcp_port=DEFAULT_PLC_PORT,
                unit_id=1,
                timeout_ms=1500,
                poll_interval_ms=250,
                vw_holding_base=100,
                m_coil_base=320,
                q_coil_base=0,
                i_input_base=0,
                word_order_32bit="CDAB",
                safe_test_vw_offset=600,
                operating_mode="READ_ONLY",
                read_only_enforced=True,
                safe_write_verified=False,
                initial_setup_completed=False,
                auto_reconnect=True,
                is_active=True,
            )
            s.add(cfg)
            s.flush()
        elif cfg.operating_mode not in ("READ_ONLY", "CONTROL_ENABLED"):
            cfg.operating_mode = "READ_ONLY"
            cfg.read_only_enforced = True

        # 8. Sync All 278 Verified PLC Tags from MIXING_LINE_VARS.CSV (شاملة السرينة الثانية)
        specs = load_verified_tag_specs(
            vw_base=cfg.vw_holding_base,
            m_base=cfg.m_coil_base,
            q_base=cfg.q_coil_base,
            i_base=cfg.i_input_base,
        )
        existing_tags = {t.symbol: t for t in s.scalars(select(PLCTagMapping)).all()}
        for sp in specs:
            tm = existing_tags.get(sp.symbol)
            if tm is None:
                s.add(
                    PLCTagMapping(
                        symbol=sp.symbol,
                        plc_address=sp.plc_address,
                        area=sp.area,
                        data_type=sp.data_type,
                        modbus_function=sp.modbus_function,
                        modbus_address=sp.modbus_address,
                        register_count=sp.register_count,
                        scale_factor=sp.scale_factor,
                        unit=sp.unit or None,
                        access_mode=sp.access_mode,
                        category=sp.category,
                        is_critical_command=sp.is_critical_command,
                        description_ar=sp.description_ar,
                    )
                )
            else:
                tm.modbus_address = sp.modbus_address
                tm.modbus_function = sp.modbus_function
                tm.access_mode = sp.access_mode
                tm.scale_factor = sp.scale_factor

        # 8b. Realistic starter catalogue (materials, formulas, customers, spare parts).
        #     Seeded once — deleting it later never brings it back.
        from pluto_scada.db.demo_seed import seed_demo_data

        seed_demo_data(s)

        # 9. System Settings
        existing_settings = {st.key for st in s.scalars(select(SystemSetting)).all()}
        # Placeholders that used to ship as «real» data are cleared: nothing is fabricated.
        for key, placeholder in {
            "factory_phone": "+20 100 000 0000",
            "factory_tax_id": "000-000-000",
            # بيانات كانت مزروعة بالكود قبل أن تصبح الإعدادات هي المصدر الوحيد
            "factory_name_ar": "مصنع بلوتو للأعلاف والمركزات — PLUTO INDUSTRIAL",
            "factory_name_en": "PLUTO FEED MILL & INDUSTRIAL SOLUTIONS",
            "factory_address": "المنطقة الصناعية — مصر",
        }.items():
            row = s.scalar(select(SystemSetting).where(SystemSetting.key == key))
            if row is not None and row.value == placeholder:
                row.value = ""

        for k, v, vt, desc in DEFAULT_SYSTEM_SETTINGS:
            if k not in existing_settings:
                s.add(SystemSetting(key=k, value=v, value_type=vt, description_ar=desc, updated_by="system"))

        # 2.0.0 — كل رقم إنتاج يحمل مالكه: تثبيت ملكية أوامر التصنيع لدى الغير المنتَجة سابقاً.
        from pluto_scada.services.toll_service import backfill_finished_goods

        backfill_finished_goods(s)

        # 9a. Chart of accounts for the double-entry ledger (idempotent).
        from pluto_scada.services.ledger_service import ensure_chart
        from pluto_scada.services.period_service import seed_recent_periods

        ensure_chart(s)
        # تصنيفات المصروف النظامية (رواتب، صيانة خارجية، مرافق، قطع غيار مستهلكة…)
        from pluto_scada.services.expense_service import ensure_expense_categories

        ensure_expense_categories(s)
        # Fiscal months: current + previous year are open, older months must be closed
        # explicitly by the admin from the accounting screen.
        seed_recent_periods(s)

        # 9b. Revocable session identity — created once, rotated on restore / forced logout.
        from pluto_scada.services.session_service import get_session_id

        get_session_id(s, create=True)
