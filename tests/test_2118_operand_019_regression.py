"""2.11.8 — حارس ضد عطل 019 الذي أوقف الترجمة في KincoBuilder.

العطل الذي وقع فعلاً (بلاغ المشغّل):
    POU "MAIN" (NetWork: 382): [Error 019] Invalid operand; "PREV_HW_RESUME"
    POU "MAIN" (NetWork: 383): [Error 019] Invalid operand; "PREV_HW_RESUME"

السبب الجذري المقيس: من بين 282 تصريحاً في ``VAR_GLOBAL.kgv`` كان سطر
``PREV_HW_RESUME`` هو **الوحيد** الذي يحمل تعليقه عنواناً ثانياً (``%I1.2``).
كل شبكة أخرى في البرنامج تعمل، والشبكتان 382/383 هما الوحيدتان اللتان
تستخدمان الرمز. فسقط تصريحه عند استيراد جدول المتغيرات، وبقي الرمز في
السلّم بلا تعريف ⇒ 019.

طول الاسم لم يكن السبب: ``RESUME_DISCH_DONE`` (17 محرفاً) و``RESUME_MIX_DONE``
(15) يُترجمان في الشبكات 384–389 بلا شكوى.

الإصلاح المطبَّق — طبقتان مستقلتان:
1. ``VAR_GLOBAL.kgv``: أُزيل رمز العنوان الثاني من تعليق التصريح، فصار كبقية الصفوف.
2. ``MAIN_MAIN.ilp``: الشبكتان 382/383 تخاطبان ``%M73.5`` بالعنوان مباشرة
   بلا رمز وسيط، وهو نمط الملف نفسه (374 معاملاً بعنوان ``%M`` مباشر).
   فحتى لو سقط التصريح مرة أخرى تبقى الترجمة سليمة.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ILP = ROOT / "MAIN_MAIN.ilp"
KGV = ROOT / "VAR_GLOBAL.kgv"


def _read(path: Path) -> str:
    return path.read_bytes().decode("cp1256")


def _networks() -> dict[int, list[str]]:
    nets: dict[int, list[str]] = {}
    current: int | None = None
    for line in _read(ILP).split("\r\n"):
        m = re.match(r"\(\* Network (\d+) \*\)", line)
        if m:
            current = int(m.group(1))
            nets[current] = []
        elif current is not None:
            nets[current].append(line)
    return nets


# --------------------------------------------------------------------------- #
# 1) الشبكتان اللتان فشلتا فعلاً في الميدان
# --------------------------------------------------------------------------- #

def test_hardware_resume_networks_do_not_use_a_symbol_operand():
    """382/383 تخاطبان العنوان %M73.5 مباشرة — لا رمز وسيط يمكن أن يسقط."""
    nets = _networks()
    for no in (382, 383):
        code = [ln for ln in nets[no] if ln.strip() and not ln.strip().startswith("(*")]
        text = "\n".join(code)
        assert "%M73.5" in text, f"الشبكة {no} لا تخاطب العنوان %M73.5 مباشرة"
        assert "PREV_HW_RESUME" not in text, (
            f"الشبكة {no} عادت لاستخدام الرمز PREV_HW_RESUME — وهو سبب عطل 019"
        )


def test_network_382_is_a_rising_edge_detector():
    """المنطق لم يتغير: صعود الزر أثناء انتظار الإضافة اليدوية يجعل RESUME_BTN."""
    nets = _networks()
    code = [ln.split()[0] for ln in nets[382] if ln.strip() and not ln.strip().startswith("(*")]
    assert code == ["LD", "AND", "AND", "ANDN", "S"], f"تغيّر منطق 382: {code}"
    assert any("WAIT_ADD_LMP" in ln for ln in nets[382])
    assert any("SYS_RUN" in ln for ln in nets[382])
    assert any(ln.strip().startswith("S ") and "RESUME_BTN" in ln for ln in nets[382])


def test_network_383_stores_the_previous_state():
    nets = _networks()
    code = [ln for ln in nets[383] if ln.strip() and not ln.strip().startswith("(*")]
    assert [ln.split()[0] for ln in code] == ["LD", "ST"], f"تغيّر منطق 383: {code}"
    assert all("%I1.2" in ln or "%M73.5" in ln for ln in code)


# --------------------------------------------------------------------------- #
# 2) السبب الجذري: تعليق تصريح يحمل عنواناً ثانياً
# --------------------------------------------------------------------------- #

def test_no_declaration_comment_carries_a_second_address_token():
    """أي تعليق تصريح فيه ``%`` عنواناً = خطر إسقاط الصف عند الاستيراد.

    هذا هو الشرط الذي كسَر ترجمة 2.11.7، ويجب أن يبقى مرفوضاً في كل إصدار.
    """
    offenders = []
    for i, line in enumerate(_read(KGV).split("\r\n"), 1):
        if not line.strip() or line.lstrip().startswith("(*"):
            continue
        if "(*" not in line:
            continue
        comment = line.split("(*", 1)[1]
        if "%" in comment:
            offenders.append((i, line.split("AT")[0].strip()))
    assert not offenders, (
        "تعليقات تصريح تحمل عنواناً ثانياً (تُسقط الصف عند استيراد KincoBuilder): "
        f"{offenders}"
    )


def test_every_symbol_used_by_the_ladder_is_declared():
    """لا رمز في السلّم بلا تصريح — هذا هو جوهر رسالة 019."""
    declared = set(re.findall(r"^\s*([A-Za-z_]\w*)\s+AT\s+%", _read(KGV), re.M))
    used: set[str] = set()
    ops = {
        "LD", "LDN", "AND", "ANDN", "OR", "ORN", "ST", "S", "R", "TON", "TOF",
        "CTU", "MOVE", "ADD", "SUB", "MUL", "DIV", "GE", "GT", "LE", "LT", "EQ", "NE",
    }
    for line in _read(ILP).split("\r\n"):
        s = line.strip()
        if not s or s.startswith("(*") or s == "END":
            continue
        parts = s.split(None, 1)
        if len(parts) < 2 or parts[0] not in ops:
            continue
        for arg in parts[1].split(","):
            arg = arg.strip()
            if re.fullmatch(r"[A-Za-z_]\w*", arg):
                used.add(arg)
    # مرشّحات مدمجة في KincoBuilder وليست متغيرات مشروع
    builtins = {"TRUE", "FALSE"}
    timers = {n for n in used if re.fullmatch(r"T\d+", n)}
    missing = used - declared - builtins - timers
    assert not missing, f"رموز مستخدمة في MAIN_MAIN.ilp بلا تصريح في VAR_GLOBAL.kgv: {sorted(missing)}"


def test_hardware_resume_state_bit_has_a_single_definition():
    """%M73.5 يُصرَّح مرة واحدة فقط، فلا تصادم عناوين محفوظة."""
    text = _read(KGV)
    assert text.count("%M73.5") == 1, "العنوان %M73.5 مصرَّح أكثر من مرة"
    assert text.count("PREV_HW_RESUME") == 1, "الرمز مصرَّح أكثر من مرة"
