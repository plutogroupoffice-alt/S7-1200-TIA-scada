"""2.11.3 — الشحنة العالقة في الخلاط: تفريغ حقيقي ثم طلبية جديدة، بلا استئناف القديمة.

**العطل الميداني**

توقف الخط وسط الخلط، فبقي في وحدة التحكم ``MIX_HAS_BCH = 1`` وزمن خلط مجمَّد.
محاولة تحميل طلبية جديدة تُرفض: «توجد شحنة عالقة داخل الخلاط». الرفض صحيح —
البت سجلّ وحدة التحكم لشحنة مادية في الحلة، ومسحه من الساسكادا يجعل الوحدة تنسى
منتجاً حقيقياً ويكذب في العدادات.

**الحل**

برنامج وحدة التحكم فيه أصلاً (Network 49/50) الطريق الصحيح: فتح بوابة تفريغ
الخلاط في الوضع اليدوي ≥ 3 ثوانٍ → ``MAN_CLR_DN`` → تحرير ``MIX_HAS_BCH``
و``OIL_DONE_BCH`` و``DUMP_IN_PROG`` وتصفير أزمنة الشحنة. الناقص كان الساسكادا:
لا شرح، ولا تسلسل، ولا تحقق من الفراغ قبل السماح بالطلبية.

هذه الحراسات تثبّت أربعة أشياء:
1. قراءة الحكم من الوسوم الحقيقية (لا استنتاج من الأوزان).
2. رفض التفريغ حين لا يجوز (الخط يعمل / الوضع أوتوماتيكي / لا شحنة معلنة).
3. عدم السماح بأي مسح مباشر لبت الذاكرة — التحرير من وحدة التحكم فقط.
4. أن رفض الطلبية الجديدة صار يقول الطريق، لا أنه يسدّه.
"""

from __future__ import annotations

import pytest

from pluto_scada.services.mixer_drain_service import (
    DRAIN_HOLD_MIN_S,
    drain_sequence,
    prepare_blockers,
    read_stuck_batch_state,
)

# --------------------------------------------------------------------------- #
# لقطة وسوم نموذجية: خط متوقف ووسط الخلط، والشحنة معلنة
# --------------------------------------------------------------------------- #
STUCK_VALUES: dict = {
    "MIX_HAS_BCH": True,
    "DUMP_IN_PROG": False,
    "MIX_IS_EMPTY": False,
    "MIX_STEP": 50,
    "AUTO_MODE": False,
    "SYS_RUN": False,
    "Q_GATE_MIX": False,
    "Q_MIXER": False,
    "Q_SC_MIX": False,
    "Q_SAQ_FIN": False,
    "MAN_OK_MXG": True,
    "MIX_ELAP_S": 42,  # زمن خلط مجمَّد — لا يعني أن الشحنة اختفت
}


def _frozen(**overrides) -> dict:
    v = dict(STUCK_VALUES)
    v.update(overrides)
    return v


def test_stuck_batch_is_read_from_real_tags_not_inferred_from_weight() -> None:
    """الحكم يُقرأ من ``MIX_HAS_BCH`` وحده، لا من الوزن ولا من عدد الباتشات."""
    st = read_stuck_batch_state(_frozen())
    assert st.has_stuck_batch is True
    assert st.is_released is False
    assert st.mix_step == 50
    # 42 ثانية خلط مجمَّدة لا تعني أن الشحنة تفريغت — هذا جوهر العطل
    assert st.mix_has_bch is True


def test_released_only_when_memory_free_and_plc_declares_empty() -> None:
    """التحرير يحتاج شرطين معاً: ذاكرة حرة + إعلان ``MIX_IS_EMPTY`` من وحدة التحكم."""
    half = read_stuck_batch_state(_frozen(MIX_HAS_BCH=False, MIX_IS_EMPTY=False))
    assert half.has_stuck_batch is False
    assert half.is_released is False, "ذاكرة حرة بلا إعلان فراغ ليست فراغاً مؤكداً"

    full = read_stuck_batch_state(_frozen(MIX_HAS_BCH=False, MIX_IS_EMPTY=True, MIX_STEP=0))
    assert full.is_released is True


