"""2.11.4 — استكمال الدورة من نقطة التوقف بالضبط (زمن الخلط ثم التفريغ) ثم فصل الخط.

**العطل كما وصفه المشغّل**

توقف الخط (كهرباء · إيقاف برنامج · دروب) في منتصف الدورة. عند إعادة التشغيل:
عدّاد زمن الخلط لا يعود يعدّ، فلا استكمال؛ وزمن الخلط المتبقي كان غير مقروء على
الشاشة مع أن الخط متوقف؛ ولا زر واحد يبدأ من مكان التوقف.

**الفيصل الذي طلبه المشغّل صراحةً**

* خلط لم ينتهٍ ⇒ استكمال يعدّ **ما تبقّى من الخلط ثم زمن التفريغ كاملاً**.
* خلط منتهٍ والتفريغ ناقص ⇒ تشغيل الخلاط (لا يُفرَّغ ساكناً) وعدّ **زمن التفريغ فقط**.
* في الحالتين: فصل الخط بعد الشحنة، والقرار للمشغّل — بلا استئناف للأمر القديم.

هذه الحراسات تثبّت: اشتقاق المرحلة من الأزمنة المحفوظة (لا من `MIX_STEP` الذي
يُصفَّر مع الإيقاف)، والترتيب الذي يمنع إسقاط الشحنة على بريمة ساكنة، وأن الاستكمال
لا يمسح ذاكرة الشحنة ولا يُقفل باتشة لم تُفرَّغ.
"""

from __future__ import annotations

import pytest

from pluto_scada.services.cycle_resume_service import (
    PHASE_DISCHARGING,
    PHASE_EMPTY,
    PHASE_MIXING,
    prepare_blockers,
    read_resume_plan,
    resume_steps,
)

# --------------------------------------------------------------------------- #
# 1) اشتقاق المرحلة — القلب المنطقي للطلب
# --------------------------------------------------------------------------- #
STOPPED = {
    "AUTO_MODE": False,
    "SYS_RUN": False,  # الإيقاف يصفّر SYS_RUN وMIX_STEP معاً
    "MIX_STEP": 0,
    "MIX_HAS_BCH": True,
    "DUMP_IN_PROG": False,
    "MIX_IS_EMPTY": False,
    "Q_GATE_MIX": False,
    "Q_MIXER": False,
    "Q_SC_MIX": False,
}


def test_stopped_mid_mix_is_detected_as_mixing_phase() -> None:
    """الخط توقف في منتصف الخلط: الزمن المنقضي محفوظ والمتبقي أكبر من صفر."""
    plan = read_resume_plan({**STOPPED, "MIX_ELAP_S": 25, "MIX_REM_S": 35, "MIX_TIME_SP": 60,
                             "DISCH_ELAP_S": 0, "DISCH_TM_SP": 20})
    assert plan.phase == PHASE_MIXING
    assert plan.mix_remaining_s == 35
    assert plan.mix_elapsed_s == 25
    # المدة المتوقعة = ما تبقّى من خلط + زمن التفريغ الكامل
    assert plan.estimated_s == 35 + 20


def test_mix_finished_but_discharge_incomplete_is_discharging_phase() -> None:
    """زمن الخلط انتهى والشحنة عالقة في البوابة: التفريغ فقط، بلا إعادة خلط."""
    plan = read_resume_plan({**STOPPED, "MIX_ELAP_S": 60, "MIX_REM_S": 0, "MIX_TIME_SP": 60,
                             "DISCH_ELAP_S": 8, "DISCH_TM_SP": 20})
    assert plan.phase == PHASE_DISCHARGING
    assert plan.disch_remaining_s == 12
    assert plan.estimated_s == 12, "يُعدّ ما تبقّى من التفريغ فقط — لا زمن خلط"


def test_mix_step_is_zero_while_stopped_so_phase_must_come_from_timers() -> None:
    """الحارس الأهم: `MIX_STEP` صفر بعد الإيقاف — لا يجوز الاعتماد عليه للحكم.

    لو بُني القرار على `MIX_STEP` لكان كل خط متوقف يُقرأ «خطوة 0» فتُفقد المرحلة.
    """
    values = {**STOPPED, "MIX_ELAP_S": 10, "MIX_REM_S": 50, "MIX_TIME_SP": 60,
              "DISCH_ELAP_S": 0, "DISCH_TM_SP": 20}
    assert values["MIX_STEP"] == 0
    assert read_resume_plan(values).phase == PHASE_MIXING


