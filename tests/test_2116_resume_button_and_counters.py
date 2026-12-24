# -*- coding: utf-8 -*-
"""2.11.6 — «زر استكمال بعد الإضافة لم يعمل» + «العدّاد واقف على قيمته القديمة».

الشكوى الميدانية (بالنص): «زر استكمال بعد الاضافة من الاسكادا لم يعمل … التايمر
بتاع الخلاط والبريمه واقف على قيمته القديمه حت في الاتش ام اي لم يستكمل العد».

سببان مستقلان، كل واحد منهما كافٍ وحده لتعطيل الزر:

1. **بوابتان تشترطان ``WAIT_ADD_LMP``** بينما البرنامج يأمر بالاستكمال في
   ``AUTO_STEP == 30``. البت يُمسح بالإيقاف الفوري (شبكة 64) وتبديل الوضع
   (57) والتحويل ليدوي (137) وبالخطوة 90 (223) — فيبقى المشغّل على شاشة تقول
   «اضغط استكمال» والضغط يُرفض برسالة «لا يوجد ما يُستكمل».
2. **العدادان لا يتحركان في الوضع اليدوي** (شبكتا 226/237 تشترطان
   ``AUTO_MODE ∧ SYS_RUN``). فلا الشاشة ولا الاتش إم آي يريان رقماً يتحرك،
   ولو نُفِّذ التفريغ بنجاح.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pluto_scada.db import engine as db_engine


@pytest.fixture()
def api(tmp_path, monkeypatch):
    from pluto_scada import config
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.runtime.scada_runtime import runtime_instance

    db = tmp_path / "v2116.sqlite3"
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


def _login(client: TestClient) -> dict:
    """حساب المشغّل: هو من يملك ``scada.control`` على الخط (الأدمن لا يملكه)."""
    r = client.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class _FakeRuntime:
    """سطح أدنى من الساسكادا: لقطة وسوم حيّة + تنفيذ أمر مُسجَّل."""

    def __init__(self, values: dict, *, live: bool = True):
        self.values = dict(values)
        self.writes: list[tuple[str, object]] = []
        self._live = live

    def get_public_state(self) -> dict:
        return {
            "data_quality": "LIVE" if self._live else "STALE",
            "values": dict(self.values),
        }

    def get_manual_add_public_state(self) -> dict:
        return {"waiting": bool(self.values.get("WAIT_ADD_LMP")), "verdict_ar": "", "expected_kg": 0.0}

    async def execute_write(self, *, symbol: str, value, username: str, user_role: str, command_token=None):
        self.writes.append((symbol, value))
        if symbol == "WAIT_ADD_LMP":
            self.values["WAIT_ADD_LMP"] = bool(value)
        if symbol == "RESUME_BTN" and value:
            self.values["RESUME_BTN"] = True
        return {"ok": True, "symbol": symbol, "confirmed": True}


def _patch_runtime(monkeypatch, fake: _FakeRuntime):
    import pluto_scada.api.plc_routes as routes

    monkeypatch.setattr(routes, "runtime_instance", fake)


# --------------------------------------------------------------------------- #
# 1) الزر يعمل في الخطوة 30 ولو كانت لمبة الانتظار ممسوحة
# --------------------------------------------------------------------------- #
def test_resume_works_at_step_30_even_when_the_wait_lamp_was_cleared(api, monkeypatch):
    """هذه هي الحالة الميدانية: الخطوة 30، اللمبة ممسوحة بالإيقاف ⇒ الزر كان يُرفض."""
    fake = _FakeRuntime(
        {
            "AUTO_STEP": 30,
            "WAIT_ADD_LMP": False,   # ممسوحة كما يفعل الإيقاف الفوري/تبديل الوضع
            "SYS_RUN": True,
            "AUTO_MODE": True,
        }
    )
    _patch_runtime(monkeypatch, fake)
    h = _login(api)

    r = api.post("/api/plc/manual-add/resume", headers=h, json={"resume_only": True})
    assert r.status_code == 200, r.text
    symbols = [s for s, _v in fake.writes]
    assert "WAIT_ADD_LMP" in symbols, "لم تُعد إشعال لمبة الانتظار قبل الأمر"
    assert "RESUME_BTN" in symbols, "أمر الاستكمال لم يُرسل — الزر ما زال لا يعمل"

    # ترتيب صحيح: تُشعل اللمبة أولاً ثم يُرسل الأمر
    assert symbols.index("WAIT_ADD_LMP") < symbols.index("RESUME_BTN")


def test_resume_keeps_the_old_path_working_when_the_lamp_is_on(api, monkeypatch):
    """المسار الأصلي (اللمبة مرفوعة) يجب ألا يتغيّر — بلا كتابة لمبة زائدة."""
    fake = _FakeRuntime({"AUTO_STEP": 30, "WAIT_ADD_LMP": True, "SYS_RUN": True, "AUTO_MODE": True})
    _patch_runtime(monkeypatch, fake)
    h = _login(api)

    r = api.post("/api/plc/manual-add/resume", headers=h, json={"resume_only": True})
    assert r.status_code == 200, r.text
    symbols = [s for s, _v in fake.writes]
    assert symbols == ["RESUME_BTN"], f"كتابات غير متوقعة: {symbols}"


def test_resume_is_still_refused_outside_the_manual_add_pause(api, monkeypatch):
    """الحماية تبقى: لا استئناف لدورة لا تنتظر — والرسالة تذكر الخطوة الحقيقية."""
    fake = _FakeRuntime({"AUTO_STEP": 9, "WAIT_ADD_LMP": False, "SYS_RUN": True, "AUTO_MODE": True})
    _patch_runtime(monkeypatch, fake)
    h = _login(api)

    r = api.post("/api/plc/manual-add/resume", headers=h, json={"resume_only": True})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "9" in detail, "الرسالة لا تذكر خطوة الخط الحقيقية — المشغّل لا يعرف أين الخط"
    assert fake.writes == [], "أُرسل أمر والخط لا ينتظر إضافة يدوية"


# --------------------------------------------------------------------------- #
# 2) الاستكمال لا يدّعي أنه حرّك العدّادين
# --------------------------------------------------------------------------- #
def test_cycle_resume_reports_that_the_counters_did_not_move(api, monkeypatch):
    """العدّادان لا يتحركان في اليدوي — يجب أن يُقال ذلك صريحاً لا أن يُوهَم به.

    هذا هو جوهر شكوى «التايمر واقف على قيمته القديمة حتى في الاتش إم آي»:
    الأرقام لا تتحرك، والساسكادا كانت تُرجع ``ok=True`` مع نصّ «عدّ N ثانية».
    """
    import asyncio

    fake = _FakeRuntime(
        {
            "AUTO_MODE": False,
            "SYS_RUN": False,
            "MIX_HAS_BCH": True,
            "MIX_IS_EMPTY": False,
            "MIX_TIME_SP": 60,
            "MIX_ELAP_S": 25,
            "MIX_REM_S": 35,
            "DISCH_TM_SP": 20,
            "DISCH_ELAP_S": 0,
            "DISCH_REM_S": 20,
            "MIX_STEP": 0,
            "Q_GATE_MIX": False,
            "Q_MIXER": False,
            "Q_SC_MIX": False,
            "Q_SAQ_FIN": False,
        }
    )
    _patch_runtime(monkeypatch, fake)
    h = _login(api)

    # الانتظار داخل التسلسل يعتمد على ساعة السيرفر؛ نختصره إلى الصفر ليبقى الاختبار سريعاً
    import pluto_scada.api.plc_routes as routes

    real_sleep = asyncio.sleep

    async def fast_sleep(_s):
        await real_sleep(0)

    monkeypatch.setattr(routes.asyncio, "sleep", fast_sleep)

    r = api.post(
        "/api/plc/mixer/cycle-resume",
        headers=h,
        json={"hold_s": 5.0, "confirmed_physically_checked": True},
    )
    assert r.status_code == 200, r.text
    data = r.json()

    # الحقيقة المقيسة: لم يتحرك شيء، والقيم لم تُصفَّر
    assert data["counters_advanced"] is False
    assert data["counter_delta"] == {"mix_elapsed_s": 0, "disch_elapsed_s": 0}
    assert data["counters_after"]["mix_elapsed_s"] == 25
    assert "لم يتحركا" in data["counters_note_ar"]

    # ولا نصّ يوهم بالعدّ
    assert not any("عدّ" in a and "ثانية" in a for a in data["actions"]), data["actions"]
