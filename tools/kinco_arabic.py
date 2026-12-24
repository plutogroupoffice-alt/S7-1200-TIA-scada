# -*- coding: utf-8 -*-
"""ضمان عربية سليمة في ملفات KincoBuilder و Kinco DTools (2.11.0).

المشكلة التي حُلّت
------------------
برنامج **KincoBuilder** (ومحرّر ILP) على ويندوز يقرأ ملفات المصدر بترميز
النظام المحلي (ANSI / صفحة الترميز العربية **Windows-1256**)، لا بـ UTF-8.
فحين حُفظت ملفات المشروع بـ UTF-8، ظهرت التعليقات العربية `�����` داخل
KincoBuilder، ثم **فُقد النص نهائياً** عند أي حفظ من داخل البرنامج (لأن
المحارف أصبحت `U+FFFD` فعلية لا يمكن استرجاعها).

الحل المعتمد هنا — قرار صريح وموثّق:

    ملفات Kinco  (MAIN_MAIN.ilp · VAR_GLOBAL.kgv)
        →  **cp1256 بلا BOM**  (ما تقرأه KincoBuilder صحيحاً على ويندوز عربي)

    ملفات الاستيراد CSV (HMI_*.csv)
        →  **UTF-16LE مع BOM**  (هي الصيغة الأصلية التي يصدّرها DTools نفسه
           في `AddrTag Lib V118` / `Alarm Lib V122` / `Event Lib V123`، وهي
           التي يعيد قراءتها بلا خطأ؛ UTF-8 يُفسد العربية عنده)

    الملفات النصية العادية (MIXING_LINE_VARS.CSV · *.md · *.py …)
        →  **UTF-8 مع BOM**  (كما هي اليوم — Excel وVS Code يقرآنها بلا سؤال)

الاستخدام
---------
    python tools/kinco_arabic.py check      # فحص فقط (كود خروج 1 عند وجود خلل)
    python tools/kinco_arabic.py fix        # إصلاح في المكان
    python tools/kinco_arabic.py report     # تقرير مفصّل لكل ملف

⚠️ أداة الإصلاح لا تخترع نصاً: إن وُجدت `U+FFFD` (نص ضائع) ترفض وتحيل إلى
`--restore-from <tag>` لأن النص الأصلي لا يمكن استرجاعه حسابياً.
"""
from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

# الملفات التي يقرأها KincoBuilder مباشرة (ILP/KGV) — ترميز النظام العربي
KINCO_SOURCE = ["MAIN_MAIN.ilp", "VAR_GLOBAL.kgv"]
# ملفات استيراد DTools — UTF-16LE BOM هي صيغتها الأصلية
DTOOLS_IMPORT = ["HMI_DTOOLS_TAGS.csv", "HMI_ALARM_LIST.csv", "HMI_EVENT_LIST.csv"]
# ملفات نصية عادية — UTF-8 BOM
UTF8_BOM = ["MIXING_LINE_VARS.CSV"]

REPLACEMENT = "\ufffd"


class Problem:
    def __init__(self, path: pathlib.Path, kind: str, detail: str, lost: int = 0):
        self.path = path
        self.kind = kind  # encoding | lost-text | missing
        self.detail = detail
        self.lost = lost

    def __str__(self) -> str:
        rel = self.path.relative_to(ROOT) if self.path.is_relative_to(ROOT) else self.path
        return f"{rel}: {self.kind} — {self.detail}"


# --------------------------------------------------------------------------- #
# قراءة/كتابة
# --------------------------------------------------------------------------- #

def detect_encoding(raw: bytes) -> str:
    if raw[:2] == b"\xff\xfe":
        return "utf-16-le-bom"
    if raw[:3] == b"\xef\xbb\xbf":
        return "utf-8-bom"
    try:
        raw.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        raw.decode("cp1256")
        return "cp1256"
    except UnicodeDecodeError:
        return "unknown"