def test_no_declared_batch_reports_empty() -> None:
    plan = read_resume_plan({"MIX_HAS_BCH": False, "DUMP_IN_PROG": False, "MIX_IS_EMPTY": True,
                             "MIX_TIME_SP": 60, "MIX_ELAP_S": 60, "DISCH_TM_SP": 20})
    assert plan.phase == PHASE_EMPTY
    assert plan.has_stuck_batch is False
    assert plan.estimated_s == 0


def test_dump_in_progress_alone_is_treated_as_stuck_batch() -> None:
    """شحنة في الطريق إلى الحلة (`DUMP_IN_PROG`) شحنة عالقة أيضاً."""
    plan = read_resume_plan({**STOPPED, "MIX_HAS_BCH": False, "DUMP_IN_PROG": True,
                             "MIX_ELAP_S": 0, "MIX_TIME_SP": 60, "DISCH_TM_SP": 20})
    assert plan.has_stuck_batch is True
    assert plan.phase == PHASE_MIXING


def test_declared_remaining_is_preferred_but_sanity_checked() -> None:
    """`MIX_REM_S` من وحدة التحكم أدق؛ لكن قيمة شاذّة (أكبر من الضبط) تُهمَل وتُحسب."""
    good = read_resume_plan({**STOPPED, "MIX_ELAP_S": 20, "MIX_REM_S": 40, "MIX_TIME_SP": 60,
                             "DISCH_TM_SP": 20})
    assert good.mix_remaining_s == 40
    bad = read_resume_plan({**STOPPED, "MIX_ELAP_S": 20, "MIX_REM_S": 900, "MIX_TIME_SP": 60,
                            "DISCH_TM_SP": 20})
    assert bad.mix_remaining_s == 40, "قيمة مستحيلة لا تُعرض للمشغّل"


# --------------------------------------------------------------------------- #
# 2) شروط التشغيل والأسباب المفهومة
# --------------------------------------------------------------------------- #
def test_resume_requires_stopped_line_and_manual_mode() -> None:
    stuck = {**STOPPED, "MIX_ELAP_S": 10, "MIX_REM_S": 50, "MIX_TIME_SP": 60, "DISCH_TM_SP": 20}
    assert prepare_blockers(read_resume_plan(stuck)) == []

    running = prepare_blockers(read_resume_plan({**stuck, "SYS_RUN": True}))
    assert any("SYS_RUN" in b for b in running)

    auto = prepare_blockers(read_resume_plan({**stuck, "AUTO_MODE": True}))
    assert any("أوتوماتيكي" in b for b in auto)

    empty = prepare_blockers(read_resume_plan({**stuck, "MIX_HAS_BCH": False}))
    assert any("لا توجد شحنة" in b for b in empty)


# --------------------------------------------------------------------------- #
# 3) التسلسل: الترتيب هو الأمان
# --------------------------------------------------------------------------- #
def test_mixing_phase_sequence_completes_mix_then_discharges() -> None:
    plan = read_resume_plan({**STOPPED, "MIX_ELAP_S": 25, "MIX_REM_S": 35, "MIX_TIME_SP": 60,
                             "DISCH_ELAP_S": 0, "DISCH_TM_SP": 20})
    keys = [s["key"] for s in resume_steps(plan)]
    assert keys == ["stop", "manual", "mix", "disch", "stop_end"]
    # الخطوة الثالثة تذكر الزمن المتبقي الفعلي، لا زمن الخلط الكامل
    assert "35" in resume_steps(plan)[2]["title_ar"]


def test_discharging_phase_sequence_runs_mixer_then_discharge_only() -> None:
    plan = read_resume_plan({**STOPPED, "MIX_ELAP_S": 60, "MIX_REM_S": 0, "MIX_TIME_SP": 60,
                             "DISCH_ELAP_S": 8, "DISCH_TM_SP": 20})
    keys = [s["key"] for s in resume_steps(plan)]
    assert keys == ["stop", "manual", "mixer_on", "disch", "stop_end"]
    assert "12" in resume_steps(plan)[3]["title_ar"], "يعرض المتبقي من التفريغ لا الكامل"
    # الخلاط خطوة مستقلة قبل التفريغ — لا تفريغ من حلة ساكنة
    assert keys.index("mixer_on") < keys.index("disch")


def test_no_sequence_for_an_empty_mixer() -> None:
    assert resume_steps(read_resume_plan({"MIX_TIME_SP": 60, "DISCH_TM_SP": 20})) == []


