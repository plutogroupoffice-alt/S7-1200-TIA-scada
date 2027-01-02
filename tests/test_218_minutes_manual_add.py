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