def test_dump_in_progress_also_blocks_a_new_order() -> None:
    """``DUMP_IN_PROG`` يعني شحنة في الطريق إلى الحلة — لا يُسمح بطلبية فوقها."""
    st = read_stuck_batch_state(_frozen(DUMP_IN_PROG=True))
    assert st.has_stuck_batch is True
    assert st.is_released is False


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"SYS_RUN": True}, "الخط في وضع التشغيل"),
        ({"AUTO_MODE": True}, "أوتوماتيكي"),
        ({"MIX_HAS_BCH": False, "MIX_IS_EMPTY": True}, "لا توجد شحنة عالقة"),
    ],
)
def test_drain_is_refused_when_the_conditions_are_wrong(overrides: dict, expected: str) -> None:
    """لا تفريغ والخط يعمل، ولا في الأوتوماتيكي، ولا بلا شحنة معلنة."""
    st = read_stuck_batch_state(_frozen(**overrides))
    blockers = prepare_blockers(st)
    assert blockers, "كان يجب رفض التفريغ"
    assert any(expected in b for b in blockers), blockers


def test_drain_allowed_only_when_line_is_stopped_manual_and_batch_declared() -> None:
    """الحالة الوحيدة المسموحة: متوقف + يدوي + شحنة معلنة."""
    st = read_stuck_batch_state(_frozen())
    assert prepare_blockers(st) == []


def test_sequence_order_prevents_dropping_product_on_a_stopped_screw() -> None:
    """الساقية قبل البريمة قبل البوابة — والانتظار بين الفتح والغلق.

    الشبكة 82 تشترط ``Q_SAQ_FIN`` قبل السماح للبريمة، والشبكة 84 تشترط البريمة
    قبل بوابة الخلاط. قلب الترتيب يُسقط الشحنة على بريمة ساكنة.
    """
    seq = drain_sequence()
    assert seq.index("SW_SAQ_FIN") < seq.index("SW_SC_MIX") < seq.index("SW_GATE_MIX")
    assert "WAIT_HOLD" in seq
    assert seq.index("WAIT_HOLD") < len(seq) - 1 and seq[-1] == "SW_GATE_MIX"


def test_hold_time_below_the_plc_window_is_rejected() -> None:
    """أقل من 5 ثوانٍ لا يترك وقتاً لمؤقت T37 (3 ثوانٍ) في وحدة التحكم."""
    assert DRAIN_HOLD_MIN_S == 5.0
    with pytest.raises(ValueError):
        drain_sequence(hold_s=3.0)


def test_drain_service_never_writes_the_batch_memory_bit_directly() -> None:
    """الحارس الأهم: لا وجود لأي مسار يكتب ``MIX_HAS_BCH`` من الساسكادا.

    لو كُتب البت مباشرة لصار التفريغ «إعلاناً» بلا منتج فعلي: الوحدة تنسى الشحنة،
    والعدادات تعلن إنتاجاً لم يخرج من الحلة.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "pluto_scada"
    for path in root.rglob("*.py"):
        # ملفات بايثون فقط — لا يُقرأ هنا MAIN_MAIN.ilp (المُرمَّز cp1256) إطلاقاً،
        # ولهذا تُستخدم علامات فردية حتى لا يلتبس على حارس `test_211_kinco_arabic`.
        text = path.read_text(encoding='utf-8')
        # لا يُسمح بوسم الذاكرة في أي مجموعة أوامر/كتابة
        for forbidden_ctx in ("WRITABLE_MOMENTARY_COILS", "WRITABLE_TOGGLE_COILS"):
            assert "MIX_HAS_BCH" not in text or forbidden_ctx not in text or path.name != "tag_catalog.py", (
                f"{path}: لا يجوز إدراج MIX_HAS_BCH في {forbidden_ctx}"
            )
        # ولا أي كتابة صريحة على الوسم
        assert 'symbol="MIX_HAS_BCH"' not in text
        assert "execute_write(symbol='MIX_HAS_BCH'" not in text


def test_dispatch_refusal_now_explains_the_way_out() -> None:
    """رسالة رفض الطلبية الجديدة تقول كيف يُفرَّغ الخلاط، لا أنها تمنع فقط."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "pluto_scada/services/production_service.py").read_text(
        encoding='utf-8'
    )
    start = src.index('if vals.get("MIX_HAS_BCH")')
    block = src[start : start + 900]
    assert "لا تُمسح الذاكرة برمجياً" in block
    assert "الوضع يدوي" in block
    assert "لا تُستأنف" in block