# --------------------------------------------------------------------------- #
# 4) مستوى الـ API: النقاط موصولة، والرفض مفهوم، والتسلسل يصل للـ PLC بالترتيب
# --------------------------------------------------------------------------- #
@pytest.fixture()
def api(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from pluto_scada import config
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.main import app
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    db = tmp_path / "cycle.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db)
    bootstrap_database()
    rt.load_config_from_db()

    with TestClient(app) as client:
        rt._cached_values = {**STOPPED, "MIX_ELAP_S": 20, "MIX_REM_S": 40, "MIX_TIME_SP": 60,
                             "DISCH_ELAP_S": 0, "DISCH_REM_S": 20, "DISCH_TM_SP": 20}
        rt._last_fresh_monotonic = time.monotonic()
        rt.driver.metrics.connected = True
        rt.operating_mode = "CONTROL_ENABLED"
        yield client
    rt._cached_values = {}
    rt._last_fresh_monotonic = None
    rt.driver.metrics.connected = False
    rt.operating_mode = "READ_ONLY"


def _operator(client) -> dict:
    r = client.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_api_exposes_saved_timers_while_the_line_is_stopped(api) -> None:
    """«أول ما أشوف على الشاشة: في زمن متبقٍ للخلاط مع أن الخط متوقف»."""
    h = _operator(api)
    r = api.get("/api/plc/mixer/cycle-state", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["phase"] == PHASE_MIXING
    assert data["mix_remaining_s"] == 40
    assert data["mix_elapsed_s"] == 20
    assert data["disch_time_sp"] == 20
    assert data["can_resume"] is True
    assert data["sys_run"] is False


def test_api_blocks_resume_without_field_confirmation(api) -> None:
    h = _operator(api)
    r = api.post("/api/plc/mixer/cycle-resume", headers=h, json={"hold_s": 5.0})
    assert r.status_code == 400
    assert "الفحص الميداني" in r.json()["detail"]


def test_api_resume_runs_the_ordered_sequence_and_stops_the_line(api, monkeypatch) -> None:
    """التسلسل الفعلي: ساقية ← بريمة ← خلاط ← انتظار ← بوابة ← غلق ← فصل."""
    import time as _time

    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    writes: list[str] = []
    values = rt._cached_values

    async def fake_write(*, symbol, value, username, user_role, command_token=None):
        writes.append(symbol)
        # محاكاة مبسطة لاستجابة الوحدة للأزمنة: التفريغ ينتهي بعد فترة قصيرة
        if symbol == "SW_GATE_MIX":
            values["Q_GATE_MIX"] = not values.get("Q_GATE_MIX")
            if not values["Q_GATE_MIX"]:
                values["MIX_HAS_BCH"] = False
                values["MIX_IS_EMPTY"] = True
        elif symbol == "SW_MIXER":
            values["Q_MIXER"] = not values.get("Q_MIXER")
        elif symbol == "SW_SC_MIX":
            values["Q_SC_MIX"] = not values.get("Q_SC_MIX")
        elif symbol == "SW_SAQ_FIN":
            values["Q_SAQ_FIN"] = not values.get("Q_SAQ_FIN")
        rt._cached_values = dict(values)
        rt._last_fresh_monotonic = _time.monotonic()
        rt.driver.metrics.connected = True
        return {"ok": True, "confirmed": True}

    monkeypatch.setattr(rt, "execute_write", fake_write)
    # تقصير الانتظار الحقيقي في التسلسل حتى لا يستغرق الاختبار دقيقة
    monkeypatch.setattr("pluto_scada.api.plc_routes.asyncio.sleep", lambda *_a, **_k: _noop())
    monkeypatch.setattr(rt, "get_public_state", _fast_state(rt))

    h = _operator(api)
    r = api.post(
        "/api/plc/mixer/cycle-resume",
        headers=h,
        json={"hold_s": 5.0, "confirmed_physically_checked": True},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["line_stopped"] is True
    assert data["phase"] == PHASE_MIXING

    # الترتيب: نهاية الخط قبل البوابة، والخلاط قبل التفريغ
    assert writes[0] == "SW_SAQ_FIN"
    assert writes[1] == "SW_SC_MIX"
    assert writes[2] == "SW_MIXER"
    assert "SW_GATE_MIX" in writes
    # البوابة تُفتح ثم تُغلق
    assert writes.count("SW_GATE_MIX") == 2
    # ولا مسح لبت الذاكرة من الساسكادا
    assert "MIX_HAS_BCH" not in writes


async def _noop() -> None:
    return None


def _fast_state(rt):
    """حالة سريعة: كل قراءة تُبقي الطزاجة حيّة حتى لا يصير التسلسل CACHED أثناء الاختبار."""
    import time as _time

    orig = rt.get_public_state

    def wrapper():
        rt._last_fresh_monotonic = _time.monotonic()
        rt.driver.metrics.connected = True
        return orig()

    return wrapper
