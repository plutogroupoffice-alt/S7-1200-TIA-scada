# -*- coding: utf-8 -*-
"""2.11.6 — اختبارات تعديل برنامج وحدة التحكم: استكمال عدّ الزمن من نقطة التوقف.

هذه النسخة **تعدّل `MAIN_MAIN.ilp` نفسه** (بموافقة المالك) بعد أن ثبت أن الشكوى
«التايمر واقف على قيمته القديمة حتى في الاتش إم آي» سببها أن العدّ محصور في
الحالة الأوتوماتيكية. الشبكات 384–389 تفتح مسار عدّ يدوي مربوطاً بالمخارج الفعلية.

الاختبارات هنا ثلاثة أنواع:

1. **بنيوية على الملف**: الشبكات موجودة بشروطها الصحيحة، والعلم يُصفَّر في كل
   مسار سلامة (49/50 · 57 · 64)، ولا تصفير جديد للأزمنة المحفوظة.
2. **تكافؤ مع المحاكي**: نفس السيناريو على `KincoPLCSimulator` — الزمن يتقدّم
   بعد الإيقاف، ولا يتجاوز المطلوب، ولا يخلط بعد اكتمال الخلط.
3. **واجهة API**: العلم يُكتب عبر `execute_write` وحده، ويُرفض في الحالات الخاطئة.
"""
from __future__ import annotations

import pathlib
import re

import pytest
from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parents[1]
ILP = ROOT / "MAIN_MAIN.ilp"
CSV = ROOT / "MIXING_LINE_VARS.CSV"


# --------------------------------------------------------------------------- #
# أدوات قراءة الملف
# --------------------------------------------------------------------------- #
def _text() -> str:
    return ILP.read_bytes().decode("cp1256").replace("\r\n", "\n")


def _network(no: int) -> list[str]:
    out: list[str] = []
    inside = False
    for line in _text().split("\n"):
        s = line.strip()
        m = re.fullmatch(r"\(\* Network (\d+) \*\)", s)
        if m:
            inside = int(m.group(1)) == no
            continue
        if inside and s and not s.startswith("(*"):
            out.append(s)
    return out


# --------------------------------------------------------------------------- #
# 1) البنية: الشبكات الجديدة وشروطها
# --------------------------------------------------------------------------- #
def test_old_program_had_no_manual_counting_path() -> None:
    """التشخيص الذي بني عليه التعديل: الشكوى كانت حقيقية لا وهم شاشة."""
    for net in (226, 237):
        lines = _network(net)
        text = "\n".join(lines)
        assert "SYS_RUN" in text and "AUTO_MODE" in text, (
            f"الشبكة {net} تغيّرت: صار العدّ ممكناً بلا دورة أوتوماتيكية — راجع التعديل"
        )


def test_new_networks_exist_with_the_right_guards() -> None:
    """384/385: عدّ يدوي بشرط العلم، مربوطة بالمخارج الفعلية وسلامة المعدّات."""
    for net, counter, sp in ((384, "MIX_ELAP_S", "MIX_TIME_SP"), (385, "DISCH_ELAP_S", "DISCH_TM_SP")):
        lines = _network(net)
        assert lines, f"الشبكة {net} مفقودة من البرنامج"
        text = "\n".join(lines)
        assert "RESUME_CONT" in text, f"الشبكة {net} لا تشترط علم الاستكمال"
        assert "ANDN    AUTO_MODE" in text, f"الشبكة {net} تعمل في الأوتوماتيكي أيضاً — تعارض مع 226/237"
        assert "PLS_1SEC" in text, f"الشبكة {net} لا تعدّ بنبضة الثانية"
        assert f"ADD     1, {counter}" in text, f"الشبكة {net} لا تزيد {counter}"
        assert f"LT      {counter}, {sp}" in text, f"الشبكة {net} قد تتجاوز الزمن المطلوب"
        assert "FLT_ESTOP" in text, f"الشبكة {net} تعدّ أثناء الطوارئ"