# --------------------------------------------------------------------------- #
# مستوى الـ API: النقاط الثلاث موصولة، والرفض يحمل سبباً مفهوماً
# --------------------------------------------------------------------------- #
@pytest.fixture()
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from pluto_scada import config
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.main import app
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    db = tmp_path / "drain.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db)
    bootstrap_database()
    rt.load_config_from_db()

    try:
        with TestClient(app) as client:
            # دورة حياة التطبيق تُعيد ضبط حالة التشغيل وتبدأ حلقة القراءة، لذلك
            # تُزرع اللقطة **بعد** `__enter__` وإلا محت الحلقة الوسوم.
            rt._cached_values = dict(STUCK_VALUES)
            rt._last_fresh_monotonic = __import__("time").monotonic()
            # الاتصال معلَن لأن ``compute_data_quality`` يعيد CACHED إذا كان المنفذ
            # غير متصل (وهذا هو الصواب ميدانياً) — والاختبار يفحص منطق التفريغ لا الكابل.
            rt.driver.metrics.connected = True
            rt.operating_mode = "CONTROL_ENABLED"
            yield client
    finally:
        rt._cached_values = {}
        rt._last_fresh_monotonic = None
        rt.driver.metrics.connected = False
        rt.operating_mode = "READ_ONLY"


