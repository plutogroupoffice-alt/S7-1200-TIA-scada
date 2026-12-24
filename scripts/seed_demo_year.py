"""زرع/مسح سنة كاملة من بيانات العرض — **صراحةً فقط**.

    2.10.13: لم تعد بيانات العرض تُزرع عند الإقلاع. قاعدة التثبيت الجديد تبدأ
    بكتالوج نظيف (خامات، تركيبات، قطع غيار) وأرصدة مقيَّدة، ولا مستند مُختلق.

    python scripts/seed_demo_year.py --status       # هل زُرعت؟ وملخصها
    python scripts/seed_demo_year.py --purge        # مسح كل بيانات العرض
    python scripts/seed_demo_year.py                # سنة كاملة (للعرض التجاري فقط)
    python scripts/seed_demo_year.py --days 180     # نصف سنة

ما يزرعه هذا السكربت بيانات عرض معلّمة بـ DEMO-YEAR، تُستخدم للتدريب أو
العرض التجاري. لا يُشحن داخل الحزمة ولا يُزرع تلقائياً.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from pluto_scada.db.demo_dataset import (  # noqa: E402
    DATASET_VERSION,
    already_seeded,
    purge,
    purge_untraceable_data,
    seed_year,
)
from pluto_scada.db.bootstrap import bootstrap_database  # noqa: E402
from pluto_scada.db.engine import db_session  # noqa: E402


def _status() -> int:
    with db_session() as session:
        seeded = already_seeded(session)
        from pluto_scada.db.models import (
            Customer,
            FinishedProduct,
            ProductionBatch,
            SalesInvoice,
            Supplier,
            TollWorkOrder,
            WorkOrder,
        )

        rows = {
            "customers": session.scalar(select(func.count()).select_from(Customer)),
            "suppliers": session.scalar(select(func.count()).select_from(Supplier)),
            "work_orders": session.scalar(select(func.count()).select_from(WorkOrder)),
            "batches": session.scalar(select(func.count()).select_from(ProductionBatch)),
            "finished_lots": session.scalar(select(func.count()).select_from(FinishedProduct)),
            "sales_invoices": session.scalar(select(func.count()).select_from(SalesInvoice)),
            "toll_orders": session.scalar(select(func.count()).select_from(TollWorkOrder)),
        }
    print(f"بيانات العرض: {'مزروعة' if seeded else 'غير مزروعة'} (الإصدار {DATASET_VERSION})")
    for k, v in rows.items():
        print(f"  {k:16s} {v}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="زرع/مسح سنة بيانات العرض")
    ap.add_argument("--days", type=int, default=365, help="عدد أيام التاريخ المراد تغطيته")
    ap.add_argument("--purge", action="store_true", help="مسح كل بيانات العرض")
    ap.add_argument("--status", action="store_true", help="عرض الحالة فقط")
    ap.add_argument("--force", action="store_true", help="الزرع حتى لو كانت هناك بصمة سابقة")
    ap.add_argument(
        "--clean-untraceable",
        action="store_true",
        help="حذف المستندات التي لا مستند حقيقي لها (بيانات تجريبية على قاعدة قائمة) مع الحفاظ على الكتالوج",
    )
    args = ap.parse_args()

    bootstrap_database()
    if args.status:
        return _status()

    if args.purge:
        purge(None, log=print)
        return 0

    if args.clean_untraceable:
        with db_session() as session:
            removed = purge_untraceable_data(session, log=print)
            session.commit()
        print("ملخص الحذف:", removed or "لا شيء — القاعدة نظيفة")
        return 0

    with db_session() as session:
        if already_seeded(session) and not args.force:
            print("بيانات العرض مزروعة بالفعل — استخدم --purge ثم أعد الزرع، أو --force.")
            return 0
        if args.force:
            purge(session, log=print)
            session.close()
            from pluto_scada.db.engine import db_session as _db_session

            with _db_session() as fresh:
                summary = seed_year(fresh, days=args.days, log=print, force=True)
            print("ملخص:", summary)
            return 0
        summary = seed_year(session, days=args.days, log=print)
    print("ملخص:", summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
