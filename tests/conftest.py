"""Shared test bootstrap.

2.2.0 introduced a hard security gate: an account still holding a factory default password is
forced to change it and the server refuses every other endpoint until it does (see
`pluto_scada/db/bootstrap.py` + `pluto_scada/api/deps.py`).

That gate is exercised on purpose in `tests/test_security_2_2.py`. Every other test file is about
factory logic (production, inventory, accounting, printing), and the shipped demo database still
carries the seeded default passwords, so the gate is switched off here — explicitly and in one
place — instead of making each domain test perform eight password rotations.
"""
from __future__ import annotations

import os

import pytest


# 2.3.0 — بيانات العرض (سنة كاملة) لا تُزرع داخل الاختبارات: كل اختبار يبني قاعدته المعزولة
# بنفسه، وزرع سنة كاملة في كل منها يجعل المجموعة تستغرق ساعات. تُطفأ قبل تحميل أي وحدة.
os.environ["PLUTO_DEMO_DATA"] = "0"


@pytest.fixture(scope="session", autouse=True)
def _domain_tests_skip_password_rotation_gate():
    os.environ["PLUTO_FORCE_DEFAULT_ROTATION"] = "0"
    # The demo DB may already carry must_change_password=1 from an earlier real startup.
    from sqlalchemy import text

    from pluto_scada.db import engine as db_engine

    try:
        with db_engine.SessionLocal() as session:
            session.execute(text("UPDATE users SET must_change_password = 0"))
            session.commit()
    except Exception:  # جدول غير موجود بعد (بيئة جديدة تماماً) — لا شيء يُفعَّل
        pass
    yield


@pytest.fixture(autouse=True)
def _reset_auth_failure_counters_between_tests():
    """Each test swaps to an isolated database; its in-memory login throttle must reset too."""
    from pluto_scada.api import auth_routes

    with auth_routes._FAILS_LOCK:
        auth_routes._FAILS.clear()
    yield
    with auth_routes._FAILS_LOCK:
        auth_routes._FAILS.clear()


# --------------------------------------------------------------------------- #
# نموذج الأدوار الخمسة — إسناد العمليات لصاحبها (لا توسيع صلاحيات)
# --------------------------------------------------------------------------- #
from typing import Iterable  # noqa: E402

ROLE_PASSWORDS: dict[str, str] = {
    "admin": "Pluto@2026",
    "manager": "Manager@2026",
    "accountant": "Acc@2026",
    "warehouse": "Store@2026",
    "operator": "Oper@2026",
}

# الصلاحية (أو أي من مجموعة) ← الدور الذي يملكها في نموذج الخمسة.
# المبدأ المثبَّت في `test_permissions_matrix.py`: **من يُدخل المال ليس من يُشغّل الخط،
# ومن يُحرّك المخزون ليس من يعتمد** — والأدمن لا يملك صلاحية أعمال افتراضياً.
PERMISSION_OWNER: dict[str, str] = {
    "inventory.manage": "warehouse",
    "inventory.view": "warehouse",
    "customer.manage": "manager",
    "party.view": "manager",
    "recipe.manage": "manager",
    "recipe.view": "manager",
    "recipe.cost": "manager",
    "workorder.manage": "manager",
    "workorder.dispatch": "operator",
    "workorder.view": "operator",
    "scada.control": "operator",
    "scada.view": "operator",
    "batch.view": "operator",
    "alarm.view": "operator",
    "alarm.ack": "operator",
    "report.production": "operator",
    "sales.manage": "accountant",
    "report.financial": "accountant",
    "expense.manage": "accountant",
    "expense.view": "accountant",
    "purchase.manage": "accountant",
    "toll.manage": "accountant",
    "toll.invoice": "accountant",
    "toll.view": "warehouse",
    "spare.parts": "warehouse",
    "equipment.manage": "manager",
    "system.settings": "admin",
    "user.manage": "admin",
    "plc.configure": "admin",
}


def session_as(client, role: str) -> dict[str, str]:
    """ترويسات الدخول لدور من الأدوار الخمسة (كلمة المرور القياسية للبيانات التجريبية)."""
    res = client.post("/api/auth/login", json={"username": role, "password": ROLE_PASSWORDS[role]})
    assert res.status_code == 200, f"تعذّر الدخول بدور {role}: {res.text}"
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def sessions_for(client, permission) -> dict[str, str]:
    """ترويسات الدور الذي يملك صلاحية الكتابة المطلوبة (أو أول صلاحية تملكها)."""
    wanted: Iterable[str] = [permission] if isinstance(permission, str) else permission
    for code in wanted:
        owner = PERMISSION_OWNER.get(code)
        if owner:
            return session_as(client, owner)
    raise AssertionError(f"لا دور يملك أي من الصلاحيات: {list(wanted)}")


@pytest.fixture
def s7_database(tmp_path, monkeypatch):
    """Isolated SQLite shared by the API and its off-loop S7 audit/authorization."""
    from contextlib import contextmanager
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from pluto_scada.api import plc_routes
    from pluto_scada.db import models

    engine = create_engine(f"sqlite:///{tmp_path / 's7.sqlite3'}")
    models.Base.metadata.create_all(engine, tables=[
        models.EventHistory.__table__, models.SystemSetting.__table__,
        models.User.__table__, models.Role.__table__, models.Permission.__table__, models.role_permissions,
    ])

    @contextmanager
    def session():
        with Session(engine) as db, db.begin():
            yield db

    monkeypatch.setattr(plc_routes, 'db_session', session)
    try:
        yield session
    finally:
        engine.dispose()