def _operator(client) -> dict:
    r = client.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_api_reports_the_stuck_batch_and_the_single_next_step(api) -> None:
    """الشاشة تحتاج جملة واحدة: ما الخطوة التالية الآن؟"""
    h = _operator(api)
    r = api.get("/api/plc/mixer/stuck-batch", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["has_stuck_batch"] is True
    assert data["is_released"] is False
    assert data["can_drain"] is True
    assert data["blockers_ar"] == []
    assert data["next_step_ar"] and "ابدأ التفريغ" in data["next_step_ar"]


def test_api_blocks_drain_without_the_field_check(api) -> None:
    """لا فتح لبوابة الخلاط قبل تأكيد أن الحلة خالية من الأشخاص."""
    h = _operator(api)
    r = api.post("/api/plc/mixer/drain", headers=h, json={"hold_s": 5.0})
    assert r.status_code == 400
    assert "الفحص الميداني" in r.json()["detail"]


def test_api_refuses_drain_when_the_line_is_running(api) -> None:
    """الخط الذي يعمل لا يُدار يدوياً — الرفض بالنص لا بخطأ غامض."""
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    rt._cached_values = _frozen(SYS_RUN=True, AUTO_MODE=True)
    rt._last_fresh_monotonic = __import__("time").monotonic()
    rt.driver.metrics.connected = True
    h = _operator(api)
    r = api.post("/api/plc/mixer/drain", headers=h, json={"hold_s": 5.0, "confirmed_physically_checked": True})
    assert r.status_code == 400
    assert "SYS_RUN" in r.json()["detail"]


def test_api_refuses_drain_on_a_stale_link_and_says_so(api) -> None:
    """قراءة متقادمة تُرفض بسببها الحقيقي — لا برسالة «قد تبقى مادة ملتصقة».

    الخطأ الأصلي كان سيعطي المشغّل تشخيصاً ميكانيكياً كاذباً عند انقطاع الشبكة،
    فيفكّ الحلة بحثاً عن عائق بينما المشكلة في الكابل.
    """
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    rt._cached_values = dict(STUCK_VALUES)
    rt._last_fresh_monotonic = None  # الرابط مقطوع تماماً
    rt.driver.metrics.connected = False
    h = _operator(api)
    r = api.post("/api/plc/mixer/drain", headers=h, json={"hold_s": 5.0, "confirmed_physically_checked": True})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "غير حيّة" in detail
    assert "ملتصقة" not in detail, "لا يجوز اتهام الميكانيكا بسبب انقطاع اتصال"


def test_api_drain_plan_documents_the_no_resume_rule(api) -> None:
    """المسار المنشور يمنع صراحةً استئناف الطلبية القديمة."""
    h = _operator(api)
    r = api.get("/api/plc/mixer/drain-plan", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert [s["key"] for s in data["steps"]] == ["stop", "manual", "release", "verify", "close", "dispatch"]
    assert "لا تُستأنف" in data["note_ar"]


# --------------------------------------------------------------------------- #
# المحاكاة الحقيقية: بوابة تُفتح 3 ثوانٍ ⇒ وحدة التحكم تحرّر الذاكرة بنفسها
# --------------------------------------------------------------------------- #
class _EmulatedPlc:
    """محاكاة الشبكتين 49/50 من ``MAIN_MAIN.ilp`` بأقصى تبسيط مخلص.

    * الفتح في الوضع اليدوي يبدأ عدّاً؛ بعد 3 ثوانٍ متصلة يصير ``MAN_CLR_DN``.
    * ``MAN_CLR_DN`` يحرّر ``MIX_HAS_BCH`` و``OIL_DONE_BCH`` ويعلن ``MIX_IS_EMPTY``.
    * إغلاق البوابة قبل 3 ثوانٍ يُلغي العدّ (لا فراغ بلا فتح كافٍ).

    هذا يثبت أن النظام يعتمد على وحدة التحكم في التحرير، لا على مسحٍ من الساسكادا.
    """

    HOLD_S = 3.0

    def __init__(self, values: dict) -> None:
        self.values = dict(values)
        self.gate_opened_at: float | None = None

    async def write(self, symbol: str, value) -> None:
        import time

        now = time.monotonic()
        v = self.values
        if symbol == "SW_GATE_MIX":
            if v.get("Q_GATE_MIX"):
                # اللمسة الثانية: إغلاق
                v["Q_GATE_MIX"] = False
                self.gate_opened_at = None
            else:
                v["Q_GATE_MIX"] = True
                self.gate_opened_at = now
        elif symbol in {"SW_SAQ_FIN", "SW_SC_MIX", "SW_MIXER"}:
            out = {"SW_SAQ_FIN": "Q_SAQ_FIN", "SW_SC_MIX": "Q_SC_MIX", "SW_MIXER": "Q_MIXER"}[symbol]
            v[out] = not v.get(out)
        self.tick()

    def tick(self) -> None:
        import time

        v = self.values
        if self.gate_opened_at is not None and v.get("Q_GATE_MIX") and not v.get("AUTO_MODE"):
            if time.monotonic() - self.gate_opened_at >= self.HOLD_S:
                # Network 49 → 50
                v["MAN_CLR_DN"] = True
                v["MIX_HAS_BCH"] = False
                v["OIL_DONE_BCH"] = False
                v["DUMP_IN_PROG"] = False
                v["MIX_ELAPSED"] = 0
                if v.get("OK_MXG_CLS", True) and not v.get("Q_GATE_MIX"):
                    v["MIX_IS_EMPTY"] = True
        if not v.get("Q_GATE_MIX") and v.get("MAN_CLR_DN") and v.get("OK_MXG_CLS", True):
            # Network 73: غلق مؤكد + لا شحنة + خطوة 0
            v["MIX_STEP"] = 0
            v["MIX_IS_EMPTY"] = True


def test_end_to_end_drain_releases_the_batch_by_the_plc_itself(api, monkeypatch) -> None:
    """السيناريو الميداني كاملاً: شحنة عالقة ⇒ تفريغ ⇒ ذاكرة محرَّرة بلا أي مسح من الساسكادا."""
    import time as _time

    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    plc = _EmulatedPlc(
        _frozen(Q_GATE_MIX=False, Q_MIXER=False, Q_SC_MIX=False, Q_SAQ_FIN=False, OK_MXG_CLS=True)
    )
    rt._cached_values = plc.values
    rt._last_fresh_monotonic = _time.monotonic()
    rt.driver.metrics.connected = True
    rt.operating_mode = "CONTROL_ENABLED"

    writes: list[str] = []

    async def fake_write(*, symbol, value, username, user_role, command_token=None):
        writes.append(symbol)
        await plc.write(symbol, value)
        rt._cached_values = dict(plc.values)
        rt._last_fresh_monotonic = _time.monotonic()
        return {"ok": True, "confirmed": True}

    def scanning_state():
        """دورة مسح: تُقدّم المحاكاة ثم تُحدّث طزاجة القراءة كما تفعل حلقة الاقتراع."""
        plc.tick()
        rt._cached_values = dict(plc.values)
        rt._last_fresh_monotonic = _time.monotonic()
        rt.driver.metrics.connected = True  # حلقة الاقتراع الحقيقية تغلق الكابل عند الانقطاع
        return _orig_state()

    monkeypatch.setattr(rt, "execute_write", fake_write)

    # وحدة التحكم تمسح برنامجها في كل دورة (~250 م.ث) — المحاكاة تتقدّم عند كل قراءة
    # حالة، لا عند الكتابة فقط، وإلا لكان «الانتظار» بلا ماسح يرى البوابة المفتوحة.
    _orig_state = rt.get_public_state
    monkeypatch.setattr(rt, "get_public_state", scanning_state)

    h = _operator(api)
    r = api.post(
        "/api/plc/mixer/drain",
        headers=h,
        json={"hold_s": 5.0, "confirmed_physically_checked": True},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["released"] is True
    assert data["mix_has_bch"] is False
    assert data["dump_in_prog"] is False
    assert data["mix_is_empty"] is True

    # التسلسل الحقيقي أُرسل بالترتيب: ساقية ← بريمة ← خلاط ← فتح ← (انتظار) ← غلق ← إيقاف
    #
    # 2.11.6 — الخلاط يدخل قبل فتح البوابة: تفريغ حلة ساكنة يترك مادة ملتصقة،
    # والبوابة تُغلق ويُوقف الخلاط بعده صراحةً (كان يبقى دائراً بعد «انتهاء» التفريغ).
    assert writes[0] == "SW_SAQ_FIN"
    assert writes[1] == "SW_SC_MIX"
    assert writes[2] == "SW_MIXER"
    assert writes[3] == "SW_GATE_MIX"
    assert writes.count("SW_GATE_MIX") == 2, "البوابة تُفتح ثم تُغلق — لا تبقى مفتوحة"
    assert writes.count("SW_MIXER") == 2, "الخلاط يُشغَّل للتفريغ ثم يُطفأ — لا يبقى دائراً"
    assert writes[-1] == "SW_MIXER", "آخر أمر هو إيقاف الخلاط بعد إغلاق البوابة"

    # والأهم: لم تُكتب ذاكرة الشحنة من الساسكادا قط
    assert "MIX_HAS_BCH" not in writes

    # بعد التفريغ: الحكم يقول «محرَّر» ولم تبق شحنة معلنة
    after = api.get("/api/plc/mixer/stuck-batch", headers=h).json()
    assert after["has_stuck_batch"] is False
    assert after["is_released"] is True