def test_mix_counting_requires_a_turning_mixer_and_a_closed_gate() -> None:
    """زمن الخلط يتقدّم فقط والخلاط دائر وبوابته مغلقة — لا يعدّ عدّاً وهمياً."""
    text = "\n".join(_network(384))
    assert "AND     Q_MIXER" in text
    assert "ANDN    Q_GATE_MIX" in text
    assert "OK_MXG_CLS" in text


def test_discharge_counting_requires_the_open_gate_over_running_equipment() -> None:
    """زمن التفريغ يتقدّم فقط والبوابة مفتوحة فوق بريمة وساقية دارتين."""
    text = "\n".join(_network(385))
    assert "AND     Q_GATE_MIX" in text
    assert "AND     Q_SC_MIX" in text
    assert "AND     Q_SAQ_FIN" in text


def test_continuation_flag_is_cleared_on_every_safety_path() -> None:
    """العلم لا يبقى معلّقاً: يُصفَّر مع تحرير الشحنة والإيقاف وتبديل الوضع."""
    for net in (50, 57, 64):
        assert any(ln.startswith("R ") and "RESUME_CONT" in ln for ln in _network(net)), (
            f"الشبكة {net} لا تصفّر RESUME_CONT — قد يبقى العدّ شغّالاً بلا إشراف"
        )


def test_continuation_never_zeroes_the_saved_times() -> None:
    """التعديل يضيف عدّاً فقط: لا تصفير جديد قد يمحو القيمة المحفوظة."""
    allowed = {50, 220, 234}
    found: set[int] = set()
    current = None
    for line in _text().split("\n"):
        s = line.strip()
        m = re.fullmatch(r"\(\* Network (\d+) \*\)", s)
        if m:
            current = int(m.group(1))
            continue
        if current and s.startswith("MOVE") and ("0, MIX_ELAP_S" in s or "0, DISCH_ELAP_S" in s):
            found.add(current)
    assert found <= allowed, f"تصفير غير متوقع في الشبكات {sorted(found - allowed)}"


def test_symbols_documented_in_the_three_kinco_files() -> None:
    """الوسوم الثلاثة موجودة في ملف وسوم البرنامج وشاشة DTools — وإلا لن تُكتب."""
    csv_text = CSV.read_bytes().decode("utf-8-sig")
    for sym, addr in (("RESUME_CONT", "%M60.0"), ("RESUME_MIX_DONE", "%M60.1"), ("RESUME_DISCH_DONE", "%M60.2")):
        assert f"{sym},{addr}" in csv_text, f"{sym} غير موثّق في MIXING_LINE_VARS.CSV"

    kgv = (ROOT / "VAR_GLOBAL.kgv").read_bytes().decode("cp1256")
    assert re.search(r"RESUME_CONT\s+AT\s+%M60\.0\s*:\s*BOOL", kgv)

    dtools = (ROOT / "HMI_DTOOLS_TAGS.csv").read_bytes()[2:].decode("utf-16-le")
    assert '"RESUME_CONT"' in dtools and '"=60.0"' in dtools, "وسم الاستكمال غير موجود في شاشة DTools"


# --------------------------------------------------------------------------- #
# 2) التكافؤ مع المحاكي
# --------------------------------------------------------------------------- #
@pytest.fixture()
def sim():
    from tests.plc_test_harness import KincoPLCSimulator

    s = KincoPLCSimulator(speed_multiplier=1.0)
    s.reset_to_defaults()
    return s


