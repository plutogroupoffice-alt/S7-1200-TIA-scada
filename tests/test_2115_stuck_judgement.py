"""2.11.5 — الشحنة «العالقة» تُعلن نفسها فقط حين يتوقف الخط فعلاً.

**العطل الميداني (بكلمات المشغّل)**

> «يظهر لي شحنة عالقة في الخلاط، حول مفتاح الوضع إلى يدوي، وزر تفريغ الشحنة…
> رغم أن الخط في حالة تشغيل أوتوماتيك والمعدات تعمل. يجب أن تكون هذه العبارة
> وهذا الزر موجودين فقط في حالة وجود شحنة عالقة وليس هناك معدات تعمل، تحديداً
> الخلاط وبريمة تحت الخلاط وساقية المنتج النهائي.»

**السبب الجذري**

``MIX_HAS_BCH`` مرفوع **طوال الدورة الطبيعية** وليس عند العطل:
يرفعه برنامج وحدة التحكم في شبكة 220 لحظة تفريغ الميزان، ويحرّره في شبكة 239
بعد انتهاء زمن التفريغ. أي أن كل ثانية خلط سليمة تحمل ``MIX_HAS_BCH = 1``.

الحكم القديم في الساسكادا كان يقرأ البت وحده:

    has_stuck_batch = mix_has_bch or dump_in_prog

فكان الشريط التحذيري وزرا «الاستكمال» و«التفريغ» تظهر والخط ينتج أوتوماتيكياً —
وهو ما رصده المشغّل. الحكم الصحيح يحتاج شرطين لا شرطاً واحداً:

    شحنة عالقة = شحنة في الذاكرة  ∧  الخط ليس في دورة أوتوماتيكية سليمة

وهذه الحراسات تثبّت الشرطين، وتثبّت أن الحالة الطبيعية لا تنتج أي زر ولا شريط.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pluto_scada.services.cycle_resume_service import (
    PHASE_DISCHARGING,
    PHASE_EMPTY,
    PHASE_MIXING,
    read_resume_plan,
)
from pluto_scada.services.mixer_drain_service import read_stuck_batch_state

# --------------------------------------------------------------------------- #
# لقطات وسوم من الخط الحقيقي (الأسماء كما في MIXING_LINE_VARS.CSV)
# --------------------------------------------------------------------------- #
def _values(**overrides) -> dict:
    """خط **يعمل أوتوماتيكياً** بمعداته وباتشة في مرحلة الخلط.

    هذه هي اللقطة التي أبلغ عنها المشغّل: كل شيء سليم، والبت مرفوع لأن البرنامج
    يرفعه في كل دورة.
    """
    base = {
        "MIX_HAS_BCH": True,
        "DUMP_IN_PROG": False,
        "MIX_IS_EMPTY": False,
        "MIX_STEP": 50,
        "AUTO_MODE": True,
        "SYS_RUN": True,
        "AUTO_STEP": 9,
        "Q_GATE_MIX": False,
        "Q_MIXER": True,
        "Q_SC_MIX": True,
        "Q_SAQ_FIN": True,
        "MAN_OK_MXG": True,
        "MIX_ELAP_S": 12,
        "MIX_REM_S": 18,
        "MIX_TIME_SP": 30,
        "DISCH_ELAP_S": 0,
        "DISCH_REM_S": 10,
        "DISCH_TM_SP": 10,
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------- #
# 1. اللقطة الطبيعية: لا شحنة عالقة مهما كان البت
# --------------------------------------------------------------------------- #
def test_normal_running_cycle_is_not_a_stuck_batch() -> None:
    """دورة أوتوماتيكية سليمة بمعداتها ⇒ لا شحنة عالقة ولا أزرار.

    هذا هو جوهر شكوى المشغّل: البت مرفوع، والمعدات تعمل، فلا يجوز إعلان عُلوق.
    """
    st = read_stuck_batch_state(_values())

    assert st.mix_has_bch is True, "البت يبقى مقروءاً كما هو — لا نخفي الواقع"
    assert st.batch_in_memory is True
    assert st.line_energised is True
    assert st.has_stuck_batch is False, "دورة أوتوماتيكية شغّالة ليست شحنة عالقة"


def test_resume_plan_agrees_with_the_drain_judgement() -> None:
    """خطة الاستكمال تقرأ نفس الواقع: مرحلة خلط، لكن لا شحنة عالقة.

    ``phase`` يبقى MIXING (الأزمنة تقول إننا داخل الخلط)، لكن ``has_stuck_batch``
    خطأ — وهما معلومتان مختلفتان عمداً: الشاشة تعرض الزمن من الأولى، والزر من الثانية.
    """
    plan = read_resume_plan(_values())

    assert plan.phase == PHASE_MIXING
    assert plan.batch_in_memory is True
    assert plan.line_energised is True
    assert plan.has_stuck_batch is False


# --------------------------------------------------------------------------- #
# 2. الحالة الحقيقية: الخط متوقف والشحنة في الذاكرة
# --------------------------------------------------------------------------- #
def test_stopped_line_with_charge_in_memory_is_stuck() -> None:
    """الخط متوقف، الوضع يدوي، والمعدات ساكنة، والشحنة معلنة ⇒ عُلوق حقيقي."""
    st = read_stuck_batch_state(
        _values(AUTO_MODE=False, SYS_RUN=False, Q_MIXER=False, Q_SC_MIX=False, Q_SAQ_FIN=False)
    )

    assert st.batch_in_memory is True
    assert st.line_energised is False
    assert st.has_stuck_batch is True


def test_stopped_line_after_mix_finished_is_discharge_phase_stuck() -> None:
    """الخلط انتهى والتفريغ ناقص ⇒ شحنة عالقة في مرحلة التفريغ (الحالة الثانية)."""
    v = _values(
        AUTO_MODE=False,
        SYS_RUN=False,
        MIX_STEP=0,  # الإيقاف يصفّر الخطوة — لا يُعتمد عليها
        MIX_ELAP_S=30,
        MIX_REM_S=0,
        DISCH_ELAP_S=4,
        DISCH_REM_S=6,
        Q_MIXER=False,
        Q_SC_MIX=False,
        Q_SAQ_FIN=False,
    )
    st = read_stuck_batch_state(v)
    plan = read_resume_plan(v)

    assert st.has_stuck_batch is True
    assert plan.phase == PHASE_DISCHARGING
    assert plan.disch_remaining_s == 6
    assert plan.has_stuck_batch is True


# --------------------------------------------------------------------------- #
# 3. حالات حدّية
# --------------------------------------------------------------------------- #
def test_no_charge_in_memory_is_never_stuck_even_if_line_stopped() -> None:
    """لا بت شحنة ولا تفريغ جارٍ ⇒ لا شحنة، ولو كان الخط متوقفاً."""
    st = read_stuck_batch_state(
        _values(
            MIX_HAS_BCH=False,
            DUMP_IN_PROG=False,
            MIX_IS_EMPTY=True,
            AUTO_MODE=False,
            SYS_RUN=False,
            Q_MIXER=False,
            Q_SC_MIX=False,
            Q_SAQ_FIN=False,
        )
    )
    assert st.batch_in_memory is False
    assert st.has_stuck_batch is False
    assert read_resume_plan(
        _values(MIX_HAS_BCH=False, DUMP_IN_PROG=False, AUTO_MODE=False, SYS_RUN=False)
    ).phase == PHASE_EMPTY


def test_dump_in_progress_inside_a_running_cycle_is_not_stuck() -> None:
    """``DUMP_IN_PROG`` أثناء دورة أوتوماتيكية هو تفريغ طبيعي داخل البرنامج، لا عُلوق."""
    st = read_stuck_batch_state(_values(MIX_HAS_BCH=False, DUMP_IN_PROG=True))
    assert st.batch_in_memory is True
    assert st.has_stuck_batch is False


def test_auto_mode_with_the_line_stopped_counts_as_stuck() -> None:
    """مفتاح الوضع على أوتوماتيكي والخط **متوقف** والشحنة في الذاكرة ⇒ شحنة عالقة.

    الحالة الواقعية بعد انقطاع الكهرباء أو إيقاف البرنامج: المفتاح لم يُحرَّك، لكن
    الدورة لم تعد تعمل. هذه أخطر لقطة لأن `AUTO_MODE` وحدها كانت تكفي سابقاً
    لكي «يبدو» الخط في دورة، بينما الحقيقة أنه متوقف بشحنة محتجزة.
    """
    st = read_stuck_batch_state(
        _values(AUTO_MODE=True, SYS_RUN=False, Q_MIXER=False, Q_SC_MIX=False, Q_SAQ_FIN=False)
    )
    assert st.has_stuck_batch is True


def test_hung_cycle_inside_a_running_auto_is_left_to_the_operator() -> None:
    """دورة أوتوماتيكية قائمة بمعدات ساكنة: الساسكادا **لا** تقرّر نيابة عن البرنامج.

    هذا قرار مقصود: الساسكادا لا تعلن «عُلوقاً» ما دام البرنامج يرى نفسه في دورة
    (`AUTO_MODE ∧ SYS_RUN`)، لأن أي لحظة انتقال بين الباتشات تُطفئ الخلاط لحظة —
    وإعلان العُلوق عندها يعطي وميضاً كاذباً على الشاشة، وهو نفس العطل الذي نُصلحه.
    الطريق الصحيح أن يضغط المشغّل «إيقاف فوري» (وهو ما يفعله أصلاً عند تعليق الخط)،
    وبعدها يتحول الحكم فوراً إلى شحنة عالقة ويظهر الزر — كما يثبت السطر التالي.
    """
    running = _values(AUTO_MODE=True, SYS_RUN=True, Q_MIXER=False, Q_SC_MIX=False, Q_SAQ_FIN=False)
    assert read_stuck_batch_state(running).has_stuck_batch is False

    stopped = dict(running, SYS_RUN=False)
    assert read_stuck_batch_state(stopped).has_stuck_batch is True, (
        "بمجرد الإيقاف يجب أن تظهر الشحنة العالقة والزر — لا انتظار ولا تخمين"
    )


# --------------------------------------------------------------------------- #
# 4. الشاشتان تقرآن نفس الحكم: لا تناقض بين الشريط ولوحة المفاتيح
# --------------------------------------------------------------------------- #
def test_both_services_return_the_same_verdict() -> None:
    """``/mixer/stuck-batch`` و``/mixer/cycle-state`` حكمان لشاشة واحدة — يجب أن يتفقا."""
    cases = [
        _values(),  # دورة طبيعية
        _values(AUTO_MODE=False, SYS_RUN=False, Q_MIXER=False, Q_SC_MIX=False, Q_SAQ_FIN=False),
        _values(MIX_HAS_BCH=False, DUMP_IN_PROG=False, MIX_IS_EMPTY=True),
        _values(Q_MIXER=False),  # خلاط متوقف داخل دورة أوتوماتيكية
    ]
    for v in cases:
        assert read_stuck_batch_state(v).has_stuck_batch == read_resume_plan(v).has_stuck_batch


# --------------------------------------------------------------------------- #
# 5. عبر الـ API: نفس الاستنتاج من نقطتي الشاشة الفعليتين
# --------------------------------------------------------------------------- #
@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.main import app
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "stuck_judgement.sqlite3"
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


def _headers(client: TestClient) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _seed(values: dict) -> None:
    """نضع اللقطة في كاش التشغيل كما لو وصلت من وحدة التحكم الحيّة."""
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    rt._cached_values = dict(values)


def test_api_hides_the_buttons_during_a_healthy_cycle(api, monkeypatch) -> None:
    """الخط ينتج أوتوماتيكياً: النقطتان تقولان «لا شحنة عالقة» ولا يظهر زر."""
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    monkeypatch.setattr(rt, "get_public_state", lambda: {"values": _values(), "data_quality": "LIVE"})
    h = _headers(api)

    stuck = api.get("/api/plc/mixer/stuck-batch", headers=h).json()
    cycle = api.get("/api/plc/mixer/cycle-state", headers=h).json()

    assert stuck["has_stuck_batch"] is False
    assert stuck["batch_in_memory"] is True, "البت مرفوع — والواجهة تحتاج أن تعرف الفرق"
    assert stuck["line_energised"] is True
    assert cycle["has_stuck_batch"] is False
    assert cycle["line_energised"] is True
    assert cycle["phase"] == PHASE_MIXING


def test_api_shows_the_buttons_when_the_line_is_really_stopped(api, monkeypatch) -> None:
    """نفس الوسوم بعد الإيقاف: الشحنة عالقة، والزر يجب أن يظهر."""
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    stopped = _values(AUTO_MODE=False, SYS_RUN=False, Q_MIXER=False, Q_SC_MIX=False, Q_SAQ_FIN=False)
    monkeypatch.setattr(rt, "get_public_state", lambda: {"values": stopped, "data_quality": "LIVE"})
    h = _headers(api)

    stuck = api.get("/api/plc/mixer/stuck-batch", headers=h).json()
    cycle = api.get("/api/plc/mixer/cycle-state", headers=h).json()

    assert stuck["has_stuck_batch"] is True
    assert cycle["has_stuck_batch"] is True
    assert cycle["mix_remaining_s"] == 18