def read_text(path: pathlib.Path) -> tuple[str, str]:
    """يعيد (النص، الترميز المكتشف). لا يفقد بايتاً: عند الشك في cp1256 يجرّب UTF-8 أولاً."""
    raw = path.read_bytes()
    enc = detect_encoding(raw)
    if enc == "utf-16-le-bom":
        return raw[2:].decode("utf-16-le"), enc
    if enc == "utf-8-bom":
        return raw[3:].decode("utf-8"), enc
    if enc == "utf-8":
        return raw.decode("utf-8"), enc
    if enc == "cp1256":
        return raw.decode("cp1256"), enc
    return raw.decode("utf-8", errors="replace"), enc


def encode_for(text: str, target: str) -> bytes:
    """يحوّل النص إلى بايتات بالترميز الهدف. يرفع خطأً واضحاً إن كان المحرف غير قابل للترميز."""
    if target == "cp1256":
        return text.encode("cp1256")
    if target == "utf-16-le-bom":
        return b"\xff\xfe" + text.encode("utf-16-le")
    if target == "utf-8-bom":
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    raise ValueError(f"ترميز غير مدعوم: {target}")


def has_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


# --------------------------------------------------------------------------- #
# الفحص
# --------------------------------------------------------------------------- #

# محارف قد تُكتب بالخطأ وتترك أثراً غير مرئي داخل KincoBuilder
SUSPECT = {"\u2014": "شرطة طويلة (—) — استخدم فاصلة عربية (،)",
           "\u2013": "شرطة متوسطة (–) — استخدم فاصلة عربية (،)",
           "\u00a0": "مسافة غير قابلة للفصل (NBSP) — استخدم مسافة عادية",
           "\u200f": "علامة اتجاه RTL غير مرئية",
           "\u200e": "علامة اتجاه LTR غير مرئية"}


def check_file(path: pathlib.Path, target: str) -> list[Problem]:
    problems: list[Problem] = []
    if not path.exists():
        return [Problem(path, "missing", "الملف غير موجود")]
    text, enc = read_text(path)
    lost = text.count(REPLACEMENT)
    if lost:
        problems.append(
            Problem(path, "lost-text", f"{lost} محرفاً ضائعاً (U+FFFD) — النص العربي دُمّر بحفظ سابق بترميز خاطئ", lost)
        )
    # المحارف المشبوهة تُفحص في ملفات Kinco المصدرية فقط: بعض ملفات HMI تستخدم
    # «—» عمداً داخل نص إنذار مقروء على الشاشة، وتغييره يغيّر رسالة المشغّل.
    if target == "cp1256":
        for ch, why in SUSPECT.items():
            n = text.count(ch)
            if n:
                problems.append(Problem(path, "encoding", f"{n} من «{why}»"))
    if enc != target:
        problems.append(Problem(path, "encoding", f"الترميز الحالي {enc} والمطلوب {target}"))
    else:
        # الترميز صحيح؟ نتأكد أن cp1256 يستطيع تمثيل كل المحارف فعلاً
        try:
            encode_for(text, target)
        except UnicodeEncodeError as exc:
            problems.append(Problem(path, "encoding", f"محارف لا يمكن تمثيلها في {target}: {exc.reason}"))
    return problems


def check_all() -> list[Problem]:
    problems: list[Problem] = []
    for name in KINCO_SOURCE:
        problems += check_file(ROOT / name, "cp1256")
    for name in DTOOLS_IMPORT:
        problems += check_file(ROOT / name, "utf-16-le-bom")
    for name in UTF8_BOM:
        problems += check_file(ROOT / name, "utf-8-bom")
    return problems


# --------------------------------------------------------------------------- #
# الإصلاح
# --------------------------------------------------------------------------- #

def fix_file(path: pathlib.Path, target: str) -> bool:
    """يعيد True إن كُتب الملف فعلاً. يرفض الكتابة عند وجود نص ضائع."""
    if not path.exists():
        print(f"  تخطّي (مفقود): {path.name}")
        return False
    text, enc = read_text(path)
    if target == "cp1256":
        for ch in SUSPECT:
            text = text.replace(ch, "\u060c" if ch in ("\u2014", "\u2013") else (" " if ch == "\u00a0" else ""))
    if REPLACEMENT in text:
        print(f"  ✗ {path.name}: فيه نص ضائع (U+FFFD) — لا يمكن إصلاحه تلقائياً. استخدم --restore-from <tag>")
        return False
    try:
        data = encode_for(text, target)
    except UnicodeEncodeError as exc:
        print(f"  ✗ {path.name}: محرف {exc.object[exc.start]!r} غير قابل للترميز بـ {target}")
        return False
    original = path.read_bytes()
    if data == original:
        print(f"  = {path.name}: سليم بالفعل ({target})")
        return False
    path.write_bytes(data)
    print(f"  ✓ {path.name}: {enc} → {target} ({len(original)} → {len(data)} بايت)")
    return True


