"""2.11.2 — الزيت ليس إضافة يدوية، ووقفة الإضافة ليست وقفة وزن.

المشغّل وصف العطل بدقة: تركيبة 80 كجم خام + 15 كجم إضافات + 5 كجم زيت، والزيت
يُضخ في الخلاط مباشرة بعيداً عن الميزان — ومع ذلك الأسكادا تنتظر «إضافة يدوية»
بمقدار 20 كجم (15 + 5) وتعتبر الزيت منها.

هذه الحراسات تمنع الخطأ من جهتين:
1. **الوزن**: المتوقع في وقفة الإضافة = إضافات التركيبة اليدوية فقط (15)، والزيت
   يُخصم منه مهما كان تصنيف بطاقة الصنف أو ما يظهر على الميزان.
2. **التسلسل**: وقفة الإضافة اليدوية لا تُفتح أصلاً حين لا توجد إضافات يدوية
   (تركيبة فيها زيت فقط) — فالبوابة تفتح لسببها، لا لكل دورة فيها زيت.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import Material
from pluto_scada.main import app
from pluto_scada.services.oil_service import dosing_bucket, recipe_batch_split


@pytest.fixture(autouse=True)
def _reset_runtime_state():
    """`scada_runtime` كائن واحد للعملية كلها: تنظيف حالته بعد كل اختبار.

    بدون هذا التركيب تتسرّب حالة «وقفة إضافة يدوية» المُصطنعة إلى اختبارات لاحقة
    في ملفات أخرى (رأت `waiting=True` في اختبار لا علاقة له بالموضوع).
    """
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    def _clear() -> None:
        rt._manual_add_armed = False
        rt._manual_add_baseline_kg = None
        rt._manual_add_expected_kg = 0.0
        rt._manual_add_last_result = None
        rt._manual_add_last_detail = None
        rt._cached_values = {}
        rt.active_work_order_id = None

    _clear()
    yield
    _clear()


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "oil_manual.sqlite3"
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


def _auth(client, username="manager", password="Manager@2026"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _wh(client):
    """صلاحية إدارة الأصناف للمخزن — المدير لا يملك inventory.manage."""
    r = client.post("/api/auth/login", json={"username": "warehouse", "password": "Store@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _material(client, h, code, name, **flags):
    r = client.post("/api/materials", headers=h, json={"code": code, "name": name, **flags})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def _customer(client, h, name="عميل اختبار الزيت والإضافة"):
    return client.post("/api/customers", headers=h, json={"name": name}).json()["id"]


def _order(client, h, recipe_id, qty=100.0, batch=100.0):
    cust = _customer(client, h)
    r = client.post(
        "/api/work-orders",
        headers=h,
        json={
            "customer_id": cust,
            "recipe_id": recipe_id,
            "total_required_kg": qty,
            "batch_size_kg": batch,
            "enforce_stock_check": False,
            "status": "APPROVED",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_oil_bucket_wins_over_manual_flag_on_material_card(api):
    """خامة معلَّمة «زيت» و«إضافة يدوية» في نفس الوقت: الزيت يسبق — لا يُحسب يدوياً."""
    h = _wh(api)
    mid = _material(
        api, h, "MAT-OIL-AND-MAN", "زيت معلَّم خطأً كإضافة يدوية",
        is_oil_liquid=True, is_manual_micro=True,
    )
    with db_engine.db_session() as s:
        mat = s.get(Material, mid)
    bucket = dosing_bucket(type("It", (), {"material": mat, "dosing_type": "MANUAL_ADD"})())
    assert bucket == "oil", "الزيت يجب أن يُصنَّف زيتاً حتى لو وُسم MANUAL_ADD"


def test_manual_expected_excludes_oil_even_when_scale_reads_batch_total(api):
    """المتوقع في وقفة الإضافة = 15 كجم فقط، والزيت 5 كجم لا يدخل الوزن أبداً.

    المشغّل رأى «مطلوب 20 كجم» لأن الميزان وصل 100 كجم (80 خام + 15 إضافة + 5 زيت
    مرصود على الميزان بطريقة ما) — والزيت لا يُضاف عند الميزان بل في الخلاط.
    """
    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-2112", "خامة صومعة — 80%")
    m_man = _material(api, _wh(api), "MAT-MAN-2112", "إضافة يدوية — 15%", is_manual_micro=True)
    m_oil = _material(api, _wh(api), "MAT-OIL-2112", "زيت — 5%", is_oil_liquid=True)

    rec = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "تركيبة 80 + 15 + 5",
            "batch_size_kg": 100.0,
            "mix_time_s": 60,
            "items": [
                {"material_id": m_raw, "percentage": 80.0},
                {"material_id": m_man, "percentage": 15.0, "is_manual": True, "added_kg": 15.0},
                {"material_id": m_oil, "percentage": 5.0},
            ],
        },
    )
    assert rec.status_code == 200, rec.text
    body = _order(api, h, rec.json()["id"])
    assert body["raw_weight_kg"] == 80.0, "وزن الميزان = خامات الصوامع فقط"
    assert body["manual_add_kg"] == 15.0, "الإضافات اليدوية = 15 كجم فقط (بلا زيت)"
    assert body["oil_liters"] == pytest.approx(round(5.0 / 0.92, 3), rel=1e-6)

    from pluto_scada.runtime.scada_runtime import runtime_instance

    runtime_instance.active_work_order_id = body["id"]
    assert runtime_instance._expected_manual_kg() == 15.0, "الزيت دخل في المتوقع اليدوي"

    # لو قرأ الميزان وزن الباتشة الكامل 100 كجم فالإضافة المرصودة 20 كجم:
    # يجب أن تُرفض لأن المطلوب 15 — الزيت ليس إضافة يدوية.
    runtime_instance._cached_values = {"WAIT_ADD_LMP": True, "SYS_RUN": True, "ACT_WEIGHT": 100.0}
    runtime_instance._manual_add_armed = True
    runtime_instance._manual_add_expected_kg = 15.0
    runtime_instance._manual_add_baseline_kg = 80.0
    st = runtime_instance._manual_add_state()
    assert st["added_kg"] == 20.0
    assert st["expected_kg"] == 15.0
    assert st["satisfied"] is False, "20 كجم (فيهم الزيت) لا تُقبل بدل 15 كجم إضافات"


def test_oil_only_recipe_does_not_open_manual_pause(api):
    """تركيبة بلا إضافات يدوية: لا تُفتح وقفة إضافة، ولا يُطالب المشغّل بتأكيد وزن."""
    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-ONLY", "خامة صومعة — 95%")
    m_oil = _material(api, _wh(api), "MAT-OIL-ONLY", "زيت — 5%", is_oil_liquid=True)
    rec = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "تركيبة زيت بلا إضافات",
            "batch_size_kg": 100.0,
            "mix_time_s": 60,
            "items": [
                {"material_id": m_raw, "percentage": 95.0},
                {"material_id": m_oil, "percentage": 5.0},
            ],
        },
    )
    assert rec.status_code == 200, rec.text
    rid = rec.json()["id"]
    body = _order(api, h, rid)
    assert body["manual_add_kg"] == 0.0
    assert body["oil_liters"] > 0

    from pluto_scada.db.models import WorkOrder
    from pluto_scada.services.production_service import dispatch_writes

    with db_engine.db_session() as s:
        writes = dict(dispatch_writes(s, s.get(WorkOrder, body["id"]), remaining_batches=1))
    assert writes["WEIGHT_SP"] == 95.0
    # الخط لا ينتظر إضافة يدوية: البوابة تُفتح بالأمر لا بالمصادفة
    assert writes.get("CFG_MAN_ADD_EN") is not True, "لا يجب تفعيل بوابة الإضافة لتركيبة بلا إضافات"
    assert writes["CFG_OIL_EN"] is True


def test_split_groups_are_exclusive_and_sum_to_batch(api):
    """التقسيم ثلاثي وحصري: لا كجم واحد يُحسب مرتين (لا في اليدوي ولا في الزيت)."""
    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-R3", "خامة صومعة 3")
    m_man = _material(api, _wh(api), "MAT-M3", "إضافة 3", is_manual_micro=True)
    m_oil = _material(api, _wh(api), "MAT-O3", "زيت 3", is_oil_liquid=True)
    rec = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "تركيبة تقسيم 3",
            "batch_size_kg": 200.0,
            "items": [
                {"material_id": m_raw, "percentage": 80.0},
                {"material_id": m_man, "percentage": 15.0, "is_manual": True},
                {"material_id": m_oil, "percentage": 5.0},
            ],
        },
    )
    rid = rec.json()["id"]
    with db_engine.db_session() as s:
        from pluto_scada.db.models import Recipe

        ver = s.scalar(select(Recipe).where(Recipe.id == rid)).current_version_no
        ver_id = s.scalar(
            select(__import__("pluto_scada.db.models", fromlist=["RecipeVersion"]).RecipeVersion.id).where(
                __import__("pluto_scada.db.models", fromlist=["RecipeVersion"]).RecipeVersion.recipe_id == rid
            )
        )
        split = recipe_batch_split(s, recipe_version_id=ver_id, batch_size_kg=200.0)
    assert split["silo_kg"] == 160.0
    assert split["manual_kg"] == 30.0
    assert split["oil_kg"] == 10.0
    assert split["total_kg"] == 200.0


# --------------------------------------------------------------------------- #
# 2.11.2 — الحالتان اللتان وقع فيهما العطل فعلاً في المصنع
# --------------------------------------------------------------------------- #

def test_saved_manual_flag_on_oil_material_is_corrected_on_save(api):
    """سطر محفوظ `MANUAL_ADD` على خامة بطاقتها «زيت/سائل» يُصحَّح إلى OIL_PUMP عند الحفظ.

    هذا هو العطل الحقيقي في آخر تعديل: التركيبة أُنشئت قبل تعليم بطاقة الزيت
    «سائل»، فبقي الوسم المحفوظ `MANUAL_ADD`. و`dosing_bucket` كانت تُعطي الوسم
    المحفوظ الأولوية، فيُحسب الزيت 5 كجم داخل وزن وقفة الإضافة (20 كجم بدل 15).
    """
    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-FIX", "خام صومعة — إصلاح")
    m_oil = _material(api, _wh(api), "MAT-OIL-FIX", "زيت — إصلاح", is_oil_liquid=True)

    rec = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "تركيبة فيها وسم إضافة يدوية خطأ على الزيت",
            "batch_size_kg": 100.0,
            "mix_time_s": 60,
            "manual_add_enabled": True,   # كما يفعل النموذج حين يُرسل التفعيل
            "items": [
                {"material_id": m_raw, "percentage": 95.0},
                # الوسم المحفوظ خاطئ: MANUAL_ADD على خامة سائل
                {"material_id": m_oil, "percentage": 5.0, "dosing_type": "MANUAL_ADD", "is_manual": True},
            ],
        },
    )
    assert rec.status_code == 200, rec.text
    rid = rec.json()["id"]

    rows = api.get("/api/recipes", headers=h).json()
    recipe = next(r for r in rows if r["id"] == rid)
    oil_line = next(i for i in recipe["items"] if i["material_id"] == m_oil)
    assert oil_line["dosing_type"] == "OIL_PUMP", "الزيت بقي موسوماً كإضافة يدوية"
    # ولا توجد إضافات يدوية في هذه التركيبة إطلاقاً
    assert recipe["manual_add_enabled"] is False, "بوابة الإضافة فُعّلت بلا إضافات يدوية"

    body = _order(api, h, rid)
    assert body["manual_add_kg"] == 0.0, "الزيت دخل في وزن الإضافات اليدوية"
    assert body["raw_weight_kg"] == 95.0
    assert body["oil_liters"] == pytest.approx(round(5.0 / 0.92, 3), rel=1e-6)
    assert body["oil_duration_s"] >= 1


def test_editing_recipe_keeps_oil_out_of_manual_pause(api):
    """إعادة حفظ التركيبة من شاشة التعديل لا تُرجع الزيت إلى الإضافات اليدوية."""
    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-EDIT", "خام صومعة — تعديل")
    m_man = _material(api, _wh(api), "MAT-MAN-EDIT", "إضافة يدوية — تعديل", is_manual_micro=True)
    m_oil = _material(api, _wh(api), "MAT-OIL-EDIT", "زيت — تعديل", is_oil_liquid=True)

    payload = {
        "name": "تركيبة 80-15-5 — تعديل",
        "batch_size_kg": 100.0,
        "mix_time_s": 60,
        "items": [
            {"material_id": m_raw, "percentage": 80.0},
            {"material_id": m_man, "percentage": 15.0, "dosing_type": "MANUAL_ADD", "is_manual": True},
            {"material_id": m_oil, "percentage": 5.0, "dosing_type": "OIL_PUMP"},
        ],
    }
    rid = api.post("/api/recipes", headers=h, json=payload).json()["id"]

    # إعادة الحفظ (نموذج التعديل) بنفس الأسطر لكن مع تفعيل بوابة الإضافة
    upd = api.put(
        f"/api/recipes/{rid}",
        headers=h,
        json={**payload, "name": "تركيبة 80-15-5 — إصدار ثانٍ", "manual_add_enabled": True},
    )
    assert upd.status_code == 200, upd.text

    rows = api.get("/api/recipes", headers=h).json()
    recipe = next(r for r in rows if r["id"] == rid)
    dtypes = {i["material_id"]: i["dosing_type"] for i in recipe["items"]}
    assert dtypes[m_oil] == "OIL_PUMP"
    assert dtypes[m_man] == "MANUAL_ADD"
    assert recipe["manual_add_enabled"] is True   # يوجد إضافة يدوية فعلاً (15 كجم)

    body = _order(api, h, rid)
    assert body["manual_add_kg"] == 15.0, "الزيت عاد إلى وزن الإضافات اليدوية"
    assert body["raw_weight_kg"] == 80.0


def test_work_order_without_manual_additives_carries_zero_manual_weight(api):
    """أمر تركيبة «خام + زيت»: وزن الإضافات صفر، واليدوي لا يُطالب بشيء، والزيت يُضخ وحده."""
    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-Z0", "خام صومعة — زيت فقط")
    m_oil = _material(api, _wh(api), "MAT-OIL-Z0", "زيت — زيت فقط", is_oil_liquid=True)
    rid = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "خام + زيت بلا إضافات",
            "batch_size_kg": 100.0,
            "mix_time_s": 60,
            "manual_add_enabled": True,   # يُرسله النموذج؛ يجب ألا يُفتح بلا إضافات
            "items": [
                {"material_id": m_raw, "percentage": 95.0},
                {"material_id": m_oil, "percentage": 5.0},
            ],
        },
    ).json()["id"]
    body = _order(api, h, rid)
    assert body["manual_add_kg"] == 0.0
    assert body["oil_liters"] > 0

    from pluto_scada.db.models import WorkOrder
    from pluto_scada.services.production_service import dispatch_writes

    with db_engine.db_session() as s:
        wo = s.get(WorkOrder, body["id"])
        assert wo.manual_add_enabled is False, "أمر بلا إضافات يدوية لا يُفعّل بوابتها"
        writes = dict(dispatch_writes(s, wo, remaining_batches=1))
    assert writes["WEIGHT_SP"] == 95.0, "وزن الميزان يجب أن يكون الخام فقط"
    assert writes["CFG_OIL_EN"] is True
    assert writes["OIL_DUR_SP"] >= 1


def test_manual_pause_status_reports_recipe_expected_even_before_pause(api):
    """الشاشة ترى «المتوقع من التركيبة» قبل فتح الوقفة — فلا تُفاجأ برقم عندها."""
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-STAT", "خام صومعة — حالة")
    m_man = _material(api, _wh(api), "MAT-MAN-STAT", "إضافة يدوية — حالة", is_manual_micro=True)
    rid = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "تركيبة حالة الوقفة",
            "batch_size_kg": 100.0,
            "mix_time_s": 60,
            "items": [
                {"material_id": m_raw, "percentage": 85.0},
                {"material_id": m_man, "percentage": 15.0, "is_manual": True},
            ],
        },
    ).json()["id"]
    body = _order(api, h, rid)
    rt.active_work_order_id = body["id"]

    got = api.get("/api/plc/manual-add/status", headers=h)
    assert got.status_code == 200, got.text
    ma = got.json()["manual_add"]
    assert ma is not None
    assert ma["expected_recipe_kg"] == 15.0, "الشاشة لا تعرف وزن الإضافات المطلوب قبل الوقفة"


def test_oil_only_order_flags_pause_without_manual_additives(api):
    """تركيبة زيت فقط: المتوقع من التركيبة صفر — إشارة الشاشة لوقفٍ بلا إضافات."""
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    h = _auth(api)
    m_raw = _material(api, _wh(api), "MAT-RAW-WARN", "خام صومعة — تحذير")
    m_oil = _material(api, _wh(api), "MAT-OIL-WARN", "زيت — تحذير", is_oil_liquid=True)
    rid = api.post(
        "/api/recipes",
        headers=h,
        json={
            "name": "تركيبة زيت — تحذير الوقفة",
            "batch_size_kg": 100.0,
            "mix_time_s": 60,
            "items": [
                {"material_id": m_raw, "percentage": 95.0},
                {"material_id": m_oil, "percentage": 5.0},
            ],
        },
    ).json()["id"]
    body = _order(api, h, rid)
    rt.active_work_order_id = body["id"]

    ma = api.get("/api/plc/manual-add/status", headers=h).json()["manual_add"]
    assert ma["expected_recipe_kg"] == 0.0
    # والزيت ما زال مكتوباً للـ PLC رغم أن اليدوي صفر
    from pluto_scada.db.models import WorkOrder
    from pluto_scada.services.production_service import dispatch_writes

    with db_engine.db_session() as s:
        writes = dict(dispatch_writes(s, s.get(WorkOrder, body["id"]), remaining_batches=1))
    assert writes["CFG_OIL_EN"] is True and writes["OIL_DUR_SP"] >= 1
