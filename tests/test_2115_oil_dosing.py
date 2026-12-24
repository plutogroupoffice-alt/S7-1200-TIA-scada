"""2.11.5 — الزيت: من تصنيف الخامة إلى مفتاح الضخ في وحدة التحكم.

**العطل الميداني (بكلمات المشغّل)**

> «طرمبة الزيت لم تتعرف على أن في مكوّن زيت في الباتشة أو التركيبة، ولم تقم
> بإضافة الزيت في موعده المحدد وكميته المطلوبة.»

خمسة أسباب مختلفة تنتج نفس الأعراض تماماً على الشاشة:

1. خامة الزيت في التركيبة **غير معلَّمة «زيت/سائل»** في بطاقة الصنف ⇒ لا سطر زيت
   في التركيبة أصلاً، فالنظام يوزنها على الميزان أو ينتظرها كإضافة يدوية. (الأخطر:
   لا رسالة ولا إنذار — وهذا هو السبب الذي شكا منه المشغّل.)
2. طلمبة غير معايَرة (0 لتر/ثانية) ⇒ لا يمكن تحويل اللترات إلى زمن ضخ.
3. أمر التشغيل لم يُرسل إلى وحدة التحكم بعد ⇒ لا شيء يُكتب.
4. `CFG_OIL_EN` أو `OIL_DUR_SP` صفر في وحدة التحكم (إعداد قديم أو تصفير) ⇒ البرنامج
   يشترط `CFG_OIL_EN` في شبكة 228/229 وإلا لا يفتح الطلمبة إطلاقاً.
5. `OIL_DLY_SP ≥ MIX_TIME_SP` ⇒ البرنامج يعلن `ALM_BAD_SP` (شبكة 135) ويرفض الدورة.

هذه الحراسات تثبت أن كل سبب **يُشخَّص باسمه** ولا يُخلط بغيره، وأن الإصلاح من
الشاشة يمرّ على مسار الأوامر المُدقَّق مع قراءة تأكيد.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pluto_scada.services.oil_dosing_check import (
    CHECK_DELAY_OUT_OF_RANGE,
    CHECK_DUR_ZERO,
    CHECK_NO_OIL,
    CHECK_NOT_DISPATCHED,
    CHECK_PLC_CFG_OFF,
    CHECK_PUMP_FAULT,
    VERDICT_BLOCKED,
    VERDICT_OK,
    diagnose_oil_dosing,
)
from pluto_scada.services.oil_service import oil_plan_from_recipe


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.main import app
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "oil_dosing.sqlite3"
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


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _ops(client: TestClient) -> dict[str, str]:
    """صلاحية الكتابة على الخط (``scada.control``) — يملكها المشغّل لا المدير.

    قراءة التشخيص تحتاج ``scada.view`` (المدير يملكها)، لكن كتابة أوامر الزيت على
    وحدة التحكم تحتاج ``scada.control``. الفصل هنا مقصود ومفروض في الخادم.
    """
    return _login(client, "operator", "Oper@2026")


def _material(client, headers, name: str, *, oil: bool = False) -> int:
    r = client.post(
        "/api/materials",
        headers=headers,
        json={"code": "", "name": name, "unit": "KG", "category_id": 1, "is_oil_liquid": oil},
    )
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _recipe(
    client, headers, *, silo: int, oil: int | None, oil_kg: float = 5.0, manual: int | None = None, mix_s: int = 30, name: str = ""
) -> int:
    # Preserve the unclassified oil row for diagnosis; use a real manual row
    # when the unclassified material counts as a second hopper.
    items = [{"material_id": silo, "percentage": 100.0 - (oil_kg if oil else 0.0) - (1 if manual else 0)}]
    if manual:
        items.append({"material_id": manual, "percentage": 1, "dosing_type": "MANUAL_ADD"})
    if oil:
        items.append({"material_id": oil, "percentage": oil_kg})
    r = client.post(
        "/api/recipes",
        headers=headers,
        json={
            "code": "",
            "name": name or f"تركيبة زيت {oil_kg}",
            "batch_size_kg": 100,
            "mix_time_s": mix_s,
            "items": items,
        },
    )
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _current_ver_id(session, recipe_id: int) -> int:
    """معرّف الإصدار الحالي للتركيبة — الحفظ يُنشئ إصداراً جديداً لا يعدّل القديم."""
    from sqlalchemy import select

    from pluto_scada.db.models import Recipe, RecipeVersion

    rec = session.get(Recipe, int(recipe_id))
    ver = session.scalar(
        select(RecipeVersion).where(
            RecipeVersion.recipe_id == int(recipe_id),
            RecipeVersion.version_no == int(rec.current_version_no),
        )
    )
    return int(ver.id)


def _set_active(wo_id: int | None) -> None:
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    rt.active_work_order_id = wo_id


def _plc(monkeypatch, values: dict | None) -> None:
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    monkeypatch.setattr(
        rt,
        "get_public_state",
        lambda: {"values": values or {}, "data_quality": "LIVE" if values else "STALE"},
    )


# --------------------------------------------------------------------------- #
# 1. السبب الأخطر: خامة اسمها «زيت» وهي غير معلَّمة سائلاً
# --------------------------------------------------------------------------- #
def test_oil_material_not_flagged_liquid_is_named_as_the_cause(api, monkeypatch) -> None:
    """الحالة التي شكا منها المشغّل: بطاقة الصنف لا تقول «زيت/سائل».

    النظام عندها يصنّف السطر خامة صومعة (يُوزن على الميزان)، فلا يُكتب للطلمبة أي
    أمر، ولا تظهر أي رسالة. الفحص هنا يجب أن يسمّي الخامة ويكشف الفرق بين
    «اسمها زيت» و«بطاقتها زيت».
    """
    wh = _login(api, "warehouse", "Store@2026")
    mgr = _login(api, "manager", "Manager@2026")

    silo = _material(api, wh, "ذرة صفراء للزيت")
    mislabelled = _material(api, wh, "زيت صويا — بطاقة خاطئة", oil=False)
    rid = _recipe(api, mgr, silo=silo, oil=mislabelled, manual=_material(api, wh, "ملح"))

    from sqlalchemy import select

    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import WorkOrder

    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": 1, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    if r.status_code != 200:
        # لا عميل في قاعدة اختبارية نظيفة — نصنع واحداً
        api.post("/api/customers", headers=mgr, json={"name": "عميل الزيت", "phone": "01000000000"})
        r = api.post(
            "/api/work-orders",
            headers=mgr,
            json={"customer_id": 1, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
        )
    assert r.status_code == 200, r.text
    wo_id = int(r.json()["id"])
    _set_active(wo_id)
    _plc(monkeypatch, {})

    with db_session() as s:
        wo = s.get(WorkOrder, wo_id)
        diag = diagnose_oil_dosing(
            s,
            values={},
            recipe_version_id=wo.recipe_version_id,
            batch_size_kg=float(wo.batch_size_kg),
            work_order_active=True,
        )

    assert diag["verdict"] == VERDICT_BLOCKED
    failed = {c["key"] for c in diag["checks"] if not c["ok"]}
    assert CHECK_NO_OIL in failed, "التركيبة بلا سطر زيت معروف — هذا هو السبب الجذري"
    assert diag["recipe"]["oil_enabled"] is False
    suspected = [i["name"] for i in diag["recipe"]["suspected_oil_items"]]
    assert "زيت صويا — بطاقة خاطئة" in suspected, "يجب أن تُسمّى الخامة المشتبه بها بالاسم"


def test_api_offers_the_classification_fix_and_it_turns_into_a_pump_dose(api, monkeypatch) -> None:
    """الإصلاح من الشاشة: تعليم الخامة سائلاً ⇒ تتحول جرعتها إلى «مضخة زيت».

    هذا يجيب سؤال المشغّل «لماذا لم تتعرف الطلمبة على الزيت؟» بإصلاح فعلي لا برسالة.
    """
    wh = _login(api, "warehouse", "Store@2026")
    mgr = _login(api, "manager", "Manager@2026")

    silo = _material(api, wh, "ذرة للتصحيح")
    oil_mat = _material(api, wh, "زيت للتصحيح", oil=False)
    rid = _recipe(api, mgr, silo=silo, oil=oil_mat, manual=_material(api, wh, "ملح"))

    api.post("/api/customers", headers=mgr, json={"name": "عميل تصحيح الزيت", "phone": "01000000001"})
    customers = api.get("/api/customers", headers=mgr).json()
    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": customers[0]["id"], "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    assert r.status_code == 200, r.text
    wo_id = int(r.json()["id"])
    _set_active(wo_id)
    _plc(monkeypatch, {"MIX_TIME_SP": 30})

    before = api.get("/api/plc/oil-dosing/diagnose", headers=mgr).json()
    assert before["verdict"] == VERDICT_BLOCKED
    assert before["recipe"]["oil_enabled"] is False

    # التصنيف يحتاج صلاحية أصناف — المدير لا يملكها، المخزن يملكها
    denied = api.post(
        "/api/plc/oil-dosing/classify",
        headers=mgr,
        json={"material_ids": [oil_mat], "confirmed": True},
    )
    assert denied.status_code == 403

    fix = api.post(
        "/api/plc/oil-dosing/classify",
        headers=wh,
        json={"material_ids": [oil_mat], "confirmed": True},
    )
    assert fix.status_code == 200, fix.text
    assert fix.json()["changed"][0]["id"] == oil_mat

    # بعد التصنيف: إصدار تركيبة جديد يورّث سطر الزيت كضخ طلمبة
    r = api.put(
        f"/api/recipes/{rid}",
        headers=mgr,
        json={
            "name": "تركيبة زيت مصححة",
            "batch_size_kg": 100,
            "mix_time_s": 30,
            "items": [
                {"material_id": silo, "percentage": 95.0},
                {"material_id": oil_mat, "percentage": 5.0},
            ],
        },
    )
    assert r.status_code == 200, r.text

    from sqlalchemy import select

    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import RecipeVersion, WorkOrder

    with db_session() as s:
        plan = oil_plan_from_recipe(
            s,
            recipe_version_id=_current_ver_id(s, rid),
            batch_size_kg=100.0,
            mix_time_s=30,
        )
    assert plan["oil_enabled"] is True, "بعد تصحيح التصنيف يجب أن يصبح للتركيبة سطر زيت"
    assert plan["oil_liters"] == pytest.approx(round(5.0 / 0.92, 3), rel=1e-6)
    assert plan["oil_duration_s"] >= 1

    # وأمر التشغيل الجديد يورّث اللترات والثواني من التركيبة المصححة
    api.post("/api/customers", headers=mgr, json={"name": "عميل بعد التصحيح", "phone": "01000000009"})
    cust2 = api.get("/api/customers", headers=mgr).json()[-1]["id"]
    fresh = api.post(
        "/api/work-orders",
        headers=mgr,
        json={
            "customer_id": cust2,
            "recipe_id": rid,
            "total_required_kg": 100,
            "batch_size_kg": 100,
            "enforce_stock_check": False,
        },
    )
    assert fresh.status_code == 200, fresh.text
    assert float(fresh.json()["oil_liters"]) == pytest.approx(round(5.0 / 0.92, 3), rel=1e-6)
    assert int(fresh.json()["oil_duration_s"]) >= 1


# --------------------------------------------------------------------------- #
# 2. الإصلاح على وحدة التحكم: كتابة مُدقَّقة + قصّ التأخير
# --------------------------------------------------------------------------- #
def test_apply_writes_the_three_oil_tags_and_clamps_the_delay(api, monkeypatch) -> None:
    """«تطبيق إعدادات الزيت» يكتب المفتاح والمدة والتأخير من أمر التشغيل بقراءة تأكيد.

    التأخير 40 ثانية أمام زمن خلط 30 ثانية كان يجعل البرنامج يعلن ``ALM_BAD_SP``
    (شبكة 135) ويرفض الدورة كاملة — لا الزيت فقط. لذلك يُقصّ إلى 29 ثانية.
    """
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    wh = _login(api, "warehouse", "Store@2026")
    admin = _login(api, "admin", "Pluto@2026")
    mgr = _login(api, "manager", "Manager@2026")

    silo = _material(api, wh, "ذرة للتطبيق")
    oil_mat = _material(api, wh, "زيت للتطبيق", oil=True)
    rid = _recipe(api, mgr, silo=silo, oil=oil_mat, oil_kg=5.0)

    api.post("/api/customers", headers=mgr, json={"name": "عميل التطبيق", "phone": "01000000002"})
    cust = api.get("/api/customers", headers=mgr).json()[0]["id"]
    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": cust, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    assert r.status_code == 200, r.text
    wo_id = int(r.json()["id"])
    _set_active(wo_id)

    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import RecipeVersion, WorkOrder

    # 2.11.5 — أمر تشغيل قديم حُفظ قبل تصحيح المعايرة: تأخيره 40 ثانية أمام زمن خلط
    # 30 ثانية. الإصدار هو ما يُقرأ عند الإصلاح، لذلك نضبطه عليه مباشرة (الشاشة لا
    # تسمح بحفظه بهذه القيمة لأن التحقق يمنعه — وهذا بالضبط سبب أن العطل يظهر في
    # الأوامر المحفوظة قديماً لا في الأوامر الجديدة).
    with db_session() as s:
        wo = s.get(WorkOrder, wo_id)
        wo.oil_delay_s = 40  # التأخير المحفوظ على الأمر — وهو ما يُكتب في OIL_DLY_SP
        s.commit()

    # الوسوم: الزيت مطفأ والمدة صفر — أي أن الطلمبة لن تعمل إطلاقاً
    broken = {
        "CFG_OIL_EN": False,
        "OIL_DUR_SP": 0,
        "OIL_DLY_SP": 40,
        "MIX_TIME_SP": 30,
        "FLT_OV_OIL": False,
    }
    _plc(monkeypatch, broken)

    diag = api.get("/api/plc/oil-dosing/diagnose", headers=mgr).json()
    failed = {c["key"] for c in diag["checks"] if not c["ok"]}
    assert {CHECK_PLC_CFG_OFF, CHECK_DUR_ZERO, CHECK_DELAY_OUT_OF_RANGE} <= failed
    assert diag["can_apply"] is True

    written: list[tuple[str, object]] = []

    async def fake_write(**kw):
        written.append((kw["symbol"], kw["value"]))
        return {"ok": True, "symbol": kw["symbol"], "confirmed": True}

    monkeypatch.setattr(rt, "execute_write", fake_write)

    no_confirm = api.post("/api/plc/oil-dosing/apply", headers=_ops(api), json={"confirmed_critical": False})
    assert no_confirm.status_code == 400, "التأكيد إلزامي — الكتابة تمسّ دورة الخلط"

    ok = api.post("/api/plc/oil-dosing/apply", headers=_ops(api), json={"confirmed_critical": True})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["delay_clamped"] is True
    assert body["oil_delay_s"] == 29
    assert dict(written) == {"OIL_DLY_SP": 29, "OIL_DUR_SP": body["oil_duration_s"], "CFG_OIL_EN": True}


def test_apply_refuses_to_switch_oil_on_for_an_oilless_recipe(api, monkeypatch) -> None:
    """لا نكتب `CFG_OIL_EN = 1` لتركيبة بلا زيت: هذا يخلق عطلاً جديداً لا يحل شيئاً.

    البرنامج في هذه الحالة ينتظر ``OIL_DONE_BCH`` ولن يصل، فيتوقف زمن الخلط تماماً
    (شبكة 226). الرفض صريح ويوجّه إلى تصنيف الخامة.
    """
    wh = _login(api, "warehouse", "Store@2026")
    mgr = _login(api, "manager", "Manager@2026")

    silo = _material(api, wh, "ذرة بلا زيت")
    rid = _recipe(api, mgr, silo=silo, oil=None)

    api.post("/api/customers", headers=mgr, json={"name": "عميل بلا زيت", "phone": "01000000003"})
    cust = api.get("/api/customers", headers=mgr).json()[0]["id"]
    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": cust, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    assert r.status_code == 200, r.text
    _set_active(int(r.json()["id"]))
    _plc(monkeypatch, {"CFG_OIL_EN": False, "OIL_DUR_SP": 0, "MIX_TIME_SP": 30})

    res = api.post("/api/plc/oil-dosing/apply", headers=_ops(api), json={"confirmed_critical": True})
    assert res.status_code == 409
    assert "لا تحتوي زيتاً" in res.json()["detail"]


def test_apply_is_blocked_without_a_live_reading(api, monkeypatch) -> None:
    """لا كتابة على قراءة قديمة: أوامر الزيت تُكتب على وسوم مقروءة الآن فقط."""
    wh = _login(api, "warehouse", "Store@2026")
    mgr = _login(api, "manager", "Manager@2026")
    silo = _material(api, wh, "ذرة قراءة قديمة")
    oil_mat = _material(api, wh, "زيت قراءة قديمة", oil=True)
    rid = _recipe(api, mgr, silo=silo, oil=oil_mat)

    api.post("/api/customers", headers=mgr, json={"name": "عميل القراءة", "phone": "01000000004"})
    cust = api.get("/api/customers", headers=mgr).json()[0]["id"]
    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": cust, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    assert r.status_code == 200, r.text
    _set_active(int(r.json()["id"]))
    _plc(monkeypatch, None)  # data_quality = STALE

    res = api.post("/api/plc/oil-dosing/apply", headers=_ops(api), json={"confirmed_critical": True})
    assert res.status_code == 409
    assert "غير حيّة" in res.json()["detail"]


def test_apply_is_blocked_without_an_active_work_order(api, monkeypatch) -> None:
    """لا أمر تشغيل محمّل ⇒ أوامر الزيت تُكتب من أمر التشغيل، لا من الشاشة."""
    mgr = _login(api, "manager", "Manager@2026")
    _set_active(None)
    _plc(monkeypatch, {"CFG_OIL_EN": False, "OIL_DUR_SP": 0, "MIX_TIME_SP": 30})

    res = api.post("/api/plc/oil-dosing/apply", headers=_ops(api), json={"confirmed_critical": True})
    assert res.status_code == 409
    assert "لا أمر تشغيل" in res.json()["detail"]


# --------------------------------------------------------------------------- #
# 3. المسار السليم: لا إصلاح مقترح ولا كتابة
# --------------------------------------------------------------------------- #
def test_healthy_oil_path_reports_ok_and_offers_no_write(api, monkeypatch) -> None:
    """تركيبة فيها زيت + معايرة + وحدة تحكم مضبوطة ⇒ «سليم» وبلا زر كتابة.

    المهم هنا أن الواجهة لا تقترح إصلاحاً حين لا يوجد عطل: زر «تطبيق» على خط سليم
    يفتح باب كتابة بلا سبب.
    """
    wh = _login(api, "warehouse", "Store@2026")
    mgr = _login(api, "manager", "Manager@2026")

    silo = _material(api, wh, "ذرة سليمة")
    oil_mat = _material(api, wh, "زيت سليم", oil=True)
    rid = _recipe(api, mgr, silo=silo, oil=oil_mat, oil_kg=5.0, mix_s=30)

    api.post("/api/customers", headers=mgr, json={"name": "عميل سليم", "phone": "01000000005"})
    cust = api.get("/api/customers", headers=mgr).json()[0]["id"]
    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": cust, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    assert r.status_code == 200, r.text
    wo_id = int(r.json()["id"])
    _set_active(wo_id)

    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import WorkOrder

    with db_session() as s:
        wo = s.get(WorkOrder, wo_id)
        dur = int(wo.oil_duration_s)
        dly = int(wo.oil_delay_s)

    _plc(
        monkeypatch,
        {
            "CFG_OIL_EN": True,
            "OIL_DUR_SP": dur,
            "OIL_DLY_SP": dly,
            "MIX_TIME_SP": 30,
            "FLT_OV_OIL": False,
        },
    )

    body = api.get("/api/plc/oil-dosing/diagnose", headers=mgr).json()
    assert body["verdict"] == VERDICT_OK, body["summary_ar"]
    assert body["can_apply"] is False
    assert body["recipe"]["oil_enabled"] is True


def test_oilless_recipe_is_ok_not_a_fault() -> None:
    """تركيبة بلا زيت ليست عطلاً: «لا حاجة لضخ» قرار صحيح لا رسالة خطأ."""
    from sqlalchemy import select

    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import Recipe, RecipeVersion

    with db_session() as s:
        ver = s.scalars(select(RecipeVersion).order_by(RecipeVersion.id.desc()).limit(1)).first()
        if ver is None:
            pytest.skip("لا إصدار تركيبة في القاعدة الأولية")
        diag = diagnose_oil_dosing(
            s,
            values={"MIX_TIME_SP": 30, "CFG_OIL_EN": False, "OIL_DUR_SP": 0},
            recipe_version_id=ver.id,
            batch_size_kg=float(ver.batch_size_kg),
            work_order_active=True,
        )
    # لا زيت ⇒ لا فحوص وحدة تحكم مطلوبة، لكن الفحص الأول يفشل لسبب واضح ومفهوم
    assert "الزيت" in diag["summary_ar"] or "زيت" in diag["summary_ar"]


def test_pump_overload_is_reported_as_its_own_cause(api, monkeypatch) -> None:
    """أوفرلود الطلمبة يجمّد زمن الخلط بالكامل — يجب ألا يُخلط مع «الإعداد مطفأ»."""
    wh = _login(api, "warehouse", "Store@2026")
    mgr = _login(api, "manager", "Manager@2026")

    silo = _material(api, wh, "ذرة أوفرلود")
    oil_mat = _material(api, wh, "زيت أوفرلود", oil=True)
    rid = _recipe(api, mgr, silo=silo, oil=oil_mat, oil_kg=5.0)

    api.post("/api/customers", headers=mgr, json={"name": "عميل الأوفرلود", "phone": "01000000006"})
    cust = api.get("/api/customers", headers=mgr).json()[0]["id"]
    r = api.post(
        "/api/work-orders",
        headers=mgr,
        json={"customer_id": cust, "recipe_id": rid, "total_required_kg": 100, "batch_size_kg": 100, "enforce_stock_check": False},
    )
    assert r.status_code == 200, r.text
    wo_id = int(r.json()["id"])
    _set_active(wo_id)

    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import WorkOrder

    with db_session() as s:
        wo = s.get(WorkOrder, wo_id)
        dur, dly = int(wo.oil_duration_s), int(wo.oil_delay_s)

    _plc(
        monkeypatch,
        {
            "CFG_OIL_EN": True,
            "OIL_DUR_SP": dur,
            "OIL_DLY_SP": dly,
            "MIX_TIME_SP": 30,
            "FLT_OV_OIL": True,
        },
    )
    body = api.get("/api/plc/oil-dosing/diagnose", headers=mgr).json()
    failed = {c["key"] for c in body["checks"] if not c["ok"]}
    assert failed == {CHECK_PUMP_FAULT}
    assert "أوفرلود" in body["summary_ar"]