def _manual_with_batch(sim, *, mix_elap=25, mix_sp=60, disch_elap=0, disch_sp=20):
    """خط متوقف، يدوي، وفيه شحنة معلنة بزمن مجمّد — الحالة الميدانية نفسها."""
    r = sim.raw
    r.update(
        {
            "AUTO_MODE": False,
            "SYS_RUN": False,
            "MIX_HAS_BCH": True,
            "DUMP_IN_PROG": False,
            "MIX_STEP": 0,
            "MIX_ELAP_S": mix_elap,
            "MIX_TIME_SP": mix_sp,
            "MIX_REM_S": max(0, mix_sp - mix_elap),
            "DISCH_ELAP_S": disch_elap,
            "DISCH_TM_SP": disch_sp,
            "DISCH_REM_S": max(0, disch_sp - disch_elap),
            "CFG_OIL_EN": False,
        }
    )
    # المحاكي يشتقّ المخارج الفيزيائية من النقاط المساعدة + السماحية (شبكات 248–253).
    # نضع الحالة كما تكون على الخط فعلًا، فتُشتق المخارج بلا ادّعاء.
    for k in ("AUX_MAN_MIX", "AUX_MAN_SCMX", "AUX_MAN_SQFN", "AUX_MAN_MXG"):
        r[k] = False
    r["MAN_OK_MIX"] = True
    r["MAN_OK_SCMX"] = True
    r["MAN_OK_SQFN"] = True
    r["MAN_OK_MXG"] = True
    return sim


def _mixer_running(sim) -> None:
    """المشغّل ضغط زر الخلاط اليدوي مرة: يدور ويبقى دائراً."""
    sim.raw["AUX_MAN_MIX"] = True
    sim.step(0.01)


def _discharge_equipment(sim, *, gate_open: bool) -> None:
    """المشغّل شغّل البريمة والساقية وفتح بوابة التفريغ (أو أبقاها مغلقة)."""
    sim.raw["AUX_MAN_SCMX"] = True
    sim.raw["AUX_MAN_SQFN"] = True
    sim.raw["AUX_MAN_MXG"] = bool(gate_open)
    sim.step(0.01)


def _run(sim, seconds: float, dt: float = 0.5) -> None:
    """تقديم الزمن بخطوات — المحاكي يقيّد كل خطوة بسقف داخلي.

    ⚠ المحاكي لا يعدو نصف ثانية لكل ثانية نداء (سقف ``min(2.0, dt)`` ثم شرط
    «ثانية كاملة»)، لذلك نضاعف عدد النداءات مقارنة بالزمن المطلوب.
    """
    steps = int(round(seconds / dt)) * 2
    for _ in range(steps):
        sim.step(dt)


def test_counter_advances_from_the_stop_point_after_the_plc_change(sim) -> None:
    """جوهر شكوى المشغّل: الزمن يتقدّم من 25 ولا يبدأ من صفر."""
    _manual_with_batch(sim, mix_elap=25, mix_sp=60)
    sim.raw["RESUME_CONT"] = True
    _mixer_running(sim)               # الخلاط دائر بأمر يدوي وبوابته مغلقة

    _run(sim, 10)
    elapsed = int(sim.raw["MIX_ELAP_S"])
    assert elapsed > 25, f"الزمن لم يتحرك بعد التعديل — بقي {elapsed}"
    assert elapsed <= 60, "تجاوز الزمن المطلوب"


def test_counter_is_frozen_without_the_flag(sim) -> None:
    """بلا العلم لا عدّ — فلا يتغيّر سلوك البرنامج القديم لأحد لم يستخدم الميزة."""
    _manual_with_batch(sim, mix_elap=25, mix_sp=60)
    sim.raw["RESUME_CONT"] = False
    _mixer_running(sim)

    _run(sim, 10)
    assert int(sim.raw["MIX_ELAP_S"]) == 25


def test_counter_does_not_run_in_automatic_mode(sim) -> None:
    """العلم لا يتعارض مع العدّ الأوتوماتيكي: في الأوتوماتيكي المسار القديم وحده."""
    _manual_with_batch(sim, mix_elap=25, mix_sp=60)
    sim.raw["AUTO_MODE"] = True
    sim.raw["RESUME_CONT"] = True
    _mixer_running(sim)

    _run(sim, 8)
    assert int(sim.raw["MIX_ELAP_S"]) == 25, "عدّ الاستكمال عمل داخل الوضع الأوتوماتيكي"


