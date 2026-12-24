"""2.2.0 — اختبارات أمن كلمات المرور: تُثبت الخصائص، لا الشكل.

الخصائص المُختبَرة:
1. لا يوجد عمود خزنة ولا دالة فك: البحث في الكود والمخطط.
2. التخزين أحادي الاتجاه: نفس الكلمة تعطي بصمتين مختلفتين (ملح عشوائي) ولا تُستخرج نصاً.
3. سياسة الكلمات: الافتراضية القديمة مرفوضة، والقصيرة مرفوضة، والقوية مقبولة.
4. المدير يغيّر الاسم وكلمة المرور من مسار موحّد ويبطل الجلسات القديمة.
5. لا يُفرض تغيير كلمة المرور عند الدخول.
6. كلمة المرور لا تظهر في أي استجابة API للحسابات.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pluto_scada import config
from pluto_scada.api import auth_routes
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.main import app
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.security import (
    BANNED_PASSWORDS,
    MIN_PASSWORD_LENGTH,
    generate_strong_password,
    hash_password,
    password_needs_rehash,
    password_policy_error,
    verify_password,
)
from pluto_scada.services.security_audit import security_status

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    db_path = tmp_path / "sec.sqlite3"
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
    assert "must_change_password" not in admin.json()
    token = admin.json()["access_token"]
    return {"client": client, "token": token, "db_path": db_path}


def _h(token: str) -> dict[str, str]:
    return {"X-Pluto-Token": token}


# ----------------------------------------------------------------------------- 1
def test_no_vault_column_and_no_decrypt_function(env):
    from sqlalchemy import inspect

    from pluto_scada.db import engine as eng

    cols = {c["name"] for c in inspect(eng.engine).get_columns("users")}
    assert "password_vault" not in cols
    assert "password_hash" in cols
    assert not (REPO_ROOT / "pluto_scada" / "services" / "credential_vault.py").exists()

    hits = []
    for path in (REPO_ROOT / "pluto_scada").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "decrypt_secret" in text or "encrypt_secret" in text:
            hits.append(str(path.relative_to(REPO_ROOT)))
    assert hits == [], f"بقايا خزنة قابلة للفك: {hits}"


# ----------------------------------------------------------------------------- 2
def test_hash_is_one_way_and_salted():
    a = hash_password("Same-Password-123")
    b = hash_password("Same-Password-123")
    assert a != b, "الملح العشوائي مفقود: نفس الكلمة أعطت نفس البصمة"
    assert a.startswith("scrypt$") and b.startswith("scrypt$")
    assert "Same-Password-123" not in a
    assert verify_password("Same-Password-123", a) and verify_password("Same-Password-123", b)
    assert not verify_password("same-password-123", a), "المطابقة يجب أن تكون حساسة لحالة الأحرف"
    assert password_needs_rehash(a) is False


# ----------------------------------------------------------------------------- 3
def test_password_policy_rejects_defaults_and_weak():
    for banned in BANNED_PASSWORDS:
        assert password_policy_error(banned, username="admin") is not None, banned
    # فئتان فقط => مرفوضة تحت 16 خانة، ومرفوضة كذلك عند التكرار المفرط حتى لو بلغت 16
    assert password_policy_error("aaaaaaaaaaa1", username="x") is not None
    assert password_policy_error("a" * 15 + "1", username="x") is not None
    assert password_policy_error("Aa1!", username="x") is not None
    assert password_policy_error("admin", username="admin") is not None
    assert password_policy_error("Factory-Name#2026", username="admin", full_name="Factory Name") is not None
    assert password_policy_error("Correct-Horse-42", username="admin") is None

    generated = generate_strong_password()
    assert len(generated) >= 16
    assert password_policy_error(generated, username="admin") is None
    first, second = generate_strong_password(), generate_strong_password()
    assert first != second, "المولّد يجب أن يكون عشوائياً لا قالباً ثابتاً"


# ----------------------------------------------------------------------------- 4 & 6
def test_admin_credentials_change_is_permanent_and_kills_old_tokens(env):
    client, token = env["client"], env["token"]
    users = client.get("/api/users", headers=_h(token)).json()
    operator = next(u for u in users if u["username"] == "operator")

    # لا كلمة مرور ولا بصمة قابلة للاستخدام في أي استجابة
    blob = str(users)
    for leaked in ("Pluto@2026", "Oper@2026", "password_hash"):
        assert leaked not in blob

    operator_login = client.post("/api/auth/login", json={"username": "operator", "password": "Oper@2026"})
    assert operator_login.status_code == 200
    old_operator_token = operator_login.json()["access_token"]
    assert client.get("/api/auth/me", headers=_h(old_operator_token)).status_code == 200

    new_pwd = "Rotation-Shift-2026!"
    res = client.post(
        f"/api/users/{operator['id']}/credentials",
        headers=_h(token),
        json={
            "admin_current_password": "Pluto@2026",
            "new_username": "operator",
            "new_password": new_pwd,
            "confirm_password": new_pwd,
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["sessions_revoked"] is True
    assert "password" not in body

    # الرمز القديم مات فوراً
    stale = client.get("/api/auth/me", headers=_h(old_operator_token))
    assert stale.status_code == 401
    assert "كلمة المرور" in stale.json()["detail"]

    # الكلمة الجديدة تعمل من دون فرض خطوة تغيير إضافية
    fresh = client.post("/api/auth/login", json={"username": "operator", "password": new_pwd})
    assert fresh.status_code == 200
    payload = fresh.json()
    assert "must_change_password" not in payload
    assert client.get("/api/materials", headers=_h(payload["access_token"])).status_code == 200


# ----------------------------------------------------------------------------- 4b
def test_admin_credentials_change_rejects_weak_password(env):
    client, token = env["client"], env["token"]
    users = client.get("/api/users", headers=_h(token)).json()
    operator = next(u for u in users if u["username"] == "operator")
    res = client.post(f"/api/users/{operator['id']}/credentials", headers=_h(token), json={
        "admin_current_password": "Pluto@2026", "new_username": "operator",
        "new_password": "Manager@2026", "confirm_password": "Manager@2026",
    })
    assert res.status_code == 400, "سياسة الكلمات يجب أن ترفض الافتراضية حتى عند كتابتها يدوياً"


# ----------------------------------------------------------------------------- 5b
def test_security_status_reports_real_state(env):
    client, token = env["client"], env["token"]
    st = client.get("/api/system/security-status", headers=_h(token)).json()
    assert st["reversible_vault_present"] is False
    assert st["users_on_scrypt"] == st["users_total"]
    assert st["hash_algorithm"].startswith("scrypt")
    # بقيت الحسابات المزروعة الأخرى على الافتراضي في هذه البيئة المعزولة => تُبلَّغ بصراحة
    assert "manager" in st["default_password_accounts"]
    codes = {f["code"] for f in st["findings"]}
    assert "DEFAULT_PASSWORDS" in codes
    assert "VAULT_LEFTOVER" not in codes


def test_create_user_enforces_policy(env):
    client, token = env["client"], env["token"]
    weak = client.post(
        "/api/users",
        headers=_h(token),
        json={"username": "newop", "full_name": "New Operator", "password": "Oper@2026", "role_code": "operator"},
    )
    assert weak.status_code == 400
    good = client.post(
        "/api/users",
        headers=_h(token),
        json={
            "username": "newop",
            "full_name": "New Operator",
            "password": "Fresh-Operator-2026",
            "role_code": "operator",
        },
    )
    assert good.status_code == 200, good.text
    # كلمة يضعها المدير تعمل مباشرة ولا تُلزم صاحب الحساب بتغييرها عند الدخول
    login = client.post("/api/auth/login", json={"username": "newop", "password": "Fresh-Operator-2026"})
    assert login.status_code == 200, login.text
    assert "must_change_password" not in login.json()