def restore_from(tag: str) -> int:
    """يسترجع الملفات العربية الأصلية من وسم قديم معروف (v2.10.17 هو آخر نسخة سليمة)."""
    try:
        subprocess.run(["git", "rev-parse", "--verify", tag], cwd=ROOT, check=True, capture_output=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        print(f"✗ الوسم {tag} غير موجود محلياً. نفّذ: git fetch origin --tags")
        return 2
    for name in KINCO_SOURCE:
        try:
            raw = subprocess.run(["git", "show", f"{tag}:{name}"], cwd=ROOT, check=True, capture_output=True).stdout
        except subprocess.CalledProcessError:
            print(f"  ✗ {name}: غير موجود في {tag}")
            continue
        # الوسم القديم محفوظ بـ cp1256 أصلاً — نكتب بايتاته كما هي دون أي تحويل
        (ROOT / name).write_bytes(raw)
        text = raw.decode("cp1256", errors="replace")
        print(f"  ✓ {name}: استُرجع من {tag} ({len(raw)} بايت · {text.count(REPLACEMENT)} محرف ضائع)")
    return 0


# --------------------------------------------------------------------------- #
# التقرير
# --------------------------------------------------------------------------- #

def report() -> int:
    print("ملف                         الترميز الحالي    المطلوب            عربية  ضائع")
    print("-" * 84)
    total_lost = 0
    for name, target in [
        *[(n, "cp1256") for n in KINCO_SOURCE],
        *[(n, "utf-16-le-bom") for n in DTOOLS_IMPORT],
        *[(n, "utf-8-bom") for n in UTF8_BOM],
    ]:
        path = ROOT / name
        if not path.exists():
            print(f"{name:28} {'—':16} {target:18} {'—':6} —")
            continue
        text, enc = read_text(path)
        lost = text.count(REPLACEMENT)
        total_lost += lost
        ok = "✓" if enc == target else "✗"
        print(f"{name:28} {enc:16} {target:18} {ok:6} {lost}")
    print("-" * 84)
    print(f"إجمالي المحارف الضائعة: {total_lost}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ترميز عربي سليم لملفات KincoBuilder / DTools")
    parser.add_argument("action", choices=["check", "fix", "report", "restore"], nargs="?", default="check")
    parser.add_argument("--restore-from", default=None, help="وسم git تُستعاد منه ملفات Kinco (مثال: v2.10.17)")
    args = parser.parse_args(argv)

    if args.action == "report":
        return report()

    if args.action == "restore":
        if not args.restore_from:
            print("✗ استخدم: python tools/kinco_arabic.py restore --restore-from v2.10.17")
            return 2
        return restore_from(args.restore_from)

    problems = check_all()
    if args.action == "check":
        if not problems:
            print("✓ كل ملفات Kinco / DTools بترميز سليم وعربية قابلة للقراءة.")
            return 0
        for p in problems:
            print(f"✗ {p}")
        print(f"\n{len(problems)} مشكلة. للإصلاح: python tools/kinco_arabic.py fix")
        return 1

    # fix
    print("إصلاح ترميز ملفات Kinco / DTools…")
    changed = 0
    for name in KINCO_SOURCE:
        changed += int(fix_file(ROOT / name, "cp1256"))
    for name in DTOOLS_IMPORT:
        changed += int(fix_file(ROOT / name, "utf-16-le-bom"))
    for name in UTF8_BOM:
        changed += int(fix_file(ROOT / name, "utf-8-bom"))
    print(f"\n{changed} ملفاً كُتب. أعد الفحص: python tools/kinco_arabic.py check")
    return 0 if not check_all() else 1


if __name__ == "__main__":
    sys.exit(main())