def test_counter_stops_exactly_at_the_required_time(sim) -> None:
    """لا تجاوز: يتوقف عند زمن الخلط المطلوب ويُعلن الاكتمال."""
    _manual_with_batch(sim, mix_elap=55, mix_sp=60)
    sim.raw["RESUME_CONT"] = True
    _mixer_running(sim)

    _run(sim, 12)
    assert int(sim.raw["MIX_ELAP_S"]) == 60, f"لم يتوقف عند المطلوب: {sim.raw['MIX_ELAP_S']}"
    assert sim.raw["RESUME_MIX_DONE"] is True
    assert int(sim.raw["MIX_REM_S"]) == 0


def test_discharge_counter_advances_with_the_gate_open(sim) -> None:
    """المرحلة الثانية: بوابة التفريغ مفتوحة فوق بريمة وساقية دارتين."""
    _manual_with_batch(sim, mix_elap=60, mix_sp=60, disch_elap=5, disch_sp=20)
    sim.raw["RESUME_CONT"] = True
    _discharge_equipment(sim, gate_open=True)

    _run(sim, 8)
    elapsed = int(sim.raw["DISCH_ELAP_S"])
    assert elapsed > 5, f"زمن التفريغ لم يتحرك: {elapsed}"
    assert elapsed <= 20


def test_discharge_does_not_count_with_the_gate_closed(sim) -> None:
    """زمن التفريغ لا يتقدّم والبوابة مغلقة — المعدّات وحدها لا تعني تفريغاً."""
    _manual_with_batch(sim, mix_elap=60, mix_sp=60, disch_elap=5, disch_sp=20)
    sim.raw["RESUME_CONT"] = True
    _discharge_equipment(sim, gate_open=False)

    _run(sim, 8)
    assert int(sim.raw["DISCH_ELAP_S"]) == 5


def test_emergency_stop_ends_the_continuation(sim) -> None:
    """الطوارئ توقف العدّ فوراً — لا عدّ بلا إشراف."""
    _manual_with_batch(sim, mix_elap=25, mix_sp=60)
    sim.raw["RESUME_CONT"] = True
    _mixer_running(sim)
    _run(sim, 4)
    moved = int(sim.raw["MIX_ELAP_S"])
    assert moved > 25

    # المشغّل ضغط مفتاح الطوارئ الفيزيائي: المحاكي يشتقّ FLT_ESTOP من الدخل I_ESTOP
    sim.raw["I_ESTOP"] = True
    _run(sim, 6)
    assert sim.raw["FLT_ESTOP"] is True, "الطوارئ لم تُشتق من الدخل — سيناريو الاختبار غير صحيح"
    assert int(sim.raw["MIX_ELAP_S"]) == moved, "استمر العدّ أثناء الطوارئ"


# --------------------------------------------------------------------------- #
# 3) واجهة API
# --------------------------------------------------------------------------- #
@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "v2116c.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    from pluto_scada.main import app

    with TestClient(app) as client:
        yield client


def _operator(client):
    r = client.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class _FakeRuntime:
    def __init__(self, values, *, live=True):
        self.values = dict(values)
        self.writes = []
        self._live = live

    def get_public_state(self):
        return {"data_quality": "LIVE" if self._live else "STALE", "values": dict(self.values)}

    async def execute_write(self, *, symbol, value, username, user_role, command_token=None):
        self.writes.append((symbol, value))
        self.values[symbol] = value
        return {"ok": True, "symbol": symbol, "confirmed": True}


def _patch(monkeypatch, fake):
    import pluto_scada.api.plc_routes as routes

    monkeypatch.setattr(routes, "runtime_instance", fake)


