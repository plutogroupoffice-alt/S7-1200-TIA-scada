"""2.10.13 — لا تُشحن قاعدة عرض: التثبيت الجديد يبدأ بكتالوج نظيف فقط.

كان أول فتح ينسخ `demo_year.db` (سنة كاملة من فواتير ورواتب وتوقفات معدات
مُختلقة) فوق قاعدة التثبيت قبل أي اتصال. الاختبار الذي كان يحمي هذا السلوك
(`test_install_copies_the_ready_database_on_a_fresh_install`) صار يثبت العكسه:
كل تثبيت جديد — ولو وُجد قالب في الحزمة — يبدأ بقاعدة ينشئها التطبيق.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from pluto_scada import config
from pluto_scada.db import demo_dataset


def _make_template(path, *, built_on: date | None) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT)")
        if built_on is not None:
            con.execute(
                "INSERT INTO system_settings (key, value) VALUES (?, ?)",
                (demo_dataset.SEED_BUILT_ON_KEY, built_on.isoformat()),
            )
        con.commit()
    finally:
        con.close()


@pytest.fixture()
def install(tmp_path, monkeypatch):
    """تركيب جديد: مجلد بيانات فارغ + قالب في مكانه."""
    template = tmp_path / "seed" / demo_dataset.SEED_TEMPLATE_NAME
    template.parent.mkdir(parents=True)
    db_path = tmp_path / "data" / "pluto_factory.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setenv("PLUTO_SEED_FILE", str(template))
    monkeypatch.setenv("PLUTO_DEMO_DATA", "1")
    return template, db_path


def test_fresh_install_never_copies_a_demo_database(install):
    """قالب موجود وحديث ومع ذلك لا يُنسخ — القاعدة تُبنى من الكتالوج."""
    template, db_path = install
    _make_template(template, built_on=date.today())

    assert demo_dataset.install_seed_template(log=lambda *_: None) is None
    assert not db_path.exists()


def test_existing_installation_is_never_overwritten(install):
    template, db_path = install
    _make_template(template, built_on=date.today())
    db_path.parent.mkdir(parents=True)
    db_path.write_bytes(b"real factory data")

    assert demo_dataset.install_seed_template(log=lambda *_: None) is None
    assert db_path.read_bytes() == b"real factory data"


def test_data_free_build_ignores_the_shipped_database(install, monkeypatch):
    template, db_path = install
    _make_template(template, built_on=date.today())
    monkeypatch.setenv("PLUTO_DEMO_DATA", "0")

    assert demo_dataset.install_seed_template(log=lambda *_: None) is None
    assert not db_path.exists()


def test_stale_package_falls_back_to_live_seeding(install):
    template, db_path = install
    _make_template(
        template,
        built_on=date.today() - timedelta(days=demo_dataset.SEED_TEMPLATE_MAX_AGE_DAYS + 1),
    )

    assert demo_dataset.install_seed_template(log=lambda *_: None) is None
    assert not db_path.exists()


def test_template_without_build_date_is_rejected(install):
    template, db_path = install
    _make_template(template, built_on=None)

    assert demo_dataset.install_seed_template(log=lambda *_: None) is None
    assert not db_path.exists()


def test_missing_template_is_silent(install, monkeypatch):
    _, db_path = install
    monkeypatch.setenv("PLUTO_SEED_FILE", str(db_path.parent / "nope.db"))

    assert demo_dataset.seed_template_path() is None
    assert demo_dataset.install_seed_template(log=lambda *_: None) is None


def test_skip_flag_keeps_the_database_empty(install, monkeypatch):
    """purge/بناء القالب يطلبان قاعدة فارغة فعلاً: لا نسخ للقالب."""
    template, db_path = install
    _make_template(template, built_on=date.today())
    monkeypatch.setenv("PLUTO_SKIP_SEED_TEMPLATE", "1")

    assert demo_dataset.install_seed_template(log=lambda *_: None) is None
    assert not db_path.exists()


def test_seed_year_never_runs_twice(monkeypatch):
    """قاعدة فيها بصمة الزرع لا تُضاف إليها سنة ثانية — الحرس قبل أي كتابة."""
    monkeypatch.setattr(demo_dataset, "already_seeded", lambda session: True)
    logs: list[str] = []

    assert demo_dataset.seed_year(object(), days=30, log=logs.append) == {}
    assert any("لن تُزرع مرة ثانية" in m for m in logs)
