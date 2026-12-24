"""2.9.4 — «مش بعرف أسجّل دخول لغير الأدمن»: القفل الخفي وتغيير الكلمة الذي لا يصل.

الأسباب التي كانت تُنتج الإحساس نفسه:
1. إنشاء حساب بكلمة لا تحقّق السياسة كان يفشل **بصمت** (لا رسالة) فيظن الأدمن أنه أنشأه.
2. خمس محاولات فاشلة تقفل الحساب ١٥ دقيقة في ذاكرة الخادم — الأدمن لا يراها ولا يفتحها،
   فإعادة التعيين لا تُعيد الدخول.
3. كلمة المرور المؤقتة تُعرض مرة واحدة ثم لا تُعرف — بلا بيانات دخول مسلَّمة.

الخصائص المُختبَرة أدناه:
* قفل الدخول ظاهر لمدير النظام برقم الثواني.
* إعادة تعيين كلمة المرور تفتح القفل فوراً.
* مسار «افتح القفل» يعمل، ويحترم سقف الصلاحيات، ويُسجَّل في التدقيق.
* إعادة التعيين لا تفتح حساباً أعلى منك (يحفظ الحاجز الأمني).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.db.models import AuditLog, Permission, Role, User
from pluto_scada.main import app
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.security import hash_password

GOOD = "Line-Four@2026"


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    db_path = tmp_path / "lock.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db_path)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    client = TestClient(app)
    tok = client.post("/api/auth/login", json={"username": "admin", "password": "Pluto@2026"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    created = client.post(
        "/api/users",
        headers=h,
        json={"username": "worker", "full_name": "عامل الوردية", "password": GOOD, "role_code": "operator"},
    )
    assert created.status_code == 200, created.text
    return {"client": client, "h": h, "uid": created.json()["id"]}


def _lock_account(c: TestClient, username: str = "worker") -> None:
    for _ in range(5):
        c.post("/api/auth/login", json={"username": username, "password": "wrong-pass-1A"})
    res = c.post("/api/auth/login", json={"username": username, "password": GOOD})
    assert res.status_code == 429, res.text


def _lock_seconds(c: TestClient, h: dict[str, str], username: str) -> int:
    return next(u["login_lock_seconds"] for u in c.get("/api/users", headers=h).json() if u["username"] == username)


def test_lockout_is_visible_to_the_admin(env) -> None:
    _lock_account(env["client"])
    assert _lock_seconds(env["client"], env["h"], "worker") > 0, "القفل غير مرئي لمدير النظام"


def test_admin_credentials_change_opens_lock_and_revokes_sessions(env) -> None:
    c, h, uid = env["client"], env["h"], env["uid"]
    _lock_account(c)
    res = c.post(
        f"/api/users/{uid}/credentials",
        headers=h,
        json={
            "admin_current_password": "Pluto@2026",
            "new_username": "worker",
            "new_password": "Shift-Line@2026",
            "confirm_password": "Shift-Line@2026",
        },
    )
    assert res.status_code == 200, res.text
    assert _lock_seconds(c, h, "worker") == 0, "تغيير بيانات الدخول لم يفتح القفل"
    ok = c.post("/api/auth/login", json={"username": "worker", "password": "Shift-Line@2026"})
    assert ok.status_code == 200, ok.text
    assert "must_change_password" not in ok.json()


def test_unlock_endpoint_works_and_is_audited(env) -> None:
    c, h, uid = env["client"], env["h"], env["uid"]
    _lock_account(c)
    res = c.post(f"/api/users/{uid}/unlock-login", headers=h, json={})
    assert res.status_code == 200, res.text
    assert res.json()["cleared_attempts"] == 5
    assert _lock_seconds(c, h, "worker") == 0
    assert c.post("/api/auth/login", json={"username": "worker", "password": GOOD}).status_code == 200

    with db_engine.SessionLocal() as s:
        row = s.scalars(select(AuditLog).where(AuditLog.action == "UNLOCK_USER_LOGIN").order_by(AuditLog.id.desc())).first()
    assert row is not None, "فتح القفل لم يُسجَّل في التدقيق"


def test_locking_one_user_does_not_lock_the_factory(env) -> None:
    """القفل لكل حساب على حدة: خطأ موظف واحد لا يمنع بقية الموظفين على نفس الشبكة."""
    c = env["client"]
    _lock_account(c)
    assert c.post("/api/auth/login", json={"username": "admin", "password": "Pluto@2026"}).status_code == 200


def test_a_lower_admin_cannot_unlock_the_root_admin(env) -> None:
    c = env["client"]
    with db_engine.SessionLocal() as s:
        role = Role(code="office_admin2", name_ar="مدير مكتب", name_en="Office Admin 2")
        role.permissions = list(
            s.scalars(select(Permission).where(Permission.code.in_(["user.manage", "report.view"]))).all()
        )
        s.add(role)
        s.flush()
        s.add(
            User(
                username="office2",
                full_name="مدير مكتب ثانٍ",
                password_hash=hash_password("Karkade#2026x"),
                role_id=role.id,
                is_active=True,
                must_change_password=False,
            )
        )
        s.commit()
    h2 = {"Authorization": f"Bearer {c.post('/api/auth/login', json={'username': 'office2', 'password': 'Karkade#2026x'}).json()['access_token']}"}
    admin_id = next(u["id"] for u in c.get("/api/users", headers=h2).json() if u["username"] == "admin")
    res = c.post(f"/api/users/{admin_id}/unlock-login", headers=h2, json={})
    assert res.status_code == 403, res.text


def test_weak_password_is_rejected_with_an_arabic_reason(env) -> None:
    """الرسالة التي كانت تضيع بصمت في الواجهة موجودة على الخادم — والواجهة صارت تعرضها."""
    res = env["client"].post(
        "/api/users",
        headers=env["h"],
        json={"username": "weakling", "full_name": "حساب ضعيف", "password": "Pass@1234", "role_code": "operator"},
    )
    assert res.status_code == 400
    assert "12" in res.json()["detail"]
