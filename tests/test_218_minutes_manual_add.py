"""2.10.18 — الدقائق الظاهرة/المعدَّلة، تايمرات الخط، إنذار الإضافة اليدوية وزر الاستكمال.

العيوب المقيسة على قاعدة مؤقتة قبل الإصلاح:

1. **معدات بلا ``plc_run_tag`` تُسجَّل 0:00 للأبد** — كان التراكم يشترط وسم
   تشغيل قابل للقراءة؛ الخلاط وخط التنسيب بلا وسم ⇒ عدّاد الصيانة الوقائية
   لا يتحرك، والجدول يقول «متبقي 30000 دقيقة» بعد شهر تشغيل.
2. **``_hm`` كان يُرجع ``HH:MM``** فلا يظهر ثانية واحدة؛ تشغيل 8 ثوانٍ يظهر
   ``0:00`` — المشغّل لا يرى العدّاد يتحرك أصلاً.
3. **دورة الصيانة كانت للقراءة فقط وبحد أدنى ساعة** (``max(1.0, hours)``):
   لا يمكن جدولة معدة كل 30 دقيقة، ولا ضبطها من الجدول إطلاقاً.
4. **الإضافة اليدوية غير المطابقة** كانت تمرّ بلا إنذار في سجل الإنذارات،
   والانحراف (زيادة/نقص) لا يظهر في سجل الأحداث ولا في نتيجة الترحيل.
5. **لا زر استكمال**: ``RESUME_BTN`` موجود في برنامج PLC كـ ``%M70.4`` لكن لا
   شاشة ترسله، والخط يبقى واقفاً عند شبكة الانتظار 206.

كل الأرقام أدناه محسوبة صريحة — لا نصوص تُصدَّق بلا رقم.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import (
    AlarmHistory,
    BatchManualAddition,
    Customer,
    Equipment,
    EventHistory,
    Material,
    ProductionBatch,
    RawMaterialStock,
    Recipe,
    RecipeItem,
    RecipeVersion,
    WorkOrder,
)
from pluto_scada.main import app
from pluto_scada.services.oee_service import _hm


def _auth(client: TestClient, username="admin", password="Pluto@2026") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "v218.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    with TestClient(app) as client:
        yield client


# --------------------------------------------------------------------------- #
# 1) الدقائق: التنسيق + الرقم في الواجهة + التعديل
# --------------------------------------------------------------------------- #
def test_hm_shows_seconds_not_just_hours_and_minutes():
    """تشغيل 8 ثوانٍ يجب أن يظهر 0:00:08 لا 0:00 — وإلا لا يرى المشغّل العدّ."""
    assert _hm(0) == "0:00:00"
    assert _hm(8) == "0:00:08"
    assert _hm(40) == "0:00:40"
    assert _hm(3661) == "1:01:01"
    assert _hm(-90) == "-0:01:30"  # متأخر عن الميعاد يبقى سالباً لا يُقصّ


def test_equipment_payload_exposes_minute_numbers(api):
    """الجدول يحتاج أرقام دقائق لا نصوص «س:د» فقط، ومصدر الساعات يجب أن يُعلَن."""
    h = _auth(api)
    rows = api.get("/api/equipment", headers=h)
    assert rows.status_code == 200, rows.text
    data = rows.json()
    assert data, "لا معدات في القاعدة"
    for row in data:
        for key in (
            "maintenance_interval_minutes",
            "operating_minutes_total",
            "minutes_since_maintenance",
            "maintenance_due_in_minutes",
            "hours_source",
        ):
            assert key in row, f"الحقل {key} ناقص في {row.get('code')}"
        assert row["hours_source"] in ("LINE_CYCLE",) or row["hours_source"]
        assert abs(
            row["maintenance_interval_minutes"] - round(float(row["maintenance_interval_hours"]) * 60, 1)
        ) < 0.05, row
        assert abs(
            row["maintenance_interval_minutes"] - row["maintenance_due_in_minutes"] - row["minutes_since_maintenance"]
        ) < 0.11, row


def test_maintenance_interval_editable_in_minutes(api):
    """2.10.18 — دورة صيانة 30 دقيقة كانت مستحيلة (الحد الأدنى كان ساعة كاملة).

    الصلاحية ``equipment.manage`` يملكها مدير المصنع وحده (ليست للأدمن) — نختبر
    بالدور الذي يملكها فعلاً، لا بمنح صلاحية جديدة.
    """
    h = _auth(api, "manager", "Manager@2026")
    eq = api.get("/api/equipment", headers=h).json()[0]
    r = api.put(f"/api/equipment/{eq['id']}", json={"maintenance_interval_minutes": 30}, headers=h)
    assert r.status_code == 200, r.text

    after = next(e for e in api.get("/api/equipment", headers=h).json() if e["id"] == eq["id"])
    assert after["maintenance_interval_minutes"] == 30.0, after
    assert abs(float(after["maintenance_interval_hours"]) - 0.5) < 1e-9, after
    assert after["maintenance_due_in_minutes"] == 30.0, after


def test_maintenance_interval_refuses_zero(api):
    """دقيقة واحدة هي الأرضية: صفر يعني «لا صيانة» وهي جملة لا معنى لها."""
    h = _auth(api, "manager", "Manager@2026")
    eq = api.get("/api/equipment", headers=h).json()[0]
    api.put(f"/api/equipment/{eq['id']}", json={"maintenance_interval_minutes": 0}, headers=h)
    after = next(e for e in api.get("/api/equipment", headers=h).json() if e["id"] == eq["id"])
    assert after["maintenance_interval_minutes"] == 1.0, after


def test_untagged_machine_hours_follow_the_line(api):
    """معدة بلا ``plc_run_tag`` يجب أن تتحرك مع الخط بدل أن تتجمّد على الصفر."""
    from pluto_scada.runtime.scada_runtime import runtime_instance

    s = db_engine.SessionLocal()
    eq = Equipment(code="EQ-NOTAG-218", name_ar="مضخة بلا وسم", name_en="Pump without tag", equipment_type="PUMP")
    s.add(eq)
    s.commit()
    eq_id = eq.id
    s.close()

    tracker = runtime_instance.alarm_tracker
    s = _sess()
    tracker.process_poll(session=s, values={"SYS_RUN": True}, is_simulated=False, dt_seconds=60)
    s.commit()
    s.close()
    assert _secs(eq_id) == 60, f"ساعة التشغيل لم تتحرك: {_secs(eq_id)}"

    # والخط واقف: يجب ألا يُضاف شيء
    s = _sess()
    tracker.process_poll(session=s, values={"SYS_RUN": False}, is_simulated=False, dt_seconds=60)
    s.commit()
    s.close()
    assert _secs(eq_id) == 60, f"عدّاد يتحرك والخط واقف: {_secs(eq_id)}"


def _sess():
    return db_engine.SessionLocal()


def _secs(eq_id: int) -> int:
    s = db_engine.SessionLocal()
    try:
        return int(s.get(Equipment, eq_id).operating_seconds_live or 0)
    finally:
        s.close()


# --------------------------------------------------------------------------- #
# 2) الإضافة اليدوية: الحكم + الإنذار + الانحراف المخزني
# --------------------------------------------------------------------------- #
def _seed(expected_kg: float, planned_kg: float):
    """تركيبة 100 كجم (80 سيلو + 20 إضافة) + أمر شغل نشط + سطر إضافة يدوية."""
    s = db_engine.SessionLocal()
    oil = Material(code="M-OIL-218", name="زيت", unit="KG", min_stock_kg=0.0, avg_cost_per_kg=10.0)
    micro = Material(code="M-MICRO-218", name="ميكرو", unit="KG", min_stock_kg=0.0, avg_cost_per_kg=25.0)
    s.add_all([oil, micro])
    s.flush()
    rec = Recipe(code="R-218", name="تركيبة 2.10.18", default_batch_size_kg=100.0, status="APPROVED")
    s.add(rec)
    s.flush()
    ver = RecipeVersion(recipe_id=rec.id, version_no=1, status="APPROVED", batch_size_kg=100.0)
    s.add(ver)
    s.flush()
    s.add_all(
        [
            RecipeItem(
                recipe_version_id=ver.id,
                material_id=oil.id,
                percentage=80.0,
                qty_per_ton_kg=800.0,
                target_qty_per_batch_kg=80.0,
                dosing_type="AUTO_HOPPER",
            ),
            RecipeItem(
                recipe_version_id=ver.id,
                material_id=micro.id,
                percentage=20.0,
                qty_per_ton_kg=200.0,
                target_qty_per_batch_kg=20.0,
                dosing_type="MANUAL_ADD",
            ),
        ]
    )
    cust = Customer(code="C-218", name="عميل الاختبار", credit_limit=0.0, customer_type="CASH", payment_terms_days=0)
    s.add(cust)
    s.flush()
    wo = WorkOrder(
        order_number="WO-218",
        customer_id=cust.id,
        recipe_id=rec.id,
        recipe_version_id=ver.id,
        total_required_kg=100.0,
        batch_size_kg=100.0,
        planned_batches=1,
        status="RUNNING",
        created_at=datetime.utcnow(),
    )
    s.add(wo)
    s.flush()
    batch = ProductionBatch(
        batch_uid="UID-218",
        batch_number="B-218",
        production_date="2026-12-08",
        started_at=datetime.utcnow(),
        status="MIXING",
        work_order_id=wo.id,
        recipe_version_id=ver.id,
        target_weight_kg=100.0,
        actual_output_weight_kg=80.0,
        is_simulated=False,
    )
    s.add(batch)
    s.flush()
    s.add(
        BatchManualAddition(
            batch_id=batch.id,
            work_order_id=wo.id,
            recipe_version_id=ver.id,
            material_id=micro.id,
            material_name="ميكرو",
            planned_kg=planned_kg,
            actual_kg=expected_kg,
            deviation_kg=0.0,
        )
    )
    s.add(
        RawMaterialStock(
            material_id=micro.id,
            warehouse_location="مخزن الخامات الرئيسي",
            current_qty_kg=100.0,
            avg_cost_per_kg=25.0,
        )
    )
    s.commit()
    ids = {"micro": micro.id, "batch": batch.id, "wo": wo.id, "batch_no": batch.batch_number}
    s.close()
    return ids


def _post(ids, actual_kg):
    from pluto_scada.services.inventory_service import post_manual_additions

    s = db_engine.SessionLocal()
    try:
        res = post_manual_additions(s, s.get(ProductionBatch, ids["batch"]))
        s.commit()
        return res
    finally:
        s.close()


def test_short_manual_add_is_declared_not_swallowed(api):
    """نقص 5 كجم من 20: الفعلي هو ما يخصم، والفرق سالب معلَن (SHORT)."""
    ids = _seed(expected_kg=15.0, planned_kg=20.0)
    res = _post(ids, 15.0)

    assert abs(res["planned_kg"] - 20.0) < 1e-9, res
    assert abs(res["total_kg"] - 15.0) < 1e-9, res
    assert abs(res["deviation_kg"] + 5.0) < 1e-9, res
    assert len(res["deviations"]) == 1, res
    dev = res["deviations"][0]
    assert dev["kind"] == "SHORT", dev
    assert abs(dev["deviation_kg"] + 5.0) < 1e-9, dev

    s = db_engine.SessionLocal()
    try:
        ev = s.query(EventHistory).filter(EventHistory.event_code == "MANUAL_ADD_DEVIATION").all()
        assert ev, "لا حدث انحراف مسجّل"
        assert ev[-1].severity == "INFO", ev[-1].severity
        assert "15" in ev[-1].message_ar and "20" in ev[-1].message_ar, ev[-1].message_ar
    finally:
        s.close()


def test_over_manual_add_is_extra_consumption_not_price(api):
    """زيادة 5 كجم: تُخصم فعلاً من المخزون وتُقيَّد استهلاكاً إضافياً، بلا مساس بسعر الطن."""
    ids = _seed(expected_kg=25.0, planned_kg=20.0)
    res = _post(ids, 25.0)

    assert abs(res["total_kg"] - 25.0) < 1e-9, res
    assert abs(res["deviation_kg"] - 5.0) < 1e-9, res
    dev = res["deviations"][0]
    assert dev["kind"] == "OVER", dev
    assert abs(dev["actual_kg"] - 25.0) < 1e-9, dev
    # التكلفة = 25 كجم × 25 جنيه = 625 (لا 20 × 25)
    assert abs(res["total_cost"] - 625.0) < 1e-6, res

    s = db_engine.SessionLocal()
    try:
        stock = (
            s.query(RawMaterialStock)
            .filter(RawMaterialStock.material_id == ids["micro"])
            .one()
        )
        assert abs(stock.current_qty_kg - 75.0) < 1e-6, stock.current_qty_kg  # 100 − 25
        ev = s.query(EventHistory).filter(EventHistory.event_code == "MANUAL_ADD_DEVIATION").all()
        assert ev and ev[-1].severity == "WARNING", [e.severity for e in ev]
    finally:
        s.close()


def test_manual_add_alarm_carries_weights(api):
    """الإنذار الحقيقي: كود + فئة + الوزن المرصود/المطلوب/التسامح في نصه."""
    from pluto_scada.runtime.scada_runtime import runtime_instance

    runtime_instance._record_manual_add_audit(
        verified=False,
        detail={"added_kg": 25.0, "expected_kg": 20.0, "tolerance_kg": 0.5},
    )
    s = db_engine.SessionLocal()
    try:
        alarms = s.query(AlarmHistory).filter(AlarmHistory.category == "WEIGHT_DEVIATION").all()
        assert alarms, "لا إنذار وزن مسجّل"
        a = alarms[-1]
        assert a.alarm_code == "MADD_OVER", a.alarm_code
        assert a.severity == "WARNING", a.severity
        assert "25" in a.description_ar and "20" in a.description_ar, a.description_ar
        assert a.source_tag == "MANUAL_ADD", a.source_tag
    finally:
        s.close()

    runtime_instance._record_manual_add_audit(
        verified=False,
        detail={"added_kg": 15.0, "expected_kg": 20.0, "tolerance_kg": 0.5},
    )
    s = db_engine.SessionLocal()
    try:
        a = (
            s.query(AlarmHistory)
            .filter(AlarmHistory.alarm_code == "MADD_SHORT")
            .order_by(AlarmHistory.id.desc())
            .first()
        )
        assert a is not None and a.severity == "HIGH", a
    finally:
        s.close()


def test_manual_add_status_returns_none_weight_without_link(api):
    """بلا اتصال LIVE لا يُخترع وزن: ``added_kg`` تبقى None، لا صفراً كاذباً."""
    h = _auth(api, "operator", "Oper@2026")
    r = api.get("/api/plc/manual-add/status", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "manual_add" in body, body
    ma = body["manual_add"]
    if ma is not None:
        assert ma["waiting"] is False, ma
        assert ma["added_kg"] is None, ma


def test_resume_refused_when_line_not_waiting(api):
    """الزر لا يرسل أمراً عشوائياً: بلا ``WAIT_ADD_LMP`` يُرفض بصراحة 400."""
    h = _auth(api, "operator", "Oper@2026")
    r = api.post("/api/plc/manual-add/resume", json={"resume_only": True}, headers=h)
    assert r.status_code == 400, r.text
    assert "وقفة" in r.text or "انتظار" in r.text, r.text


def test_resume_requires_control_permission(api):
    """المدير لا يملك ``scada.control`` — يجب أن يبقى 403 بدل منحه القدرة."""
    h = _auth(api, "manager", "Manager@2026")
    r = api.post("/api/plc/manual-add/resume", json={"resume_only": True}, headers=h)
    assert r.status_code == 403, r.text


def test_resume_sends_resume_btn_when_waiting(api, monkeypatch):
    """أثناء الانتظار فعلاً: الزر يمرّ إلى ``RESUME_BTN`` ويُسجَّل في المراجعة."""
    from pluto_scada.runtime.scada_runtime import runtime_instance

    # القراءات تُعرض من الذاكرة فقط عند LIVE؛ هنا نُغذّي نفس المصدر الذي تقرأه الواجهة.
    monkeypatch.setattr(
        runtime_instance,
        "get_public_state",
        lambda: {"values": {"WAIT_ADD_LMP": True, "ACT_WEIGHT": 45.0, "SYS_RUN": True}},
    )
    sent: list[tuple[str, object]] = []

    async def fake_write(symbol, value, username, user_role):
        sent.append((symbol, value))
        runtime_instance._cached_values = {"WAIT_ADD_LMP": False, "ACT_WEIGHT": 45.0, "SYS_RUN": True}
        return {"ok": True, "symbol": symbol, "value": value}

    monkeypatch.setattr(runtime_instance, "execute_write", fake_write)
    h = _auth(api, "operator", "Oper@2026")
    r = api.post("/api/plc/manual-add/resume", json={"resume_only": True}, headers=h)
    assert r.status_code == 200, r.text
    assert sent == [("RESUME_BTN", True)], sent


# --------------------------------------------------------------------------- #
# 3) واجهة الخط: شريط المؤقتات + شريط الإنذار + زر الاستكمال + دخل الهاردوير
# --------------------------------------------------------------------------- #
def test_canvas_draws_three_timers_and_resume_button():
    """التايمرات الثلاثة (خلط/بوابة/زيت) وزر الاستكمال موجودة في نفس المكوّن.

    2.11.1: التايمرات صارت **عدّادات سبع شرائح** ملتصقة بمعدّاتها بدل ثلاثة كروت
    في شريط أعلى المخطط. الشرط لم يُخفَّف: الثلاثة موجودون، ومرسومون بشرائح
    (SegDigit) لا بخط رقمي واحد، وزر الاستكمال ما زال في المكوّن.
    """
    from pathlib import Path

    canvas = (Path(__file__).resolve().parents[1] / "frontend/src/components/SynopticPIDCanvas.tsx").read_text(
        encoding="utf-8"
    )
    for sym in ("MIX_REM_S", "DISCH_REM_S", "OIL_REM_S"):
        assert sym in canvas, f"المؤقت {sym} غير معروض على المخطط"
    assert canvas.count("<SevenSegTimer") == 3, "يجب أن يكون هناك ثلاثة عدّادات سبع شرائح"
    assert "SegDigit" in canvas and "SEG_MAP" in canvas, "العدّاد يجب أن يُرسم بشرائح"
    assert "resumeVisible" in canvas and "onResume" in canvas, "زر الاستكمال مفقود من المخطط"


def test_alarm_strip_rendered_in_normal_and_fullscreen():
    """2.10.18 — كان `latestAlarm` محسوباً وغير معروض في ملء الشاشة."""
    from pathlib import Path

    view = (Path(__file__).resolve().parents[1] / "frontend/src/components/ScadaWorkstationView.tsx").read_text(
        encoding="utf-8"
    )
    # الشريط داخل صندوق المخطط (canvasBlock) وهو نفسه المستخدم في ملء الشاشة والتقسيم
    assert "const latestAlarmStrip" in view
    assert view.count("{latestAlarmStrip}") == 1
    block = view[view.index("const canvasBlock") : view.index("const dockedKeypad")]
    assert "latestAlarmStrip" in block, "الشريط غير موصول بصندوق المخطط"
    fullscreen = view[view.index("fullscreen ? (") : view.index("advancedOpen &&")]
    assert "canvasBlock" in fullscreen, "ملء الشاشة لا يعرض نفس صندوق المخطط"


def test_hardware_resume_input_is_labelled_unverified():
    """لا يجوز تقديم عنوان دخل كأنه موثّق: %I1.2 يحتاج تأكيد الفني في الميدان."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    csv_text = (root / "MIXING_LINE_VARS.CSV").read_text(encoding="utf-8-sig")
    assert "PB_HW_RESUME,%I1.2,BOOL" in csv_text
    assert "تأكيد الفني" in csv_text

    # 2.11.0 — MAIN_MAIN.ilp يُقرأ بترميز KincoBuilder (cp1256) لا بـ UTF-8،
    # وإلا ظهرت التعليقات العربية `�����` داخل البرنامج (وهو عطل حقيقي أُصلح).
    ilp = (root / "MAIN_MAIN.ilp").read_bytes().decode("cp1256")
    assert "PB_HW_RESUME" not in ilp  # برنامج PLC يستخدم العنوان مباشرة، لا الرمز المخترع
    assert "LD      %I1.2" in ilp and "S       RESUME_BTN" in ilp
    assert "غير مؤكد ميدانياً" in ilp, "برنامج PLC لا يعلن أن الدخل غير مؤكد"

    from pluto_scada.plc.tag_catalog import HW_UNVERIFIED_SYMBOLS, load_verified_tag_specs

    specs = {sp.symbol: sp for sp in load_verified_tag_specs()}
    hw = specs["PB_HW_RESUME"]
    assert "PB_HW_RESUME" in HW_UNVERIFIED_SYMBOLS
    assert hw.access_mode == "R" and hw.category == "INPUT_FEEDBACK"
    assert hw.is_critical_command is False
