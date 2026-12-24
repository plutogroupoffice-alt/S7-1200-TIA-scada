# -*- coding: utf-8 -*-
"""حراسات عربية KincoBuilder / DTools (2.11.0).

العطل الذي حُمي منه هذا الملف حقيقي وحدث فعلاً: `MAIN_MAIN.ilp` حُفظ UTF-8 مرة
واحدة، ففسدت كل تعليقاته العربية إلى `�����` (24,444 محرفاً) وفُقد النص نهائياً
داخل KincoBuilder. الاختبارات هنا تمنع تكرار ذلك:

1. ملفات Kinco مصدرية بترميز `cp1256` بلا BOM وبلا محرف ضائع.
2. ملفات استيراد DTools بـ`UTF-16LE + BOM` (صيغتها الأصلية).
3. `MIXING_LINE_VARS.CSV` بـ`UTF-8 + BOM` (يقرأها Excel والمتصفح).
4. النص العربي في `MAIN_MAIN.ilp` مقروء فعلاً بعد فك `cp1256` — وليس مجرد بايتات.
5. أداة `tools/kinco_arabic.py` تكتشف الخلل وتُصلحه (اختبار دورة كاملة على نسخة مؤقتة).
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ARABIC = ("\u0600", "\u06ff")


def _arabic_count(text: str) -> int:
    return sum(1 for ch in text if ARABIC[0] <= ch <= ARABIC[1])


def _read_kinco(name: str) -> bytes:
    return (ROOT / name).read_bytes()


# --------------------------------------------------------------------------- #
# 1) الترميزات الصحيحة
# --------------------------------------------------------------------------- #

def test_kinco_source_files_are_cp1256_without_bom():
    """KincoBuilder على ويندوز عربي يقرأ ANSI/cp1256 — وUTF-8 يُظهر �����."""
    for name in ("MAIN_MAIN.ilp", "VAR_GLOBAL.kgv"):
        raw = _read_kinco(name)
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{name}: يجب ألا يبدأ بـ UTF-8 BOM"
        assert not raw.startswith(b"\xff\xfe"), f"{name}: يجب ألا يكون UTF-16"
        text = raw.decode("cp1256")  # يفشل إن كان الترميز غير قابل للقراءة كـ cp1256
        assert "\ufffd" not in text, f"{name}: فيه محارف ضائعة U+FFFD (نص عربي دُمّر)"
        assert _arabic_count(text) > 0, f"{name}: لا يوجد نص عربي — هل فُقد؟"


def test_kinco_source_starts_with_expected_header():
    raw = _read_kinco("MAIN_MAIN.ilp")
    assert raw.startswith(b"(*2*)\r\n"), "MAIN_MAIN.ilp يجب أن يبدأ بـ (*2*) وسطر CRLF"
    assert raw.endswith(b"END\r\n"), "MAIN_MAIN.ilp يجب أن ينتهي بـ END"
    assert b"\r\n" in raw and b"\n\n" not in raw.replace(b"\r\n", b"")


def test_dtools_import_files_are_utf16le_with_bom():
    """صيغة DTools الأصلية: UTF-16LE + BOM. UTF-8 يجعل الاستيراد يظهر رموزاً."""
    for name in ("HMI_DTOOLS_TAGS.csv", "HMI_ALARM_LIST.csv", "HMI_EVENT_LIST.csv"):
        raw = _read_kinco(name)
        assert raw.startswith(b"\xff\xfe"), f"{name}: يجب أن يبدأ بـ UTF-16LE BOM"
        text = raw[2:].decode("utf-16-le")
        assert _arabic_count(text) > 0, f"{name}: لا نص عربي"
        assert "\ufffd" not in text


def test_vars_csv_keeps_utf8_bom():
    raw = _read_kinco("MIXING_LINE_VARS.CSV")
    assert raw.startswith(b"\xef\xbb\xbf"), "MIXING_LINE_VARS.CSV يجب أن يحفظ UTF-8 BOM"
    text = raw[3:].decode("utf-8")
    assert _arabic_count(text) > 0


# --------------------------------------------------------------------------- #
# 2) النص العربي مقروء داخل ملف الـPLC، لا بايتات فقط
# --------------------------------------------------------------------------- #

def test_ilp_comments_decode_to_readable_arabic():
    text = _read_kinco("MAIN_MAIN.ilp").decode("cp1256")
    # عبارات حقيقية من البرنامج — لو عاد الترميز لـUTF-8 تظهر `�����` ويفشل الاختبار
    for phrase in ("توليد نبضة زمنية منتظمة", "استكمال الدورة", "منطق"):
        assert phrase in text, f"عبارة عربية مفقودة من MAIN_MAIN.ilp: {phrase}"


def test_ilp_hardware_resume_networks_are_present_and_labelled():
    text = _read_kinco("MAIN_MAIN.ilp").decode("cp1256")
    assert "(* Network 382 *)" in text and "(* Network 383 *)" in text
    assert "LD      %I1.2" in text and "S       RESUME_BTN" in text
    assert "غير مؤكد ميدانياً" in text, "التعليق لا يعلن أن %I1.2 غير مؤكد"
    # الرمز غير موجود في البرنامج: يستخدم العنوان مباشرة كما يفرضه KincoBuilder
    assert "PB_HW_RESUME" not in text


def test_kgv_declares_hardware_resume_state_flag():
    """PREV_HW_RESUME يُستخدم في الشبكة 383، فلازم يكون معرّفاً في VAR_GLOBAL."""
    text = _read_kinco("VAR_GLOBAL.kgv").decode("cp1256")
    assert "PREV_HW_RESUME" in text
    assert "AT  %M73.5" in text, "العنوان المتوقع لعلامة الحافة الصاعدة"
    assert text.count("PREV_HW_RESUME") == 1, "تعريف مكرر لنفس الرمز"
    # لا يجوز أن يتصادم %M73.5 مع علامة محفوظة أخرى
    assert text.count("%M73.5") == 1


# --------------------------------------------------------------------------- #
# 3) أداة الفحص/الإصلاح نفسها
# --------------------------------------------------------------------------- #

def _tool(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "kinco_arabic.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def test_tool_check_passes_on_current_tree():
    result = _tool("check")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture()
def broken_tree(tmp_path, monkeypatch):
    """نسخة مؤقتة من الأداة مع ملف ILP فُسد بترميز UTF-8 (بدل المساس بالمستودع)."""
    work = tmp_path / "repo"
    work.mkdir()
    shutil.copytree(ROOT / "tools", work / "tools")
    src = pathlib.Path(ROOT / "MAIN_MAIN.ilp")
    # محاكاة العطل الحقيقي: مرّ الملف على UTF-8 مرة فصار كل حرف عربي U+FFFD ثم حُفظ
    broken = src.read_bytes().decode("cp1256").encode("ascii", errors="replace").replace(b"?", "\ufffd".encode("utf-8"))
    (work / "MAIN_MAIN.ilp").write_bytes(broken)
    for name in ("VAR_GLOBAL.kgv", "HMI_DTOOLS_TAGS.csv", "HMI_ALARM_LIST.csv", "HMI_EVENT_LIST.csv", "MIXING_LINE_VARS.CSV"):
        shutil.copy2(ROOT / name, work / name)
    return work


def test_tool_detects_utf8_damage(broken_tree):
    result = subprocess.run(
        [sys.executable, str(broken_tree / "tools" / "kinco_arabic.py"), "check"],
        cwd=broken_tree,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "MAIN_MAIN.ilp" in result.stdout


def test_tool_refuses_to_rewrite_lost_text(broken_tree):
    """لا نخترع نصاً: الترميز الخاطئ بلا U+FFFD يُصلح، والنص الضائع يُرفض."""
    text = (broken_tree / "MAIN_MAIN.ilp").read_bytes().decode("utf-8")
    broken_bytes = (broken_tree / "MAIN_MAIN.ilp").read_bytes()
    assert "\ufffd" in text  # النسخة المكسورة فيها نص ضائع فعلاً
    result = subprocess.run(
        [sys.executable, str(broken_tree / "tools" / "kinco_arabic.py"), "fix"],
        cwd=broken_tree,
        capture_output=True,
        text=True,
    )
    assert "✗ MAIN_MAIN.ilp" in result.stdout, "الأداة لم ترفض الملف المكسور"
    assert "U+FFFD" in result.stdout
    # ولم تُعد كتابة ملفه: بايتاته كما هي تماماً
    assert (broken_tree / "MAIN_MAIN.ilp").read_bytes() == broken_bytes


def test_tool_fixes_encoding_without_losing_arabic(tmp_path):
    """ملف سليم النص بترميز خاطئ (UTF-8 عربي) يُصلح إلى cp1256 بلا فقدان."""
    work = tmp_path / "repo"
    work.mkdir()
    shutil.copytree(ROOT / "tools", work / "tools")
    good_text = (ROOT / "MAIN_MAIN.ilp").read_bytes().decode("cp1256")
    (work / "MAIN_MAIN.ilp").write_bytes(good_text.encode("utf-8"))
    for name in ("VAR_GLOBAL.kgv", "HMI_DTOOLS_TAGS.csv", "HMI_ALARM_LIST.csv", "HMI_EVENT_LIST.csv", "MIXING_LINE_VARS.CSV"):
        shutil.copy2(ROOT / name, work / name)
    subprocess.run(
        [sys.executable, str(work / "tools" / "kinco_arabic.py"), "fix"],
        cwd=work,
        capture_output=True,
        text=True,
    )
    fixed = (work / "MAIN_MAIN.ilp").read_bytes()
    assert fixed.decode("cp1256") == good_text, "الإصلاح غيّر النص — يجب أن يحوّل الترميز فقط"
    assert "\ufffd" not in fixed.decode("cp1256")


def test_no_source_file_contains_replacement_char():
    """حارس عام: لا ملف مصدري عربي في المستودع يحتوي U+FFFD."""
    offenders = []
    for path in list(ROOT.glob("*.ilp")) + list(ROOT.glob("*.kgv")) + list(ROOT.glob("*.CSV")):
        raw = path.read_bytes()
        text = raw[2:].decode("utf-16-le") if raw.startswith(b"\xff\xfe") else raw.decode("cp1256", errors="replace")
        if "\ufffd" in text:
            offenders.append(path.name)
    assert not offenders, f"ملفات فيها نص عربي ضائع: {offenders}"


def test_ilp_is_read_elsewhere_with_cp1256():
    """أي قراءة آلية لـ MAIN_MAIN.ilp يجب أن تمرّ على cp1256 (وإلا تعود �����)."""
    readers = []
    for path in (ROOT / "tests").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "MAIN_MAIN.ilp" in text and "read_text(encoding=\"utf-8\"" in text:
            # الاستثناء الوحيد: فحص البايتات الخام نفسه
            if "read_bytes" in text and "cp1256" in text:
                continue
            readers.append(path.name)
    assert not readers, f"ملفات تقرأ ILP بـ UTF-8: {readers}"