def test_api_starts_the_continuation_through_the_audited_write_path(api, monkeypatch):
    fake = _FakeRuntime(
        {"AUTO_MODE": False, "SYS_RUN": False, "MIX_HAS_BCH": True, "MIX_ELAP_S": 25, "MIX_TIME_SP": 60,
         "DISCH_ELAP_S": 0, "DISCH_TM_SP": 20}
    )
    _patch(monkeypatch, fake)
    h = _operator(api)

    r = api.post(
        "/api/plc/mixer/resume-counters",
        headers=h,
        json={"enable": True, "confirmed_physically_checked": True},
    )
    assert r.status_code == 200, r.text
    assert fake.writes == [("RESUME_CONT", True)], "الكتابة لم تمرّ على المسار المُدقَّق وحده"
    assert "بدأ استكمال العدّ" in r.json()["message_ar"]


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"AUTO_MODE": True}, "أوتوماتيكي"),
        ({"SYS_RUN": True}, "الخط يعمل"),
        ({"MIX_HAS_BCH": False, "DUMP_IN_PROG": False}, "لا توجد شحنة"),
        ({"FLT_ESTOP": True}, "الطوارئ"),
        ({"ANY_OV_FLT": True}, "أوفرلود"),
    ],
)
def test_api_refuses_to_start_in_unsafe_states(api, monkeypatch, overrides, expected):
    base = {"AUTO_MODE": False, "SYS_RUN": False, "MIX_HAS_BCH": True, "MIX_TIME_SP": 60,
            "DISCH_TM_SP": 20, "MIX_ELAP_S": 25}
    base.update(overrides)
    fake = _FakeRuntime(base)
    _patch(monkeypatch, fake)
    h = _operator(api)

    r = api.post(
        "/api/plc/mixer/resume-counters",
        headers=h,
        json={"enable": True, "confirmed_physically_checked": True},
    )
    assert r.status_code == 400, r.text
    assert expected in r.json()["detail"]
    assert fake.writes == [], "أُرسل أمر في حالة غير آمنة"


def test_api_requires_a_physical_check_before_starting(api, monkeypatch):
    fake = _FakeRuntime({"AUTO_MODE": False, "SYS_RUN": False, "MIX_HAS_BCH": True})
    _patch(monkeypatch, fake)
    h = _operator(api)

    r = api.post("/api/plc/mixer/resume-counters", headers=h, json={"enable": True})
    assert r.status_code == 400
    assert "الفحص الميداني" in r.json()["detail"]
    assert fake.writes == []


def test_api_stopping_never_clears_the_saved_times(api, monkeypatch):
    """الإيقاف يخفض العلم فقط — الأزمنة المحفوظة تبقى كما هي."""
    fake = _FakeRuntime(
        {"AUTO_MODE": False, "SYS_RUN": False, "MIX_HAS_BCH": True, "RESUME_CONT": True,
         "MIX_ELAP_S": 37, "MIX_TIME_SP": 60, "DISCH_ELAP_S": 4, "DISCH_TM_SP": 20}
    )
    _patch(monkeypatch, fake)
    h = _operator(api)

    r = api.post("/api/plc/mixer/resume-counters", headers=h, json={"enable": False})
    assert r.status_code == 200, r.text
    assert fake.writes == [("RESUME_CONT", False)]
    assert fake.values["MIX_ELAP_S"] == 37 and fake.values["DISCH_ELAP_S"] == 4, "الأزمنة المحفوظة تغيّرت"


def test_state_endpoint_reports_where_the_time_stopped(api, monkeypatch):
    fake = _FakeRuntime(
        {"AUTO_MODE": False, "SYS_RUN": False, "MIX_HAS_BCH": True, "RESUME_CONT": True,
         "MIX_ELAP_S": 25, "MIX_TIME_SP": 60, "DISCH_ELAP_S": 0, "DISCH_TM_SP": 20}
    )
    _patch(monkeypatch, fake)
    h = _operator(api)

    data = api.get("/api/plc/mixer/resume-counters", headers=h).json()
    assert data["resume_active"] is True
    assert data["mix_elapsed_s"] == 25
    assert data["mix_remaining_s"] == 35
    assert data["mix_done"] is False
    assert data["disch_remaining_s"] == 20
