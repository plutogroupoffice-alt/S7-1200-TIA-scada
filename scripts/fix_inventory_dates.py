"""تصحيح تواريخ حركات المخزون وأذون الاستلام (2.10.6).

## المشكلة

كل حركات المخزون (3,760) وكل أذون الاستلام (204) تحمل `created_at` / `received_at`
= `2026-12-08` — لحظة بناء بيانات العرض. والسبب في الكود: `create_raw_material_receipt`
لم يكن يقبل تاريخ استلام أصلاً، فيأخذ الحقل قيمته الافتراضية (وقت الإدخال).

**الأثر ليس تجميلياً.** كشف حركة الخامة يعرض أحداث سنة كاملة في يوم واحد، ويجعل
الاستلام يظهر بعد الإنتاج: في يناير 2026 استُهلك 15 ألف كجم بينما «لا استلام في يناير»
— أي رصيد سالب في أي تقرير شهري.

## المصدر

| الحركة | التاريخ | من أين |
|---|---|---|
| RECEIPT | تاريخ قيد `GOODS_RECEIPT` المرتبط بنفس المستند | 204/204 موجودة |
| BATCH_CONSUMPTION | `production_batches.production_date` | 3,536/3,536 |
| PHYSICAL_COUNT | نص السبب («2026-02» …) | 4/4 |
| ADJUSTMENT (افتتاحي) | 2025-12-08 (بداية النشاط) | 16/16 |

`journal_entries` تحمل تواريخ حقيقية لكل قيود الاستلام لأن تاريخها يأتي من المستند.

## ما لا يفعله هذا السكربت

* **لا يعيد حساب `balance_after_kg`.** ترتيب الإدخال (id) هو الترتيب المحاسبي:
  كل استلام يسبق استهلاكه الذي يليه. تغيير `balance_after_kg` يعني إعادة بناء
  المتوسط المرجّح وتكلفة كل باتش — ولا يوجد مصدر مستقل للتحقق من النتيجة.
* **لا يمسّ القيود** — الدفتر صحيح منذ البداية.

## التشغيل

```bash
python scripts/fix_inventory_dates.py --dry-run
python scripts/fix_inventory_dates.py
```
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text  # noqa: E402

from pluto_scada.db.engine import SessionLocal  # noqa: E402
from pluto_scada.db.models import InventoryTransaction, JournalEntry  # noqa: E402

OPENING_DATE = "2025-12-08"  # بداية نشاط المصنع (قيد الافتتاح 2025-12-07)
RECEIPT_HOUR = 8  # وصول الشاحنات صباحاً — علمي لا اعتباطي: يفصل الاستلام عن إنتاج نفس اليوم

_LAST_DAY = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
             7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}


def _physical_count_date(reason: str) -> str | None:
    """تاريخ الجرد الفعلي من نص السبب: «جرد فعلي ربع سنوي — 2026-02» => آخر فبراير."""
    m = re.search(r"(20\d{2})-(\d{2})", reason or "")
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if month not in _LAST_DAY:
        return None
    day = _LAST_DAY[month]
    if month == 2 and year % 4 == 0 and (year % 100 != 0 or year % 400 == 0):
        day = 29
    return f"{year}-{month:02d}-{day:02d}"


def _receipt_dates(session) -> dict[int, str]:
    """تاريخ كل إذن استلام من قيد GOODS_RECEIPT المرتبط بنفس رقم المستند."""
    rows = session.execute(
        text(
            "select j.source_id as rid, substr(j.entry_date,1,10) as d "
            "from journal_entries j where j.source_type='GOODS_RECEIPT' and j.source_id is not null"
        )
    ).all()
    return {int(r[0]): str(r[1]) for r in rows}


def _batch_dates(session) -> dict[int, str]:
    rows = session.execute(
        text("select id, substr(production_date,1,10) from production_batches where production_date is not null")
    ).all()
    return {int(r[0]): str(r[1]) for r in rows}


def main() -> int:
    ap = argparse.ArgumentParser(description="تصحيح تواريخ حركات المخزون وأذون الاستلام")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    session = SessionLocal()
    try:
        receipts = _receipt_dates(session)
        batches = _batch_dates(session)

        # ---- 1) أذون الاستلام ----
        rcpt_rows = session.execute(
            text("select id, received_at from raw_material_receipts order by id")
        ).all()
        rcpt_updates: list[tuple[str, int]] = []
        missing_rcpt: list[int] = []
        for rid, received_at in rcpt_rows:
            day = receipts.get(int(rid))
            if not day:
                missing_rcpt.append(int(rid))
                continue
            target = f"{day} {RECEIPT_HOUR:02d}:00:00"
            if str(received_at)[:19] != target:
                rcpt_updates.append((target, int(rid)))

        # ---- 2) حركات المخزون ----
        txns = session.scalars(select(InventoryTransaction).order_by(InventoryTransaction.id)).all()
        txn_updates: list[tuple[str, int]] = []
        unresolved: list[int] = []
        for t in txns:
            rep = str(t.reference_type or "")
            if rep == "RECEIPT":
                day = receipts.get(int(t.reference_id or 0))
                if day:
                    target = f"{day} {RECEIPT_HOUR:02d}:00:00"
                else:
                    unresolved.append(t.id)
                    continue
            elif rep == "BATCH":
                day = batches.get(int(t.reference_id or 0))
                if day:
                    # إنتاج اليوم يستهلك خاماً استُلم صباح نفس اليوم
                    target = f"{day} 18:00:00"
                else:
                    unresolved.append(t.id)
                    continue
            elif rep == "PHYSICAL_COUNT":
                day = _physical_count_date(t.reason or "")
                if day:
                    target = f"{day} 23:00:00"
                else:
                    unresolved.append(t.id)
                    continue
            else:  # OPENING_BALANCE
                target = f"{OPENING_DATE} 06:00:00"

            if str(t.created_at)[:19] != target:
                txn_updates.append((target, t.id))

        print("=" * 74)
        print("تصحيح تواريخ المخزون")
        print("=" * 74)
        print(f"  أذون الاستلام:  {len(rcpt_rows):>5} | تحتاج تصحيحاً {len(rcpt_updates):>5}"
              f" | بلا مصدر {len(missing_rcpt):>3}")
        print(f"  حركات المخزون:  {len(txns):>5} | تحتاج تصحيحاً {len(txn_updates):>5}"
              f" | بلا مصدر {len(unresolved):>3}")
        if missing_rcpt:
            print(f"    ⚠ أذون بلا قيد استلام: {missing_rcpt[:8]}")
        if unresolved:
            print(f"    ⚠ حركات بلا مصدر: {unresolved[:8]}")

        # نطاق التواريخ الناتج
        all_days = sorted({t[:10] for t, _ in txn_updates} | {t[:10] for t, _ in rcpt_updates})
        if all_days:
            print(f"  نطاق التواريخ بعد التصحيح: {all_days[0]} → {all_days[-1]} ({len(all_days)} يوماً)")

        if args.dry_run:
            print("\n  [dry-run] لم تُكتب أي بيانات.")
            return 0

        for target, rid in rcpt_updates:
            session.execute(
                text("update raw_material_receipts set received_at=:d where id=:i"), {"d": target, "i": rid}
            )
        for target, tid in txn_updates:
            session.execute(
                text("update inventory_transactions set created_at=:d where id=:i"), {"d": target, "i": tid}
            )
        session.commit()
        print(f"\n  ✔ حُدِّث {len(rcpt_updates)} إذن استلام و{len(txn_updates)} حركة.")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
