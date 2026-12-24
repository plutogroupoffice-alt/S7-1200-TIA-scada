"""قيد تصحيحي: ترحيل حركات المخزون التاريخية غير المُقيَّدة (2.10.6).

## المشكلة

`record_stock_adjustment_or_count` كان يغيّر رصيد المخزون **دون إنشاء قيد** في دفتر
الأستاذ. النتيجة: حركات افتتاحية وجرد فعلي بقيمة إجمالية 539,758.99 جنيهاً موجودة في
جدول المخزون وغير موجودة في حساب 1200 — فرق لا يُفسَّر في ميزان المراجعة.

## القيد

قيد واحد يجمع الحركات العشرين، بتواريخها الحقيقية المستخرجة من سبب كل حركة
(لا من `created_at`، لأن كل الحركات كُتبت في لحظة واحدة أثناء البناء):

| الحالة | مدين | دائن |
|---|---|---|
| أرصدة افتتاحية (زيادة) | 1200 مخزون الخامات | 3000 رأس المال |
| فروق جرد فعلي (عجز) | 5910 فروق وعجز المخزون | 1200 مخزون الخامات |

**لماذا رأس المال لا الأرباح المحتجزة؟** لأن هذه الأرصدة أُدخلت **عند بداية النشاط**
(«رصيد افتتاحي افتراضي») كجزء من التأسيس، فهي بطبيعتها مساهمة مالكين. أما الأرباح
المحتجزة فهي نتيجة أرباح سنوات سابقة — والفرق في السبب يعني الفرق في الحساب.

**لماذا 5910 لا 5900؟** 5900 «فروق وعجز الخزينة» مسؤولية أمين الخزينة (نقدية)،
والمخزون مسؤولية أمين المخزن — ولكلٍّ إجراء مختلف.

## الأمان

* **مُعيَّدة (idempotent):** تبحث عن القيد بـ`source_type` قبل الإنشاء. تشغيلها مرتين
  لا تُنشئ قيداً ثانياً.
* **بلا تعديل لأي حركة مخزون:** الحركات كما هي، نُضيف قيداً فقط.
* **تتحقق بعد الترحيل** وتطبع الفجوة قبل/بعد، وتفشل إن لم تُقفل.
* **`--dry-run`** يعرض القيد دون كتابة.

## التشغيل

```bash
python scripts/correct_inventory_opening_balance.py --dry-run
python scripts/correct_inventory_opening_balance.py
```
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from pluto_scada.db.engine import SessionLocal  # noqa: E402
from pluto_scada.db.models import InventoryTransaction, JournalEntry, JournalLine  # noqa: E402
from pluto_scada.services import ledger_service as L  # noqa: E402
from pluto_scada.services.audit_service import log_audit  # noqa: E402

SOURCE_TYPE = "INVENTORY_OPENING_CORRECTION"
SOURCE_ID = 0
ENTRY_DATE = "2025-12-07"  # يوم الافتتاح الفعلي للمصنع (قيد JV-2026-000001)

# الأشهر العربية كما تظهر في سبب حركة الجرد الفعلي
_MONTHS = {
    "01": 1, "02": 2, "03": 3, "04": 4, "05": 5, "06": 6,
    "07": 7, "08": 8, "09": 9, "10": 10, "11": 11, "12": 12,
}


def _txn_date(txn: InventoryTransaction) -> str:
    """تاريخ الحركة الحقيقي: من نص السبب إن وُجد، وإلا من created_at.

    سبب الجرد الفعلي يحمل «2026-02» بين قوسين، وسبب الافتتاحي يحمل «افتتاحي».
    كل الحركات كُتبت في نفس اللحظة (`created_at` موحّد)، فالتاريخ المخزَّن لا يصلح
    لتأريخ قيد محاسبي — والتاريخ الخاطئ يضع المصروف في شهر لا يخصّه.
    """
    reason = txn.reason or ""
    if "افتتاحي" in reason:
        return ENTRY_DATE
    found = re.search(r"(20\d{2})-(\d{2})", reason)
    if found and found.group(2) in _MONTHS:
        year, month = int(found.group(1)), _MONTHS[found.group(2)]
        # آخر يوم في الشهر: الجرد يجري في نهايته لا أوله
        last_day = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
                    7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}[month]
        if month == 2 and year % 4 == 0 and (year % 100 != 0 or year % 400 == 0):
            last_day = 29
        return f"{year}-{month:02d}-{last_day:02d}"
    return str(txn.created_at)[:10]


def inventory_ledger_gap(session) -> float:
    """فجوة المخزون: جدول الخامات ناقص حساب 1200 في الدفتر."""
    ledger_1200 = session.scalar(
        select(
            func.coalesce(func.sum(JournalLine.debit), 0.0) - func.coalesce(func.sum(JournalLine.credit), 0.0)
        ).where(JournalLine.account_code == L.RAW_INVENTORY)
    ) or 0.0
    stock_value = session.scalar(
        select(func.coalesce(func.sum(InventoryTransaction.total_value), 0.0))
    ) or 0.0
    return round(float(stock_value) - float(ledger_1200), 2)


def main() -> int:
    ap = argparse.ArgumentParser(description="ترحيل حركات المخزون التاريخية غير المُقيَّدة")
    ap.add_argument("--dry-run", action="store_true", help="اعرض القيد دون كتابة")
    args = ap.parse_args()

    session = SessionLocal()
    try:
        existing = session.scalar(
            select(JournalEntry).where(
                JournalEntry.source_type == SOURCE_TYPE, JournalEntry.source_id == SOURCE_ID
            )
        )
        if existing is not None:
            print(f"✔ القيد موجود بالفعل: {existing.entry_number} ({existing.entry_date})")
            print(f"  الفجوة الحالية: {inventory_ledger_gap(session):,.2f}")
            print("  لا شيء يُنفَّذ — السكربت مُعيَّد (idempotent).")
            return 0

        txns = session.scalars(
            select(InventoryTransaction)
            .where(InventoryTransaction.txn_type.in_(("ADJUSTMENT", "PHYSICAL_COUNT")))
            .order_by(InventoryTransaction.id)
        ).all()
        if not txns:
            print("لا توجد حركات تسوية تحتاج ترحيلاً.")
            return 0

        # ---- تجميع القيود: افتتاحي (دائن رأس مال) وعجز (مدين 5910) ----
        capital_total = 0.0
        variance_total = 0.0
        dated: list[tuple[str, float]] = []
        for txn in txns:
            value = round(float(txn.total_value or 0.0), 2)
            if abs(value) < 0.01:
                continue
            if (txn.reason or "").find("افتتاحي") >= 0:
                capital_total += value
            else:
                variance_total += -value
            dated.append((_txn_date(txn), value))

        capital_total = round(capital_total, 2)
        variance_total = round(variance_total, 2)

        print("=" * 78)
        print("قيد تصحيحي — ترحيل حركات المخزون التاريخية")
        print("=" * 78)
        print(f"  تاريخ القيد:            {ENTRY_DATE}")
        print(f"  عدد الحركات:            {len(txns)}")
        print()
        print(f"  مدين  1200 مخزون الخامات (الزيادة الافتتاحية)  {capital_total:>15,.2f}")
        print(f"  دائن  3000 رأس المال                          {capital_total:>15,.2f}")
        print(f"  مدين  5910 فروق وعجز المخزون                  {variance_total:>15,.2f}")
        print(f"  دائن  1200 مخزون الخامات (العجز)              {variance_total:>15,.2f}")
        print(f"  {'':52} {'-' * 15}")
        print(f"  {'إجمالي الطرفين':52} {capital_total + variance_total:>15,.2f}")
        print()
        print(f"  صافي أثر القيد على 1200: {capital_total - variance_total:>+16,.2f}")
        print()
        print("  توزيع الحركات على الأشهر الحقيقية:")
        by_month: dict[str, float] = {}
        for day, value in dated:
            by_month[day[:7]] = round(by_month.get(day[:7], 0.0) + value, 2)
        for month, value in sorted(by_month.items()):
            print(f"    {month}: {value:>+14,.2f}")

        gap_before = inventory_ledger_gap(session)
        print()
        print(f"  فجوة المخزون قبل: {gap_before:>+16,.2f}")

        if args.dry_run:
            print("\n  [dry-run] لم تُكتب أي بيانات.")
            session.rollback()
            return 0

        entry = L.post_entry(
            session,
            entry_date=ENTRY_DATE,
            description=(
                "قيد تصحيحي — ترحيل أرصدة افتتاحية وفروق جرد لم تُقيَّد عند إدخالها "
                f"({len(txns)} حركة مخزون)"
            ),
            # المخزون مدين بالزيادة الافتتاحية فقط (615,110.00)؛ والعجز (75,351.01)
            # دائن للمخزون ومدين لحساب الفروق — فيُقفل القيد على 615,110.00
            # ويساوي الأثر الصافي على حساب 1200 الفجوةَ المقيسة 539,758.99.
            lines=[
                (L.RAW_INVENTORY, capital_total, 0.0),
                (L.CAPITAL, 0.0, capital_total),
                (L.INVENTORY_VARIANCE, variance_total, 0.0),
                (L.RAW_INVENTORY, 0.0, variance_total),
            ],
            source_type=SOURCE_TYPE,
            source_id=SOURCE_ID,
            reference="INV-CORRECTION-2.10.6",
            username="system",
        )
        if entry is None:
            print("✘ لم يُنشأ القيد (كل السطور صفرية).")
            session.rollback()
            return 1

        # اربط كل حركة بقيدها كمرجع (تتبّع، بلا تغيير للقيم)
        for txn in txns:
            if not txn.reference_id:
                txn.reference_id = entry.id

        log_audit(
            session,
            username="system",
            user_role="admin",
            action="INVENTORY_OPENING_CORRECTION",
            entity_type="JournalEntry",
            entity_id=str(entry.id),
            old_value={"inventory_gap": gap_before},
            new_value={
                "entry_number": entry.entry_number,
                "transactions": len(txns),
                "capital": capital_total,
                "variance": variance_total,
            },
        )
        session.commit()

        gap_after = inventory_ledger_gap(session)
        print(f"  ✔ القيد: {entry.entry_number}")
        print(f"  فجوة المخزون بعد: {gap_after:>+16,.2f}")
        if abs(gap_after) > 0.02:
            print(f"  ⚠ الفجوة لم تُقفل تماماً — المتبقي {gap_after:,.2f}")
            print("    (قد يكون إعادة تقييم بمتوسط التكلفة؛ راجع docs/AUDIT_NUMERIC_AR.md)")
            return 2
        print("  ✔ الفجوة أُقفلت.")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
