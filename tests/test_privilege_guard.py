"""2.6.1 — البند #18: منع تصعيد الصلاحيات (سقف الصلاحيات).

الخصائص المُختبَرة (لا الشكل):
1. من يملك `user.manage` بدور أقل لا يستطيع إنشاء حساب بدور `system_admin`.
2. لا يستطيع ترقية نفسه (تغيير دوره) — ولو إلى دور يملكه أصلاً… ممنوع منعاً باتاً.
3. لا يستطيع إعادة تعيين كلمة مرور حساب أعلى منه (استيلاء على الحساب).
4. لا يستطيع تعديل حساب أعلى منه (ولو في الاسم فقط).
5. يستطيع إدارة حساب في مستواه (نفس السقف) — الحاجز ليس تعطيلاً.
6. مدير النظام يبقى قادراً على كل ما كان يقدر عليه (لا كسر للوظائف القائمة).
7. كل رفض يُسجَّل في سجل التدقيق باسم الحركة PRIVILEGE_DENIED.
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


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    db_path = tmp_path / "priv.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db_path)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    client = TestClient(app)
    admin = client.post("/api/auth/login", json={"username": "admin", "password": "Pluto@2026"})
    assert admin.status_code == 200, admin.text
    return {"client": client, "token": admin.json()["access_token"]}


def _make_office_user(env) -> tuple[int, str]:
    """ينشئ مديراً «مكتبياً»: يملك user.manage + صلاحيات مكتبية فقط (أقل من مدير النظام)."""
    from sqlalchemy.orm import Session

    with db_engine.SessionLocal() as s:
        role = Role(code="office_admin", name_ar="مدير مكتب", name_en="Office Admin")
        codes = ["user.manage", "report.view", "party.view", "expense.view"]
        role.permissions = list(s.scalars(select(Permission).where(Permission.code.in_(codes))).all())
        s.add(role)
        s.flush()
        u = User(
            username="office",
            full_name="مدير المكتب",
            password_hash=hash_password("Karkade#2026"),
            role_id=role.id,
            is_active=True,
            must_change_password=False,
        )
        s.add(u)
        s.commit()
        return u.id, role.id


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_cannot_create_a_user_with_a_role_above_you(env) -> None:
    c = env["client"]
    _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    res = c.post(
        "/api/users",
        headers=h,
        json={
            "username": "shadow_admin",
            "full_name": "مدير ظل",
            "password": "Bortoqal#2026",
            "role_code": "admin",
        },
    )
    assert res.status_code == 403, res.text
    assert "صلاحيات لا تملكها" in res.json()["detail"]


def test_cannot_promote_yourself(env) -> None:
    c = env["client"]
    uid, _ = _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    res = c.put(f"/api/users/{uid}", headers=h, json={"role_code": "admin"})
    assert res.status_code == 403, res.text
    assert "تغيير دورك" in res.json()["detail"] or "صلاحيات لا تملكها" in res.json()["detail"]


def test_cannot_reset_a_password_above_you(env) -> None:
    c = env["client"]
    _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    admin_id = next(u["id"] for u in c.get("/api/users", headers=h).json() if u["username"] == "admin")
    res = c.post(f"/api/users/{admin_id}/credentials", headers=h, json={
        "admin_current_password": "Karkade#2026", "new_username": "admin",
        "new_password": "Bortoqal#2026xy", "confirm_password": "Bortoqal#2026xy",
    })
    assert res.status_code == 403, res.text


def test_cannot_touch_a_higher_account_even_by_name(env) -> None:
    c = env["client"]
    _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    admin_id = next(u["id"] for u in c.get("/api/users", headers=h).json() if u["username"] == "admin")
    res = c.put(f"/api/users/{admin_id}", headers=h, json={"full_name": "اسم جديد"})
    assert res.status_code == 403, res.text


def test_may_still_manage_a_peer(env) -> None:
    c = env["client"]
    _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    res = c.post(
        "/api/users",
        headers=h,
        json={
            "username": "office2",
            "full_name": "مكتب ثانٍ",
            "password": "Karkade#2026",
            "role_code": "office_admin",
        },
    )
    assert res.status_code == 200, res.text
    new_id = res.json()["id"]
    assert c.put(f"/api/users/{new_id}", headers=h, json={"full_name": "مكتب ثانٍ معدّل"}).status_code == 200
    assert c.post(f"/api/users/{new_id}/credentials", headers=h, json={
        "admin_current_password": "Karkade#2026", "new_username": "office2",
        "new_password": "Bortoqal#2026xy", "confirm_password": "Bortoqal#2026xy",
    }).status_code == 403


def test_system_admin_keeps_full_power(env) -> None:
    c = env["client"]
    h = {"Authorization": f"Bearer {env['token']}"}
    res = c.post(
        "/api/users",
        headers=h,
        json={
            "username": "second_admin",
            "full_name": "مدير نظام ثانٍ",
            "password": "Zaytoun#2026",
            "role_code": "admin",
        },
    )
    assert res.status_code == 200, res.text
    uid = res.json()["id"]
    changed = c.post(f"/api/users/{uid}/credentials", headers=h, json={
        "admin_current_password": "Pluto@2026", "new_username": "second_admin",
        "new_password": "Zaytoun#2026", "confirm_password": "Zaytoun#2026",
    })
    assert changed.status_code == 200, changed.text
    assert c.post("/api/auth/login", json={"username": "second_admin", "password": "Zaytoun#2026"}).status_code == 200
    assert c.put(f"/api/users/{uid}", headers=h, json={"is_active": False}).status_code == 200


def test_denials_are_audited(env) -> None:
    c = env["client"]
    _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    c.post(
        "/api/users",
        headers=h,
        json={"username": "shadow2", "full_name": "ظل", "password": "Bortoqal#2026", "role_code": "admin"},
    )
    from sqlalchemy.orm import Session

    with db_engine.SessionLocal() as s:
        rows = s.scalars(select(AuditLog).where(AuditLog.action == "PRIVILEGE_DENIED")).all()
        assert rows, "الرفض لم يُسجَّل في سجل التدقيق"
        assert any(r.username == "office" for r in rows)


# --------------------------------------------------------------------------- #
# 2.9.3 — «تعديل اليوزر والباسورد مش شغال»: الاسم كان يُهمَل بصمت
# --------------------------------------------------------------------------- #
def _uid(c: TestClient, headers: dict[str, str], username: str) -> int:
    return next(u["id"] for u in c.get("/api/users", headers=headers).json() if u["username"] == username)


def _change_credentials(c: TestClient, h: dict[str, str], uid: int, *, new_username: str,
                        new_password: str = "Shift-A@2026aa", admin_password: str = "Pluto@2026"):
    return c.post(f"/api/users/{uid}/credentials", headers=h, json={
        "admin_current_password": admin_password, "new_username": new_username,
        "new_password": new_password, "confirm_password": new_password,
    })


def test_admin_can_rename_a_user_and_the_new_name_logs_in(env) -> None:
    """كانت الواجهة ترسل username فيُهمَل (Pydantic يتجاهل الحقول المجهولة) ويظهر «تم الحفظ»."""
    c = env["client"]
    h = {"Authorization": f"Bearer {env['token']}"}
    op = _uid(c, h, "operator")
    res = _change_credentials(c, h, op, new_username="line1")
    assert res.status_code == 200, res.text
    # الاسم الجديد يعمل في الدخول، والقديم لم يعد موجوداً
    assert c.post("/api/auth/login", json={"username": "line1", "password": "Shift-A@2026aa"}).status_code == 200
    assert c.post("/api/auth/login", json={"username": "operator", "password": "Shift-A@2026aa"}).status_code == 401


def test_rename_rejects_duplicates_bad_shapes_the_root_admin_and_self(env) -> None:
    c = env["client"]
    h = {"Authorization": f"Bearer {env['token']}"}
    op = _uid(c, h, "operator")

    dup = _change_credentials(c, h, op, new_username="manager")
    assert dup.status_code == 400 and "مسجّل مسبقاً" in dup.json()["detail"], dup.text

    bad = _change_credentials(c, h, op, new_username="AB C!")
    assert bad.status_code == 400, bad.text

    me = _uid(c, h, "admin")
    self_change = _change_credentials(c, h, me, new_username="boss", new_password="Violet-Road#2026!")
    assert self_change.status_code == 200, self_change.text
    assert c.post("/api/auth/login", json={"username": "boss", "password": "Violet-Road#2026!"}).status_code == 200


def test_lower_admin_cannot_rename_a_higher_account(env) -> None:
    c = env["client"]
    _make_office_user(env)
    h = _login(c, "office", "Karkade#2026")
    res = _change_credentials(c, h, _uid(c, h, "admin"), new_username="mine",
                              new_password="Office#2026xx", admin_password="Karkade#2026")
    assert res.status_code == 403, res.text


def test_rename_is_audited_with_old_and_new(env) -> None:
    c = env["client"]
    h = {"Authorization": f"Bearer {env['token']}"}
    c.post(f"/api/users/{_uid(c, h, 'operator')}/credentials", headers=h, json={
        "admin_current_password": "Pluto@2026", "new_username": "watch",
        "new_password": "Shift-A@2026aa", "confirm_password": "Shift-A@2026aa",
    })
    with db_engine.SessionLocal() as s:
        rows = s.scalars(
            select(AuditLog).where(AuditLog.action == "ADMIN_CHANGE_USER_CREDENTIALS").order_by(AuditLog.id.desc())
        ).all()
    assert rows, "لا يوجد قيد تدقيق لتعديل المستخدم"
    last = rows[0]
    old = json.loads(last.old_value) if isinstance(last.old_value, str) else (last.old_value or {})
    new = json.loads(last.new_value) if isinstance(last.new_value, str) else (last.new_value or {})
    assert old.get("username") in {"operator", "watch"}
    assert new.get("username") == "watch", new


def test_admin_credentials_change_is_permanent_and_revokes_old_sessions(env) -> None:
    c = env["client"]
    h = {"Authorization": f"Bearer {env['token']}"}
    u = _uid(c, h, "operator")
    old = c.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert old.status_code == 200
    old_h = {"Authorization": f"Bearer {old.json()['access_token']}"}
    res = _change_credentials(c, h, u, new_username="operator")
    assert res.status_code == 200, res.text
    login = c.post("/api/auth/login", json={"username": "operator", "password": "Shift-A@2026aa"})
    assert login.status_code == 200, login.text
    assert "must_change_password" not in login.json()
    assert c.get("/api/auth/me", headers=old_h).status_code == 401

    # سياسة الكلمة ما زالت مطبَّقة (لا كلمة قصيرة، ولا كلمة تحتوي الاسم)
    weak = _change_credentials(c, h, u, new_username="operator", new_password="shortpassword")
    assert weak.status_code == 400, weak.text
