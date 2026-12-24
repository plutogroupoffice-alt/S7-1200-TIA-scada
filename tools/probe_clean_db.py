"""فحص الدخان: قاعدة التطبيق المثبَّت تُفتح نظيفة ومتوازنة — لا سنة عرض.

**ما تغيّر ولماذا (2.10.14):** كان الفحص القديم يطالب بوجود 200 باتشة و100 فاتورة
وقاعدة أكبر من 3 ميجا داخل الحزمة، أي أنه كان **يشترط** شحن بيانات عرض مُختلقة.
بعد 2.10.13 لا تُشحن هذه البيانات، فأصبح الفحص يثبت العكس: كتالوج كامل، بلا
طرف أو مستند مُختلق، ودفاتر متوازنة وأرصدة مخزون مطابقة.

    python tools/probe_clean_db.py <path-to-pluto_factory.db>
"""

from __future__ import annotations

import json
import sqlite3
import sys

# ما يجب أن يكون موجوداً بعد التثبيت (الكتالوج)
EXPECTED_CATALOGUE = {"materials": 16, "recipes": 3, "spare_parts": 17}

# ما يجب ألا يكون موجوداً إطلاقاً (مستندات وهمية)
MUST_BE_EMPTY = ("suppliers", "customers", "sales_invoices", "purchase_orders", "production_batches")

# الأرصدة الافتتاحية المتوقعة
EXPECTED_BALANCES = {"1200": 615110, "1215": 19600}


def _count(con: sqlite3.Connection, table: str) -> int:
    try:
        return int(con.execute(f"select count(*) from {table}").fetchone()[0] or 0)
    except sqlite3.Error:
        return -1


def _balance(con: sqlite3.Connection, code: str) -> int:
    row = con.execute(
        "select round(coalesce(sum(debit-credit),0)) from journal_lines where account_code=?", (code,)
    ).fetchone()
    return int(row[0] or 0)


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"error": "usage: probe_clean_db.py <db-path>"}))
        return 2

    con = sqlite3.connect(sys.argv[1])
    try:
        report = {name: _count(con, name) for name in (*EXPECTED_CATALOGUE, *MUST_BE_EMPTY)}
        report["journal_lines"] = _count(con, "journal_lines")
        report["debit"] = int(
            con.execute("select round(coalesce(sum(debit),0)) from journal_lines").fetchone()[0] or 0
        )
        report["credit"] = int(
            con.execute("select round(coalesce(sum(credit),0)) from journal_lines").fetchone()[0] or 0
        )
        report["balances"] = {code: _balance(con, code) for code in EXPECTED_BALANCES}
    finally:
        con.close()

    problems: list[str] = []
    for table, expected in EXPECTED_CATALOGUE.items():
        if report[table] != expected:
            problems.append(f"{table}={report[table]} (expected {expected})")
    for table in MUST_BE_EMPTY:
        if report[table] != 0:
            problems.append(f"{table}={report[table]} (must be empty)")
    if report["debit"] != report["credit"]:
        problems.append(f"ledger unbalanced: {report['debit']} vs {report['credit']}")
    for code, expected in EXPECTED_BALANCES.items():
        if report["balances"][code] != expected:
            problems.append(f"account {code}={report['balances'][code]} (expected {expected})")

    report["clean"] = not problems
    report["problems"] = problems
    print(json.dumps(report, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
