"""حراسات شكل الأرقام.

السبب: قبل 2.5.0 كانت الشاشات تخلط `toLocaleString("en-US")` و`toLocaleString("ar-EG")`،
فالرقم نفسه يظهر لاتينياً في شاشة وعربياً-هندياً في أخرى — نفس الشكوى التي وصفها المستخدم
بأن العرض «مستفز». هذه الحراسات تمنع رجوع الخلط، وتثبّت أن الأرقام لاتينية دائماً (123)
بلا مفتاح تبديل.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"
FORMAT = SRC / "format.ts"
APP = SRC / "App.tsx"


def test_single_formatter_module_exists_and_is_latin_only() -> None:
    src = FORMAT.read_text(encoding="utf-8")
    assert 'export const numLocale = (): string => "en-US"' in src
    for fn in ("export const numLocale", "export const fmtMoney", "export const fmtNum"):
        assert fn in src, f"الدالة المشتركة ناقصة: {fn}"
    # لا يوجد وضع أرقام بديل ولا تخزين لاختياره — الأرقام لاتينية دائماً
    assert "pluto_digits" not in src
    assert "ar-EG" not in src
    assert "useDigitMode" not in src


def test_no_digit_toggle_anywhere_in_the_ui() -> None:
    offenders = []
    for path in list(SRC.rglob("*.ts")) + list(SRC.rglob("*.tsx")):
        text = path.read_text(encoding="utf-8")
        for needle in ("useDigitMode", "setDigitMode", "pluto_digits", "تبديل شكل الأرقام"):
            if needle in text:
                offenders.append(f"{path.relative_to(ROOT)} -> {needle}")
    assert not offenders, "بقايا مفتاح تبديل شكل الأرقام:\n" + "\n".join(offenders)


def test_no_screen_hardcodes_a_number_locale() -> None:
    offenders = []
    for path in list(SRC.rglob("*.ts")) + list(SRC.rglob("*.tsx")):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r'toLocale(?:String|TimeString)\(\s*"(ar-EG|en-US|en-GB)"', text):
            offenders.append(f"{path.relative_to(ROOT)}:{text[: m.start()].count(chr(10)) + 1} -> {m.group(0)}")
    # format.ts هو الملف الوحيد المسموح له بذكر اللغة صراحةً (طباعة المستندات)،
    # والساعة في الشريط العلوي لها اختيارها الصريح (24 ساعة لا أرقام مالية)
    offenders = [o for o in offenders if "format.ts" not in o and "App.tsx" not in o]
    assert not offenders, "شاشات ما زالت تفرض لغة أرقام بنفسها:\n" + "\n".join(offenders)


def test_every_file_that_formats_numbers_imports_the_shared_locale() -> None:
    missing = []
    for path in SRC.rglob("*.tsx"):
        text = path.read_text(encoding="utf-8")
        if "toLocaleString(numLocale()" in text:
            head = "\n".join(text.split("\n")[:70])
            if not re.search(r'import \{[^}]*numLocale[^}]*\} from "(\.\.?/)+format"', head):
                missing.append(str(path.relative_to(ROOT)))
    assert not missing, f"ملفات تستخدم numLocale بلا استيراد: {missing}"
