"""يفحص ترابط بيانات العرض: هل المستندات مرتبطة فعلاً ببعضها وأرقامها صحيحة؟

لا يفحص «هل هناك صفوف» بل **هل الصفوف تُصدّق بعضها**: فاتورة ← دفعة منتج ← باتشة ← استهلاك
← وصفة ← إذن استلام ← أمر شراء ← فاتورة مورد، ثم هل الأرقام المالية تساوي مستنداتها.

    python scripts/verify_demo_data.py                       # قاعدة التطبيق الحالية
    python scripts/verify_demo_data.py --db pluto_scada/db/seed/demo_year.db
    python scripts/verify_demo_data.py --json                # للتشغيل في CI

كل فحص يطبع: الاسم، المتوقع، الفعلي، والنتيجة. الخروج بكود 1 إن فشل أي فحص.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pluto_scada.timeutil import local_today  # noqa: E402

TOL = 1.0  # جنيه — فروق التقريب المسموحة عند مطابقة مستند بحسابه


class Checker:
    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self.results: list[dict] = []

    # ------------------------------------------------------------------ helpers
    def one(self, sql: str, *params):
        row = self.con.execute(sql, params).fetchone()
        return row[0] if row else None

    def money(self, sql: str, *params) -> float:
        return float(self.one(sql, *params) or 0.0)

    def add(self, name: str, expected, actual, ok: bool, note: str = "") -> None:
        self.results.append(
            {"check": name, "expected": expected, "actual": actual, "ok": bool(ok), "note": note}
        )

    def balance(self, code: str) -> float:
        return self.money(
            "SELECT COALESCE(SUM(debit - credit), 0) FROM journal_lines WHERE account_code = ?", code
        )

    # ------------------------------------------------------------------- checks
    def referential_integrity(self) -> None:
        bad = self.con.execute("PRAGMA foreign_key_check").fetchall()
        self.add("سلامة المفاتيح الأجنبية (لا صف يتيم)", 0, len(bad), not bad,
                 "" if not bad else f"أمثلة: {bad[:3]}")

    def ledger_balanced(self) -> None:
        diff = round(self.money("SELECT COALESCE(SUM(debit), 0) - COALESCE(SUM(credit), 0) FROM journal_lines"), 2)
        self.add("القيود متوازنة (مدين = دائن)", 0.0, diff, abs(diff) <= 0.01)

    def every_document_has_its_entry(self) -> None:
        pairs = {
            "SALES_INVOICE": "sales_invoices",
            "GOODS_RECEIPT": "raw_material_receipts",
            "SUPPLIER_INVOICE": "supplier_invoices",
            "EXPENSE": "expenses",
            "TOLL_FEE_INVOICE": "toll_fee_invoices",
            "TOLL_COLLECTION": "toll_collections",
            "SUPPLIER_PAYMENT": "supplier_payments",
            "SALES_RETURN": "sales_returns",
            "BATCH_COST": "production_batches",
        }
        # التحصيل يُقيَّد على **الفاتورة** لا على سطر الدفعة: هذه قاعدة الخدمة نفسها.
        invoice_keyed = {
            "SALES_PAYMENT": ("sales_payments", "invoice_id", "sales_invoices"),
        }
        missing = {}
        for source_type, table in pairs.items():
            n = self.one(
                f"""SELECT COUNT(*) FROM {table} t
                    WHERE t.id NOT IN (SELECT source_id FROM journal_entries
                                       WHERE source_type = ? AND source_id IS NOT NULL)""",
                source_type,
            )
            if n:
                missing[source_type] = n
        for source_type, (table, key, parent) in invoice_keyed.items():
            n = self.one(
                f"""SELECT COUNT(*) FROM {parent} p
                    WHERE p.id IN (SELECT {key} FROM {table})
                      AND p.id NOT IN (SELECT source_id FROM journal_entries
                                       WHERE source_type = ? AND source_id IS NOT NULL)""",
                source_type,
            )
            if n:
                missing[source_type] = n
        self.add("كل مستند له قيد محاسبي", "0 مفقود", missing or 0, not missing)

    def no_orphan_entries(self) -> None:
        tables = {
            "SALES_INVOICE": "sales_invoices",
            "GOODS_RECEIPT": "raw_material_receipts",
            "SUPPLIER_INVOICE": "supplier_invoices",
            "EXPENSE": "expenses",
            "TOLL_FEE_INVOICE": "toll_fee_invoices",
            "SALES_PAYMENT": "sales_payments",
            "SUPPLIER_PAYMENT": "supplier_payments",
            "SALES_RETURN": "sales_returns",
            "SALES_PAYMENT": "sales_invoices",   # التحصيل يُقيَّد على الفاتورة
        }
        orphan = {}
        for source_type, table in tables.items():
            ids = {r[0] for r in self.con.execute("SELECT source_id FROM journal_entries WHERE source_type = ?", (source_type,))}
            existing = {r[0] for r in self.con.execute(f"SELECT id FROM {table}")}
            extra = ids - existing
            if extra:
                orphan[source_type] = len(extra)
        self.add("لا قيد بلا مستند (العكس)", "0 يتيم", orphan or 0, not orphan)

    def recipes_are_whole(self) -> None:
        bad = self.con.execute(
            """SELECT v.id, v.total_percentage, (SELECT ROUND(SUM(percentage), 4) FROM recipe_items i
                                                WHERE i.recipe_version_id = v.id)
               FROM recipe_versions v"""
        ).fetchall()
        off = [(vid, tp, sp) for vid, tp, sp in bad if abs(float(sp or 0) - 100.0) > 0.05 or abs(float(tp or 0) - 100.0) > 0.05]
        self.add("كل تركيبة = 100% بالضبط", 0, len(off), not off, str(off[:3]) if off else "")

    def consumption_matches_recipe(self) -> None:
        rows = self.con.execute(
            """SELECT b.id, c.material_id, c.planned_qty_kg, c.actual_qty_kg
               FROM batch_consumption c JOIN production_batches b ON b.id = c.batch_id"""
        ).fetchall()
        planned = sum(float(r[2] or 0) for r in rows)
        dev = sum(abs(float(r[3] or 0) - float(r[2] or 0)) for r in rows)
        pct = (dev / planned * 100) if planned else 0.0
        self.add("الاستهلاك الفعلي = المخطط ±3%", "≤ 3.00%", f"{pct:.2f}%", pct <= 3.0,
                 f"{len(rows)} سطر استهلاك")

    def batches_without_consumption(self) -> None:
        n = self.one(
            """SELECT COUNT(*) FROM production_batches b
               WHERE NOT EXISTS (SELECT 1 FROM batch_consumption c WHERE c.batch_id = b.id)"""
        )
        self.add("لا باتشة بلا استهلاك", 0, n, n == 0)

    def batch_yield_sane(self) -> None:
        rows = self.con.execute(
            """SELECT b.id, b.target_weight_kg, b.actual_output_weight_kg FROM production_batches b
               WHERE b.actual_output_weight_kg > 0"""
        ).fetchall()
        ratios = [float(a) / float(t) for _, t, a in rows if float(t or 0) > 0]
        low = min(ratios) if ratios else 0
        high = max(ratios) if ratios else 0
        ok = bool(ratios) and 0.85 <= low and high <= 1.15
        self.add("الإنتاج الفعلي = المستهدف ±15%", "0.85 – 1.15", f"{low:.3f} – {high:.3f}", ok,
                 f"{len(ratios)} باتشة")

    def stock_equals_its_ledger(self) -> None:
        rows = self.con.execute(
            """SELECT s.material_id, s.current_qty_kg,
                      COALESCE((SELECT SUM(t.qty_change_kg) FROM inventory_transactions t
                                WHERE t.material_id = s.material_id), 0)
               FROM raw_material_stock s"""
        ).fetchall()
        worst = max((abs(float(cur) - float(led)) for _, cur, led in rows), default=0.0)
        self.add("رصيد كل خامة = مجموع حركاتها", "≤ 2 كجم", f"{worst:.3f} كجم", worst <= 2.0,
                 f"{len(rows)} خامة")

    def stock_never_negative(self) -> None:
        neg = self.one("SELECT COUNT(*) FROM raw_material_stock WHERE current_qty_kg < -0.5")
        dip = self.one("SELECT COUNT(*) FROM inventory_transactions WHERE balance_after_kg < -0.5")
        self.add("لا رصيد سالب (الآن ولا لحظة في السجل)", 0, f"{neg} الآن / {dip} في السجل", neg == 0 and dip == 0)

    def finished_goods_equals_movements(self) -> None:
        rows = self.con.execute(
            """SELECT s.recipe_id, s.available_qty_kg,
                      s.total_produced_kg + COALESCE((SELECT SUM(m.qty_change_kg)
                                                      FROM finished_product_movements m
                                                      WHERE m.recipe_id = s.recipe_id), 0)
               FROM finished_product_stock s"""
        ).fetchall()
        worst = max((abs(float(a) - float(b)) for _, a, b in rows), default=0.0)
        self.add("رصيد المنتج التام = حركات الصرف", "≤ 2 كجم", f"{worst:.3f} كجم", worst <= 2.0)

    def deliveries_cover_invoices(self) -> None:
        shipped = self.money("SELECT COALESCE(SUM(qty_change_kg), 0) FROM finished_product_movements")
        invoiced = self.money("SELECT COALESCE(SUM(qty_kg), 0) FROM sales_invoice_items")
        delivered = self.money("SELECT COALESCE(SUM(total_delivered_kg), 0) FROM delivery_orders")
        covered = -shipped / invoiced if invoiced else 0.0
        self.add("أذون التسليم تغطي الفواتير (7 من 8 على الأقل)", "≥ 70%",
                 f"{covered*100:.1f}%", covered >= 0.70,
                 f"مشحون {-shipped:,.0f} كجم من {invoiced:,.0f} كجم")
        self.add("حركة الصرف = مجموع أذون التسليم", "≤ 2 كجم",
                 f"{abs(-shipped - delivered):.3f} كجم", abs(-shipped - delivered) <= 2.0)

    def sales_never_exceed_production(self) -> None:
        rows = self.con.execute(
            """SELECT b.id, b.actual_output_weight_kg,
                      COALESCE((SELECT SUM(i.qty_kg) FROM sales_invoice_items i WHERE i.batch_id = b.id), 0)
               FROM production_batches b"""
        ).fetchall()
        over = [r for r in rows if float(r[2] or 0) - float(r[1] or 0) > 0.5]
        self.add("المبيع لا يتجاوز المُنتَج لكل باتشة", 0, len(over), not over,
                 str(over[:2]) if over else "")

    def invoice_items_point_at_real_batches(self) -> None:
        missing = self.one(
            """SELECT COUNT(*) FROM sales_invoice_items i
               WHERE i.batch_id IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM production_batches b WHERE b.id = i.batch_id)"""
        )
        before = self.one(
            """SELECT COUNT(*) FROM sales_invoice_items i
               JOIN production_batches b ON b.id = i.batch_id
               JOIN sales_invoices s ON s.id = i.invoice_id
               WHERE date(s.invoice_date) < date(b.production_date)"""
        )
        self.add("كل بند بيع يشير لباتشة حقيقية", 0, missing, missing == 0)
        self.add("لا فاتورة قبل إنتاج منتجها", 0, before, before == 0)

    def invoice_arithmetic(self) -> None:
        bad_total = self.one(
            """SELECT COUNT(*) FROM sales_invoices i
               WHERE ABS(i.total - ROUND(i.subtotal - i.discount + i.tax_amount, 2)) > 0.05"""
        )
        bad_items = self.one(
            """SELECT COUNT(*) FROM sales_invoices i
               WHERE ABS(i.subtotal - COALESCE((SELECT SUM(it.total) FROM sales_invoice_items it
                                                WHERE it.invoice_id = i.id), 0)) > 0.05"""
        )
        bad_paid = self.one(
            """SELECT COUNT(*) FROM sales_invoices i
               WHERE ABS(i.paid_amount - COALESCE((SELECT SUM(p.amount) FROM sales_payments p
                                                   WHERE p.invoice_id = i.id), 0)) > 0.5"""
        )
        self.add("إجمالي الفاتورة = الصافي + الضريبة", 0, bad_total, bad_total == 0)
        self.add("بنود الفاتورة = صافيها", 0, bad_items, bad_items == 0)
        self.add("المسدَّد على الفاتورة = مجموع دفعاتها", 0, bad_paid, bad_paid == 0)

    def receivable_matches_documents(self) -> None:
        ledger = self.balance("1100")
        docs = self.money("SELECT COALESCE(SUM(total), 0) FROM sales_invoices") \
            - self.money("SELECT COALESCE(SUM(amount), 0) FROM sales_payments") \
            - self.money("SELECT COALESCE(SUM(total_amount), 0) FROM sales_returns") \
            + self.money("SELECT COALESCE(SUM(total), 0) FROM toll_fee_invoices") \
            - self.money("SELECT COALESCE(SUM(amount), 0) FROM toll_collections")
        diff = round(ledger - docs, 2)
        self.add("رصيد العملاء (1100) = الفواتير − الدفعات − المرتجعات", 0.0, diff, abs(diff) <= TOL,
                 f"دفتر {ledger:,.0f} · مستندات {docs:,.0f}")

    def payable_matches_documents(self) -> None:
        # الاستلام يُثبت الالتزام للمورد (بلا حساب وسيط)، وفاتورة المورد تضيف ضريبة المدخلات فقط.
        ledger = self.balance("2000")
        receipts = self.money("SELECT COALESCE(SUM(total_value), 0) FROM raw_material_receipts")
        vat = self.money("SELECT COALESCE(SUM(tax_amount), 0) FROM supplier_invoices")
        paid = self.money("SELECT COALESCE(SUM(amount), 0) FROM supplier_payments")
        docs = receipts + vat - paid
        diff = round(-ledger - docs, 2)  # 2000 حساب دائن: رصيده سالب في الدفتر
        self.add("الموردون (2000) = الاستلام + ضريبة الفواتير − السدادات", 0.0, diff, abs(diff) <= TOL,
                 f"دفتر {ledger:,.0f} · مستندات {docs:,.0f}")

    def revenue_matches_invoices(self) -> None:
        net = self.money("SELECT COALESCE(SUM(subtotal - discount), 0) FROM sales_invoices")
        diff = round(-self.balance("4000") - net, 2)
        toll_net = self.money("SELECT COALESCE(SUM(subtotal), 0) FROM toll_fee_invoices")
        toll_diff = round(-self.balance("4020") - toll_net, 2)
        self.add("إيراد المبيعات (4000) = صافي الفواتير", 0.0, diff, abs(diff) <= TOL,
                 f"دفتر {-self.balance('4000'):,.0f} · مستندات {net:,.0f}")
        self.add("إيراد التصنيع (4020) = أجور التصنيع", 0.0, toll_diff, abs(toll_diff) <= TOL,
                 f"دفتر {-self.balance('4020'):,.0f} · مستندات {toll_net:,.0f}")

    def cogs_matches_items(self) -> None:
        cost = self.money("SELECT COALESCE(SUM(cost_total), 0) FROM sales_invoice_items")
        returned_cost = self.money(
            """SELECT COALESCE(SUM(r.qty_kg * i.unit_cost_snapshot), 0)
               FROM sales_return_items r
               JOIN sales_invoice_items i ON i.finished_product_id = r.finished_product_id"""
        )
        expected = cost - returned_cost
        diff = round(self.balance("5000") - expected, 2)
        self.add("تكلفة المبيعات (5000) = تكلفة المبيعات − تكلفة المرتجع", 0.0, diff, abs(diff) <= TOL,
                 f"دفتر {self.balance('5000'):,.0f} · مستندات {expected:,.0f}")

    def cash_matches_cash_documents(self) -> None:
        cash = self.balance("1000")
        docs = self.money("SELECT COALESCE(SUM(amount),0) FROM sales_payments WHERE UPPER(method) = 'CASH'") \
            + self.money("SELECT COALESCE(SUM(amount),0) FROM toll_collections WHERE UPPER(method) = 'CASH'") \
            - self.money("SELECT COALESCE(SUM(amount),0) FROM supplier_payments WHERE UPPER(method) = 'CASH'") \
            - self.money("SELECT COALESCE(SUM(total),0) FROM expenses WHERE UPPER(payment_method) = 'CASH' AND cancelled_at IS NULL") \
            + self.money("SELECT COALESCE(SUM(debit - credit),0) FROM journal_lines WHERE account_code = '1000' AND entry_id IN (SELECT id FROM journal_entries WHERE source_type = 'OPENING_BALANCE')")
        diff = round(cash - docs, 2)
        self.add("الصندوق (1000) = المقبوضات النقدية − المدفوعات النقدية", 0.0, diff, abs(diff) <= TOL,
                 f"دفتر {cash:,.0f} · مستندات {docs:,.0f}")
        bank = self.balance("1010")
        self.add("البنك (1010) لا يكون سالباً", "≥ 0", f"{bank:,.0f}", bank >= 0)

    def toll_cycles_close(self) -> None:
        rows = self.con.execute(
            """SELECT o.id, o.qty_produced_kg, o.fee_per_kg,
                      COALESCE((SELECT SUM(d.qty_kg) FROM customer_finished_deliveries d
                                JOIN customer_finished_goods g ON g.id = d.customer_finished_id
                                WHERE g.toll_work_order_id = o.id), 0) AS delivered,
                      COALESCE((SELECT SUM(f.qty_kg) FROM toll_fee_invoices f
                                WHERE f.toll_work_order_id = o.id AND f.kind != 'MATERIAL_SALE'), 0) AS invoiced_qty,
                      COALESCE((SELECT SUM(f.subtotal) FROM toll_fee_invoices f
                                WHERE f.toll_work_order_id = o.id AND f.kind != 'MATERIAL_SALE'), 0) AS invoiced_net
               FROM toll_work_orders o"""
        ).fetchall()
        bad_delivery = [r for r in rows if float(r[2]) > float(r[1]) + 0.5 or float(r[2]) <= 0]
        bad_fee = [r for r in rows if abs(float(r[5]) - float(r[1]) * float(r[2])) > TOL]
        bad_qty = [r for r in rows if abs(float(r[4]) - float(r[1])) > 0.5]
        self.add("التصنيع لدى الغير: التسليم ≤ المُنتَج ولا صفر", 0, len(bad_delivery), not bad_delivery,
                 f"مُنتَج {sum(float(r[1]) for r in rows):,.0f} كجم · مُسلَّم {sum(float(r[3]) for r in rows):,.0f} كجم")
        self.add("التصنيع لدى الغير: صافي الأجرة = الكمية × سعر الكيلو", 0, len(bad_fee), not bad_fee)
        self.add("التصنيع لدى الغير: كمية فاتورة الأجرة = المُنتَج", 0, len(bad_qty), not bad_qty,
                 f"{len(rows)} أمر")

    def toll_trust_is_covered(self) -> None:
        rows = self.con.execute(
            """SELECT o.id, o.qty_produced_kg,
                      COALESCE((SELECT SUM(r.qty_kg) FROM customer_material_receipts r
                                JOIN customer_materials m ON m.id = r.customer_material_id
                                WHERE m.customer_id = o.customer_id), 0) AS trust_in,
                      COALESCE((SELECT SUM(s.qty_kg) FROM toll_material_supplies s
                                WHERE s.toll_work_order_id = o.id), 0) AS supplied_in
               FROM toll_work_orders o"""
        ).fetchall()
        short = [r for r in rows if float(r[2]) + float(r[3]) - float(r[1]) < -1.0]
        self.add("أمانة العميل + التوريد تغطي المُنتَج", 0, len(short), not short,
                 f"{len(rows)} أمر")

    def dates_are_sane(self) -> None:
        # ساعة المصنع لا ساعة الجهاز: بين منتصف الليل و٢ فجراً بتوقيت القاهرة يكون يوم
        # UTC سابقاً ليوم المصنع، فتُحسب مستندات اليوم الحقيقي «مستقبلية» بلا سبب.
        today = local_today()
        future = {}
        for table, col in (
            ("sales_invoices", "invoice_date"), ("raw_material_receipts", "received_at"),
            ("expenses", "expense_date"), ("production_batches", "production_date"),
            ("toll_fee_invoices", "invoice_date"), ("supplier_invoices", "invoice_date"),
            ("sales_payments", "paid_at"),
        ):
            n = self.one(f"SELECT COUNT(*) FROM {table} WHERE date({col}) > date(?)", today)
            if n:
                future[table] = n
        self.add("لا مستند بتاريخ مستقبلي", 0, future or 0, not future, f"اليوم {today}")

        pay_before = self.one(
            """SELECT COUNT(*) FROM sales_payments p JOIN sales_invoices i ON i.id = p.invoice_id
               WHERE date(p.paid_at) < date(i.invoice_date)"""
        )
        self.add("لا دفعة قبل فاتورتها", 0, pay_before, pay_before == 0)

        receipt_before_po = self.one(
            """SELECT COUNT(*) FROM raw_material_receipts r JOIN purchase_orders p ON p.id = r.purchase_order_id
               WHERE date(r.received_at) < date(p.order_date)"""
        )
        self.add("لا استلام قبل أمر شرائه", 0, receipt_before_po, receipt_before_po == 0)

        batch_before_wo = self.one(
            """SELECT COUNT(*) FROM production_batches b JOIN work_orders w ON w.id = b.work_order_id
               WHERE w.planned_start_at IS NOT NULL AND date(b.production_date) < date(w.planned_start_at)"""
        )
        self.add("لا باتشة قبل موعد أمر تشغيلها", 0, batch_before_wo, batch_before_wo == 0)

    def no_duplicate_numbers(self) -> None:
        dupes = {}
        for table, col in (
            ("sales_invoices", "invoice_number"), ("raw_material_receipts", "receipt_number"),
            ("production_batches", "batch_uid"), ("production_batches", "batch_number"),
            ("toll_fee_invoices", "invoice_number"), ("expenses", "expense_number"),
            ("journal_entries", "entry_number"), ("work_orders", "order_number"),
        ):
            n = self.one(f"SELECT COUNT(*) FROM (SELECT {col} FROM {table} GROUP BY {col} HAVING COUNT(*) > 1)")
            if n:
                dupes[f"{table}.{col}"] = n
        self.add("لا أرقام مستندات مكررة", 0, dupes or 0, not dupes)

    def negatives_absent(self) -> None:
        checks = {
            "كميات مسالبة في البنود": "SELECT COUNT(*) FROM sales_invoice_items WHERE qty_kg <= 0",
            "كميات مسالبة في الاستلام": "SELECT COUNT(*) FROM raw_material_receipts WHERE net_weight_kg <= 0",
            "مبالغ مسالبة في القيود": "SELECT COUNT(*) FROM journal_lines WHERE debit < 0 OR credit < 0",
            "مصروفات مسالبة": "SELECT COUNT(*) FROM expenses WHERE total < 0",
        }
        bad = {k: self.one(v) for k, v in checks.items() if self.one(v)}
        self.add("لا كميات أو مبالغ سالبة", 0, bad or 0, not bad)

    def payroll_covers_everyone(self) -> None:
        employees = self.one("SELECT COUNT(*) FROM employees WHERE is_active = 1")
        rows = self.con.execute(
            """SELECT period_month, COUNT(*) FROM expenses
               WHERE employee_id IS NOT NULL AND cancelled_at IS NULL
               GROUP BY period_month ORDER BY period_month"""
        ).fetchall()
        short = [(m, c) for m, c in rows if c != employees]
        self.add("راتب كل موظف كل شهر", f"{employees} لكل شهر", f"{len(rows)} شهر",
                 not short, str(short[:3]) if short else "")

    def batch_cost_equals_consumption(self) -> None:
        rows = self.con.execute(
            """SELECT b.id, b.actual_output_weight_kg,
                      COALESCE((SELECT SUM(c.total_cost) FROM batch_consumption c WHERE c.batch_id = b.id), 0)
               FROM production_batches b"""
        ).fetchall()
        zero = [r for r in rows if float(r[1] or 0) > 0 and float(r[2] or 0) <= 0]
        self.add("كل باتشة لها تكلفة من استهلاكها", 0, len(zero), not zero, f"{len(rows)} باتشة")

    def finished_cost_matches_materials(self) -> None:
        rows = self.con.execute(
            """SELECT f.batch_id, f.cost_total,
                      COALESCE((SELECT SUM(c.total_cost) FROM batch_consumption c WHERE c.batch_id = f.batch_id), 0)
               FROM finished_products f"""
        ).fetchall()
        off = [r for r in rows if abs(float(r[1] or 0) - float(r[2] or 0)) / max(float(r[2] or 1), 1) > 0.10]
        self.add("تكلفة المنتج التام = خامات باتشتها ±10%", 0, len(off), not off,
                 f"{len(rows)} دفعة")

    # --------------------------------------------------------------------- run
    def run(self) -> list[dict]:
        for name in (
            "referential_integrity", "ledger_balanced", "every_document_has_its_entry",
            "no_orphan_entries", "recipes_are_whole", "consumption_matches_recipe",
            "batches_without_consumption", "batch_yield_sane", "stock_equals_its_ledger",
            "stock_never_negative", "finished_goods_equals_movements",
            "sales_never_exceed_production", "invoice_items_point_at_real_batches",
            "invoice_arithmetic", "receivable_matches_documents", "payable_matches_documents",
            "revenue_matches_invoices", "cogs_matches_items", "cash_matches_cash_documents",
            "toll_cycles_close", "toll_trust_is_covered", "dates_are_sane",
            "no_duplicate_numbers", "negatives_absent", "payroll_covers_everyone",
            "batch_cost_equals_consumption", "finished_cost_matches_materials",
        ):
            try:
                getattr(self, name)()
            except sqlite3.Error as exc:
                self.add(name, "فحص ناجح", f"خطأ: {exc}", False)
        return self.results


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    default_db = Path(__file__).resolve().parents[1] / "pluto_scada" / "data" / "pluto_factory.db"
    ap = argparse.ArgumentParser(description="فحص ترابط بيانات العرض")
    ap.add_argument("--db", type=Path, default=default_db)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not args.db.exists():
        print(f"✖ لا توجد قاعدة: {args.db}", file=sys.stderr)
        return 2

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    try:
        results = Checker(con).run()
    finally:
        con.close()

    failed = [r for r in results if not r["ok"]]
    if args.json:
        print(json.dumps({"db": str(args.db), "passed": len(results) - len(failed),
                          "failed": len(failed), "checks": results}, ensure_ascii=False, indent=2))
    else:
        print(f"فحص ترابط بيانات العرض — {args.db}\n")
        for r in results:
            mark = "✔" if r["ok"] else "✖"
            note = f"   ({r['note']})" if r["note"] else ""
            print(f"{mark} {r['check']}\n    متوقع: {r['expected']}   ·   فعلي: {r['actual']}{note}")
        print(f"\n{len(results) - len(failed)}/{len(results)} فحصاً ناجحاً" +
              ("" if not failed else f" — فشل: {', '.join(r['check'] for r in failed)}"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
