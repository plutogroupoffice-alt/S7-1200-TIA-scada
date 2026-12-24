"""يقرأ قاعدة التطبيق المثبَّت ويطبع محتواها كـ JSON — يُستخدم في فحص الدخان داخل CI.

الغرض: إثبات أن بيانات المصنع **موجودة فعلاً** في القاعدة التي أنشأها التطبيق المجمّد عند أول فتح،
لا أن الملف كبير فقط وهناك زرع يجري في الخلفية (الزرع يحتاج ~45 ثانية، والفحص يحدث في أول ثوانٍ).

    python tools/probe_demo_db.py <path-to-pluto_factory.db>
"""

from __future__ import annotations

import json
import sqlite3
import sys

TABLES = ("production_batches", "sales_invoices", "toll_work_orders", "journal_lines", "raw_material_receipts")
MINIMUMS = {"production_batches": 200, "sales_invoices": 100, "toll_work_orders": 15}


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: probe_demo_db.py <db>", file=sys.stderr)
        return 2
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    try:
        counts = {}
        for table in TABLES:
            try:
                counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                counts[table] = -1
        counts["size_mb"] = round(con.execute("PRAGMA page_count").fetchone()[0]
                                  * con.execute("PRAGMA page_size").fetchone()[0] / 1_048_576, 2)
    finally:
        con.close()

    print(json.dumps(counts, ensure_ascii=False))
    for table, minimum in MINIMUMS.items():
        if counts.get(table, 0) < minimum:
            print(
                f"✖ {table} = {counts.get(table)} (< {minimum}) — البيانات لم تُنسخ من الحزمة",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
