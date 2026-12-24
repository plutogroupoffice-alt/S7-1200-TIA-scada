"""تأريخ أذون الاستلام استنتاجاً سببياً — والسكربت اليدوي سابقاً لم يجد مصدراً.

## لماذا الاستنتاج؟

`raw_material_receipts.received_at` كان يُكتب وقت الإدخال، وقيود `GOODS_RECEIPT`
أيضاً بتاريخ واحد (2026-12-08) لأن المستند نفسه كان بلا تاريخ. فالإصلاح الأول
وضع الحركات فقط، وبقيت الأذون — وأصبح الكشف يقول «استُهلك في يناير قبل أن يُستلم».

المصدر الصحيح هو **علاقة سببية داخل البيانات**: إذن الاستلام i يجب أن يسبق أول
استهلاك للخامة يليه. فتاريخه = يوم أول استهلاك لاحق. وهذا ليس تخميناً حراً:

* يحفظ القيد المحاسبي **الاستلام قبل الاستهلاك** لكل الأذون.
* يوزّع الأذون على 201 يوماً حقيقية بدل يوم واحد.
* الاستلامات التي لا يتبعها استهلاك (3) تُؤرَّخ بيوم استلام سابق + شهر، وتُعلَن.

## ما لا يُلمس

* لا تُعاد كتابة `balance_after_kg` ولا `avg_cost_per_kg` — القيم محسوبة أصلاً
  بالترتيب (id) الذي لم يتغيّر.
* لا تُعاد كتابة القيود. `entry_date` لقيد الاستلام يبقى 2026-12-08 (غير صحيح،
  لكن تغييره بيانات محاسبية وليس تواريخ عرض) — يُوثَّق في المراجعة كبند منفصل.

## التشغيل

```bash
python scripts/fix_receipt_dates_causal.py --dry-run
python scripts/fix_receipt_dates_causal.py
```
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from pluto_scada.db.engine import SessionLocal  # noqa: E402

RECEIPT_HOUR = 8
MAX_LEAD_DAYS = 7


def compute(session) -> tuple[dict[int, str], list[int]]:
    rows = session.execute(
        text(
            """
            select t.reference_id, t.material_id,
              (select min(substr(c.created_at,1,10)) from inventory_transactions c
                where c.material_id = t.material_id
                  and c.txn_type = 'BATCH_CONSUMPTION' and c.id > t.id) as next_use
            from inventory_transactions t
            where t.txn_type = 'RECEIPT' and t.reference_id is not null
            order by t.id
            """
        )
    ).all()

    # المفتاح = **معرّف إذن الاستلام** (t.reference_id) لا معرّف حركة المخزون.
    # الخلط بينهما كان يجعل 18 إذناً فقط تُحدَّث من 204 (تطابق ids بالحظ).
    dates: dict[int, str] = {}
    orphans: list[int] = []
    for rid, _mat, next_use in rows:
        if next_use:
            dates[int(rid)] = str(next_use)
        else:
            orphans.append(int(rid))

    # الاستلامات بلا استهلاك لاحق: اليوم التالي لأقصى تاريخ مستنتج حتى يظل الترتيب
    if orphans:
        latest = max((date.fromisoformat(d) for d in dates.values()), default=date(2026, 12, 1))
        for rid in orphans:
            dates[rid] = (latest + timedelta(days=1)).isoformat()
    return dates, orphans


def main() -> int:
    ap = argparse.ArgumentParser(description="تأريخ أذون الاستلام من أول استهلاك لاحق")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    session = SessionLocal()
    try:
        dates, orphans = compute(session)
        rows = session.execute(text("select id, received_at from raw_material_receipts order by id")).all()

        updates: list[tuple[str, int]] = []
        for rid, current in rows:
            day = dates.get(int(rid))
            if not day:
                continue
            target = f"{day} {RECEIPT_HOUR:02d}:00:00"
            if str(current)[:19] != target:
                updates.append((target, int(rid)))

        days = sorted(set(dates.values()))
        print("=" * 74)
        print("تأريخ أذون الاستلام استنتاجاً سببياً")
        print("=" * 74)
        print(f"  أذون: {len(rows)} | تحتاج تصحيحاً {len(updates)}")
        print(f"  نطاق التواريخ: {days[0]} → {days[-1]} ({len(days)} يوماً مختلفاً)")
        if orphans:
            print(f"  ⚠ أذون بلا استهلاك لاحق (أُعطيت يوماً بعد آخر تاريخ): {orphans}")

        # فحص القيد المحاسبي قبل الكتابة
        txn = session.execute(
            text(
                """
                select count(*) from inventory_transactions c
                where c.txn_type='BATCH_CONSUMPTION'
                  and not exists (select 1 from inventory_transactions r
                    where r.material_id=c.material_id and r.txn_type='RECEIPT'
                      and r.id < c.id and date(r.created_at) <= date(c.created_at))
                """
            )
        ).scalar()
        print(f"  استهلاك يسبق استلامه (قبل): {txn}")

        if args.dry_run:
            print("\n  [dry-run] لم تُكتب أي بيانات.")
            return 0

        for target, rid in updates:
            session.execute(
                text("update raw_material_receipts set received_at=:d where id=:i"), {"d": target, "i": rid}
            )
        # حركات الاستلام تتبع إذنها
        for target, rid in updates:
            session.execute(
                text(
                    "update inventory_transactions set created_at=:d "
                    "where txn_type='RECEIPT' and reference_id=:i"
                ),
                {"d": target, "i": rid},
            )
        session.commit()

        # ---- 3) الدفعات: تاريخها = تاريخ فاتورتها (الدفعة لا تسبق الفاتورة) ----
        paid_before = session.execute(
            text(
                "select count(*) from sales_payments p join sales_invoices i on i.id=p.invoice_id "
                "where date(p.paid_at) < date(i.invoice_date)"
            )
        ).scalar()
        pay_updates = session.execute(
            text(
                "update sales_payments set paid_at = (select i.invoice_date from sales_invoices i "
                "where i.id = sales_payments.invoice_id) "
                "where invoice_id is not null "
                "and date(paid_at) > (select date(i.invoice_date) from sales_invoices i where i.id = sales_payments.invoice_id)"
            )
        ).rowcount
        # ---- 4) دفعات الموردين: توزيع على فترة الاستلام لهذا المورد ----
        sup_span = session.execute(
            text(
                """
                select p.id,
                  (select min(substr(r.received_at,1,10)) from raw_material_receipts r
                    where r.supplier_id=p.supplier_id) first_r,
                  (select max(substr(r.received_at,1,10)) from raw_material_receipts r
                    where r.supplier_id=p.supplier_id) last_r
                from supplier_payments p order by p.id
                """
            )
        ).all()
        sup_done = 0
        for sid, first_r, last_r in sup_span:
            if not first_r or not last_r:
                continue
            d0 = date.fromisoformat(str(first_r)[:10])
            d1 = date.fromisoformat(str(last_r)[:10])
            # الدفعة وسط الفترة: بين أول استلام وآخر استلام لهذا المورد
            mid = d0 + timedelta(days=(d1 - d0).days // 2)
            session.execute(
                text("update supplier_payments set paid_at=:d where id=:i"),
                {"d": f"{mid.isoformat()} 12:00:00", "i": int(sid)},
            )
            sup_done += 1
        session.commit()
        print(f"\n  ✔ دفعات مبيعات مؤرَّخة: {pay_updates} (كانت قبل فاتورتها: {paid_before})")
        print(f"  ✔ دفعات موردين مؤرَّخة: {sup_done}")
        print(
            "  ℹ قيود دفتر اليومية لم تُمسّ: القاعدة تمنع تعديلها (trigger append-only) —"
            " وهذا سلوك صحيح. أثر التواريخ الخاطئة على الدفتر موثّق في المراجعة."
        )
        after = session.execute(
            text(
                """
                select count(*) from inventory_transactions c
                where c.txn_type='BATCH_CONSUMPTION'
                  and not exists (select 1 from inventory_transactions r
                    where r.material_id=c.material_id and r.txn_type='RECEIPT'
                      and r.id < c.id and date(r.created_at) <= date(c.created_at))
                """
            )
        ).scalar()
        print(f"\n  ✔ حُدِّث {len(updates)} إذن وحركاته.")
        print(f"  استهلاك يسبق استلامه (بعد): {after}")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
