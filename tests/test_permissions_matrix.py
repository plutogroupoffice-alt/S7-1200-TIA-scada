"""2.9.5 — فصل صلاحيات المستخدمين واحداً تلو الآخر: مصفوفة مُقفلة + ثوابت فصل.

لماذا: «مراجعة الصلاحيات» ليست قراءة جدول، بل **منع** أن يتسرّب حق من مجال إلى آخر.
هذا الملف يثبّت المصفوفة عمداً: أي منح/سحب غير مقصود يُفشل الاختبارات قبل أن يصل للمصنع.

الثوابت (Hard separation):
1. المال (مبيعات · مصروفات) لا يدخله إلا المحاسب. الأدمن يقرأ التقارير فقط. مدير المصنع يشرف
   ويطبع ولا يُدخل قيوداً.
2. لا يحرّك المخزون فعلياً إلا أمين المخازن.
3. إدارة PLC للنظام فقط؛ إدارة الصيانة التشغيلية لمدير المصنع.
4. لا يدير المستخدمين/إعدادات النظام إلا مدير النظام.
5. المحاسب لا يتحكم في الخط ولا يصدر أوامر تشغيل؛ والمشغّل لا يرى التركيبات ولا المال.
6. المشغّل لا يرى البيانات التجارية أو الحسابات أو المخزون الإداري.
7. كل صلاحية تُمنح لدور آخر غير مدير النظام يجب أن تكون مبرَّرة في هذه القائمة.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.main import app
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.security import ROLE_DEFINITIONS

MATRIX: dict[str, set[str]] = {
    "admin": {"scada.view", "batch.view", "alarm.view", "recipe.view", "workorder.view", "party.view",
        "inventory.view", "report.production", "report.inventory", "report.financial", "report.view",
        "user.manage", "system.settings", "print.production", "print.inventory",
        "print.financial", "print.batch_ticket", "toll.view", "purchase.view", "expense.view", "plc.configure"},
    "manager": {"scada.view", "batch.view", "alarm.view", "alarm.ack", "recipe.view", "recipe.manage",
        "recipe.cost", "workorder.view", "workorder.manage", "workorder.dispatch", "customer.manage", "party.view",
        "toll.view", "inventory.view", "report.view", "report.production", "report.inventory", "report.financial",
        "equipment.manage", "print.production", "print.inventory", "print.financial", "print.batch_ticket",
        "spare.parts", "purchase.view", "purchase.manage", "expense.view"},
    "accountant": {"recipe.view", "recipe.cost", "inventory.view", "customer.manage", "party.view", "workorder.view",
        "workorder.manage", "batch.view", "toll.view", "toll.manage", "toll.invoice", "report.view", "report.financial",
        "report.inventory", "print.financial", "print.inventory", "sales.manage", "purchase.view", "purchase.manage",
        "expense.view", "expense.manage"},
    "warehouse": {"inventory.view", "inventory.manage", "customer.manage", "party.view", "toll.view", "toll.manage",
        "report.view", "report.inventory", "print.inventory", "spare.parts", "purchase.view", "purchase.manage"},
    "operator": {"scada.view", "scada.control", "batch.view", "workorder.view", "workorder.dispatch", "toll.execute",
        "alarm.view", "alarm.ack", "recipe.view", "inventory.view", "report.production", "print.batch_ticket"},
}

WRITE_SUFFIXES = (".manage", ".control", ".dispatch", ".execute", ".setpoints")


def _matrix() -> dict[str, set[str]]:
    return {r["code"]: set(r["permissions"]) for r in ROLE_DEFINITIONS}


def test_role_matrix_is_exactly_what_was_approved() -> None:
    m = _matrix()
    assert set(m) == set(MATRIX), f"تغيّرت قائمة الأدوار: {sorted(set(m) ^ set(MATRIX))}"
    for code, expected in MATRIX.items():
        missing = expected - m[code]
        extra = m[code] - expected
        assert not missing and not extra, f"{code}: ناقص {sorted(missing)} · زائد {sorted(extra)}"


@pytest.mark.parametrize(
    "perm, allowed",
    [
        ("sales.manage", {"accountant"}),
        ("expense.manage", {"accountant"}),
        ("inventory.manage", {"warehouse"}),
        ("toll.manage", {"accountant", "warehouse"}),
        ("toll.invoice", {"accountant"}),
        ("user.manage", {"admin"}),
        ("system.settings", {"admin"}),
        ("plc.configure", {"admin"}),
        ("workorder.manage", {"manager", "accountant"}),
        ("recipe.manage", {"manager"}),
        ("scada.setpoints", set()),
        ("report.financial", {"admin", "manager", "accountant"}),
        ("print.financial", {"admin", "manager", "accountant"}),
    ],
)
def test_no_permission_leaks_across_roles(perm: str, allowed: set[str]) -> None:
    holders = {code for code, perms in _matrix().items() if perm in perms}
    assert holders == allowed, f"«{perm}» صارت عند {sorted(holders)} بدل {sorted(allowed)}"


def test_admin_has_no_business_write_capability_by_default() -> None:
    admin = _matrix()["admin"]
    business_writes = [p for p in admin if p.endswith(WRITE_SUFFIXES) and p != "user.manage"]
    assert not business_writes, f"الأدمن يملك صلاحية أعمال تلقائية: {business_writes}"


def test_accountant_cannot_control_the_line_or_dispatch_orders() -> None:
    acc = _matrix()["accountant"]
    # المحاسب يُدخل أمر العميل، لكنه لا يُفرج للخط ولا يخطط ولا يتحكم في المعدات
    for forbidden in ("scada.control", "scada.setpoints", "workorder.dispatch", "equipment.manage", "plc.configure"):
        assert forbidden not in acc, f"المحاسب يملك {forbidden} — خلط بين المال والتشغيل"


def test_operator_sees_no_recipe_costs_no_money_no_inventory_control() -> None:
    op = _matrix()["operator"]
    for forbidden in ("recipe.cost", "sales.manage", "expense.view", "inventory.manage", "purchase.view", "report.financial"):
        assert forbidden not in op, f"المشغّل يملك {forbidden}"


def test_maintenance_is_engineering_only() -> None:
    m = _matrix()["operator"]
    for forbidden in ("sales.manage", "expense.view", "inventory.manage", "purchase.manage", "report.financial", "workorder.manage"):
        assert forbidden not in m, f"الصيانة تملك {forbidden}"


# --------------------------------------------------------------------------- #
# الفصل الفعلي على الخادم — لا على الورق فقط
# --------------------------------------------------------------------------- #
@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    db_path = tmp_path / "matrix.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db_path)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    return TestClient(app)


def _login(c: TestClient, username: str, password: str) -> dict[str, str]:
    res = c.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_endpoints_enforce_the_matrix(env) -> None:
    """كل دور يُختبر على نقاط حقيقية: ما يجب أن يُمنع يُمنع، وما يجب أن يُسمح يُسمح."""
    c = env
    cases = [
        # (مستخدم, كلمة, مسار, متوقع)
        ("accountant", "Acc@2026", "/api/users", 403),
        ("accountant", "Acc@2026", "/api/expenses", 200),
        ("accountant", "Acc@2026", "/api/equipment", 403),
        ("warehouse", "Store@2026", "/api/expenses", 403),
        ("warehouse", "Store@2026", "/api/users", 403),
        ("operator", "Oper@2026", "/api/expenses", 403),
        ("operator", "Oper@2026", "/api/users", 403),
        ("operator", "Oper@2026", "/api/customers", 403),
        ("manager", "Manager@2026", "/api/equipment", 200),
        ("manager", "Manager@2026", "/api/expenses", 200),
        ("admin", "Pluto@2026", "/api/users", 200),
        ("admin", "Pluto@2026", "/api/expenses", 200),
    ]
    for user, pwd, path, expected in cases:
        h = _login(c, user, pwd)
        res = c.get(path, headers=h)
        assert res.status_code == expected, f"{user} على {path}: {res.status_code} بدل {expected} — {res.text[:120]}"

    admin = _login(c, "admin", "Pluto@2026")
    write = c.post("/api/expenses/categories", headers=admin, json={"name_ar": "فئة اختبار"})
    assert write.status_code == 403, f"الأدمن لا يملك expense.manage: {write.status_code} — {write.text[:120]}"
