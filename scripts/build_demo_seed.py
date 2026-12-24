"""يبني قاعدة بيانات العرض الجاهزة التي تُشحن **داخل حزمة التثبيت**.

الفرق بين هذا الملف و`seed_demo_year.py`:
  * `seed_demo_year.py` يزرع داخل قاعدة التطبيق الحالية.
  * `build_demo_seed.py` يبني **قالباً** (ملف واحد نظيف) يوضع في `pluto_scada/db/seed/demo_year.db`
    ويُضمَّن في حزمة PyInstaller. عند التثبيت يُنسخ هذا الملف إلى مكان البيانات في لمح البصر،
    فيجد المستخدم سنة العمل كاملة قبل أن يسجّل الدخول — بلا انتظار 45 ثانية للزرع.

يُشغَّل في CI قبل خطوة PyInstaller، فتُطابق البيانات يوم البناء وتكون «شهر الحالي» حقيقياً.

    python scripts/build_demo_seed.py                      # 365 يوماً، مخرج افتراضي
    python scripts/build_demo_seed.py --days 180 --out C:\\tmp\\demo_year.db
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pluto_scada.timeutil import local_today_date as _plant_today  # noqa: E402
DEFAULT_OUT = ROOT / "pluto_scada" / "db" / "seed" / "demo_year.db"


def build(out: Path, days: int) -> dict:
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    # المسارات تُضبط قبل استيراد config، لأن config يقرأ البيئة مرة واحدة.
    os.environ["PLUTO_DB_PATH"] = str(out)
    os.environ["PLUTO_DATA_DIR"] = str(out.parent)
    os.environ["PLUTO_BACKUP_DIR"] = str(out.parent / "backups")
    os.environ["PLUTO_LOG_DIR"] = str(out.parent / "logs")
    os.environ["PLUTO_DEMO_DATA"] = "1"
    # القالب الناتج يُبنى من الصفر: لا نُنسخ قالباً قديماً فوقه.
    os.environ["PLUTO_SKIP_SEED_TEMPLATE"] = "1"
    os.environ.setdefault("PLUTO_SCRYPT_N", "4096")          # بناء أسرع؛ التحقق يعمل بأي N
    os.environ.setdefault("PLUTO_FORCE_DEFAULT_ROTATION", "1")
    sys.path.insert(0, str(ROOT))

    # قاعدة قديمة من بناء سابق: تُحذف بالكامل، القالب يجب أن يكون نظيفاً من الصفر.
    for suffix in ("", "-wal", "-shm"):
        stale = Path(str(out) + suffix)
        if stale.exists():
            stale.unlink()

    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.db.demo_dataset import SEED_BUILT_ON_KEY, seed_year
    from pluto_scada.db.models import SystemSetting

    db_engine.reconfigure_engine(out)
    bootstrap_database()

    t0 = time.time()
    lines: list[str] = []
    with db_engine.db_session() as session:
        summary = seed_year(session, days=days, log=lambda msg: lines.append(str(msg)), force=True)
        # ختم البناء: يقرأه التطبيق عند التثبيت ليقرر هل القالب حديث بما يكفي.
        row = session.get(SystemSetting, SEED_BUILT_ON_KEY)
        if row is None:
            session.add(SystemSetting(
                key=SEED_BUILT_ON_KEY, value=_plant_today().isoformat(), value_type="text",
                description_ar="تاريخ بناء قاعدة العرض المشحونة مع الحزمة",
            ))
        else:
            row.value = _plant_today().isoformat()
        session.commit()
    elapsed = time.time() - t0

    db_engine.engine.dispose()
    if not out.exists():
        raise SystemExit(f"لم تُنشأ القاعدة: {out}")

    # ملف واحد قابل للنسخ: ندمج WAL ونعود لوضع الحذف، ثم نضغط الملف.
    con = sqlite3.connect(out)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("VACUUM")
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            "production_batches": con.execute("SELECT COUNT(*) FROM production_batches").fetchone()[0],
            "sales_invoices": con.execute("SELECT COUNT(*) FROM sales_invoices").fetchone()[0],
            "toll_work_orders": con.execute("SELECT COUNT(*) FROM toll_work_orders").fetchone()[0],
            "journal_lines": con.execute("SELECT COUNT(*) FROM journal_lines").fetchone()[0],
            "ledger_diff": con.execute(
                "SELECT ROUND(SUM(debit) - SUM(credit), 2) FROM journal_lines"
            ).fetchone()[0],
            "negative_stock": con.execute(
                "SELECT COUNT(*) FROM raw_material_stock WHERE current_qty_kg < -0.5"
            ).fetchone()[0],
        }
    finally:
        con.close()
    for suffix in ("-wal", "-shm"):
        leftover = Path(str(out) + suffix)
        if leftover.exists():
            leftover.unlink()

    report = {
        "template": str(out),
        "days": days,
        "built_on": _plant_today().isoformat(),
        "size_mb": round(out.stat().st_size / 1_048_576, 2),
        "integrity": integrity,
        "seed_seconds": round(elapsed, 1),
        "counts": counts,
        "summary": summary,
    }
    (out.parent / "demo_year.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def main() -> int:
    # كونسول Windows (cp1252) لا يستطيع طباعة العربية: نُجبر UTF-8 قبل أي رسالة.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(description="بناء قاعدة بيانات العرض المشحونة مع الحزمة")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    report = build(args.out, args.days)
    c = report["counts"]
    print(f"✔ قالب بيانات العرض جاهز: {report['template']}")
    print(f"  {report['size_mb']} ميجا · سلامة: {report['integrity']} · بني في {report['seed_seconds']} ث")
    print(f"  باتشات {c['production_batches']} · فواتير {c['sales_invoices']} · تصنيع لدى الغير "
          f"{c['toll_work_orders']} · قيود {c['journal_lines']} · فرق {c['ledger_diff']} · "
          f"مخزون سالب {c['negative_stock']}")
    if report["integrity"] != "ok" or c["ledger_diff"] not in (0, 0.0, -0.0) or c["negative_stock"]:
        print("✖ فشل التحقق — لا تُشحن هذه القاعدة", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
